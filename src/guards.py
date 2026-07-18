"""SQL safety guards.

The whole point of this module: an LLM must never be able to mutate the database,
no matter what it (or a malicious question) produces. We enforce that by *parsing*
the SQL with ``sqlparse`` and inspecting token types -- not by grepping for scary
words. A string literal that happens to contain ``DROP TABLE`` is data and is fine;
a ``DROP`` keyword token is not.

Layers, in order:
    1. Exactly one statement (reject stacked queries like ``SELECT 1; DELETE ...``).
    2. Statement must start with SELECT, WITH, or an opening parenthesis.
    3. No forbidden token anywhere: any DML that isn't SELECT (INSERT/UPDATE/DELETE),
       any DDL (CREATE/DROP/ALTER), and a denylist of dangerous keywords
       (INTO, PRAGMA, ATTACH, GRANT, COPY, ...). Because we look at token *types*,
       these are only blocked when they are real keywords, never inside strings.
    4. LIMIT enforcement: inject a LIMIT when missing, clamp it when too large.

Design decision on UNION / system catalogs:
    We deliberately ALLOW ``UNION`` and reads of system catalogs (``pg_catalog``,
    ``information_schema``, ``sqlite_master``). They are still read-only SELECTs and
    cannot change data. The correct place to hide sensitive metadata is database
    privileges -- run this agent as a role that can only ``SELECT`` on the tables you
    want exposed. See ``block_identifiers`` below for an optional extra fence.

The ``EXPLAIN`` dry-run and statement timeout live in ``executor.py`` because they
need a live connection; this module is pure, importable, and needs no database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlparse
from sqlparse import tokens as T

# --- policy ----------------------------------------------------------------

# DML tokens that are NOT allowed. SELECT is the only permitted DML.
BLOCKED_DML = {"INSERT", "UPDATE", "DELETE", "REPLACE", "MERGE", "UPSERT"}

# Keyword tokens that must never appear in a read-only query. These are checked
# only when the token's type is a Keyword, so the same words inside a quoted
# string are ignored.
BLOCKED_KEYWORDS = {
    "INTO",  # SELECT ... INTO new_table  -> creates a table
    "TRUNCATE",
    "GRANT",
    "REVOKE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "VACUUM",
    "REINDEX",
    "ANALYZE",
    "COPY",
    "CALL",
    "EXEC",
    "EXECUTE",
    "SET",
    "RESET",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "LOCK",
    "UNLOCK",
    "DECLARE",
    "CURSOR",
    "HANDLER",
    "LOAD",
    "OUTFILE",
    "DUMPFILE",
    "RENAME",
    "SHOW",
    "USE",
}


@dataclass
class GuardConfig:
    """Tunables for the guard layer."""

    max_limit: int = 500
    force_limit: bool = True
    # Optional extra fence: reject any query that references these identifiers
    # (case-insensitive substring match on the rendered SQL). Empty by default;
    # populate it if you want to hide, e.g., {"users", "pg_authid"}.
    block_identifiers: set[str] = field(default_factory=set)


@dataclass
class GuardResult:
    """Outcome of guarding a statement."""

    ok: bool
    sql: str  # possibly rewritten (LIMIT injected/clamped)
    reason: str = ""


# --- helpers ---------------------------------------------------------------


def _strip(sql: str) -> str:
    return sql.strip().rstrip(";").strip()


def _meaningful_statements(sql: str) -> list[sqlparse.sql.Statement]:
    """Parsed statements that actually contain SQL (not just comments/whitespace).

    ``token_first(skip_cm=True)`` returns ``None`` for a statement made only of
    whitespace and comments, so a trailing ``-- comment`` after a semicolon is
    correctly ignored rather than counted as a second statement.
    """
    out = []
    for stmt in sqlparse.parse(sql):
        if stmt.token_first(skip_ws=True, skip_cm=True) is not None:
            out.append(stmt)
    return out


def _first_meaningful_token(stmt: sqlparse.sql.Statement):
    return stmt.token_first(skip_ws=True, skip_cm=True)


def _has_top_level_limit(stmt: sqlparse.sql.Statement) -> bool:
    """True if a LIMIT keyword appears at the top level of the statement.

    Subquery LIMITs live inside Parenthesis tokens, so iterating the top-level
    token list (not flattening) naturally ignores them.
    """
    for tok in stmt.tokens:
        if tok.ttype in (T.Keyword, T.Keyword.DML) and tok.value.upper() == "LIMIT":
            return True
    return False


def check_readonly(sql: str) -> tuple[bool, str]:
    """Return ``(ok, reason)``. ``ok`` is False when the SQL is not a safe SELECT."""
    stripped = _strip(sql)
    if not stripped:
        return False, "Empty statement."

    statements = _meaningful_statements(stripped)
    if len(statements) == 0:
        return False, "No executable SQL found."
    if len(statements) > 1:
        return False, "Multiple statements are not allowed (stacked queries blocked)."

    stmt = statements[0]

    first = _first_meaningful_token(stmt)
    if first is None:
        return False, "No executable SQL found."

    first_val = first.value.upper()
    starts_ok = (
        (first.ttype in (T.DML, T.Keyword.DML) and first_val == "SELECT")
        or (first.ttype in (T.Keyword.CTE,) or first_val == "WITH")
        or first_val.startswith("(")  # (SELECT ...) UNION (SELECT ...)
    )
    if not starts_ok:
        return False, f"Query must start with SELECT or WITH, got: {first_val[:40]!r}"

    found_select = False
    for tok in stmt.flatten():
        ttype = tok.ttype
        value_up = tok.value.upper()

        if ttype in (T.DML, T.Keyword.DML):
            if value_up == "SELECT":
                found_select = True
            elif value_up in BLOCKED_DML:
                return False, f"Data-modifying statement blocked: {value_up}"
            # other DML (e.g. nothing) falls through

        elif ttype in (T.DDL, T.Keyword.DDL):
            return False, f"Schema-modifying statement blocked: {value_up}"

        elif ttype in T.Keyword:
            if value_up in BLOCKED_KEYWORDS:
                return False, f"Disallowed keyword blocked: {value_up}"
            if value_up in BLOCKED_DML:
                return False, f"Data-modifying statement blocked: {value_up}"

    if not found_select:
        return False, "No SELECT found; only read-only queries are allowed."

    return True, ""


def _enforce_limit(sql: str, config: GuardConfig) -> str:
    """Inject a LIMIT when missing, clamp it when larger than ``max_limit``."""
    stripped = _strip(sql)
    stmt = sqlparse.parse(stripped)[0]

    if _has_top_level_limit(stmt):
        # Clamp the last LIMIT <number> we can see. If it's an expression or a
        # parameter, we leave it alone -- it is still bounded by the author.
        def _clamp(match: re.Match) -> str:
            n = int(match.group(2))
            capped = min(n, config.max_limit)
            return f"{match.group(1)}{capped}"

        clamped = re.sub(
            r"(\bLIMIT\s+)(\d+)",
            _clamp,
            stripped,
            flags=re.IGNORECASE,
        )
        return clamped

    return f"{stripped}\nLIMIT {config.max_limit}"


def validate_and_fix(sql: str, config: GuardConfig | None = None) -> GuardResult:
    """Full guard pass: read-only check, identifier fence, then LIMIT enforcement.

    Returns a :class:`GuardResult`. When ``ok`` is False, ``sql`` echoes the input
    unchanged and ``reason`` explains the block. When ``ok`` is True, ``sql`` is the
    rewritten query you should actually execute.
    """
    config = config or GuardConfig()

    ok, reason = check_readonly(sql)
    if not ok:
        return GuardResult(ok=False, sql=sql, reason=reason)

    lowered = sql.lower()
    for ident in config.block_identifiers:
        if ident.lower() in lowered:
            return GuardResult(
                ok=False,
                sql=sql,
                reason=f"Query references a blocked identifier: {ident}",
            )

    fixed = _enforce_limit(sql, config) if config.force_limit else _strip(sql)
    return GuardResult(ok=True, sql=fixed, reason="")
