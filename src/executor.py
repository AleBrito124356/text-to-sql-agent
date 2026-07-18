"""Query execution with an EXPLAIN dry-run and a statement timeout.

Kept separate from ``guards.py`` because everything here needs a live database
connection. The guard layer is pure and testable without a database; this layer
is where we actually touch the engine.

Two safety features live here:

* **EXPLAIN dry-run** -- before running a query for real we ask the database to
  plan it. This catches malformed SQL, missing columns, and type errors without
  scanning a single row, and gives us a clean error string to feed back to the
  model for self-correction.
* **Statement timeout** -- on PostgreSQL we set ``statement_timeout`` per
  connection so a pathological JOIN cannot run forever. SQLite has no server-side
  timeout, so we install a lightweight interrupt timer instead.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine


@dataclass
class ExecutionResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool = False
    plan: str = ""


class ExecutionError(Exception):
    """Raised when EXPLAIN or execution fails. ``str(err)`` is model-friendly."""


def _clean_db_error(exc: Exception) -> str:
    """Turn a SQLAlchemy exception into a short, single-cause message."""
    msg = str(getattr(exc, "orig", exc)).strip()
    # SQLAlchemy prepends the offending SQL; keep only the first two lines.
    first_lines = [ln for ln in msg.splitlines() if ln.strip()][:2]
    return " ".join(first_lines) if first_lines else msg


class QueryExecutor:
    def __init__(self, engine: Engine, timeout_ms: int = 5000):
        self.engine = engine
        self.timeout_ms = timeout_ms
        self.dialect = engine.dialect.name  # 'sqlite' or 'postgresql'

    # -- connection setup ---------------------------------------------------

    def _apply_timeout(self, conn) -> "threading.Timer | None":
        """Apply a statement timeout to ``conn``. Returns a timer to cancel later
        (SQLite only) or ``None``."""
        if self.dialect == "postgresql":
            conn.execute(text("SET statement_timeout = :ms").bindparams(ms=self.timeout_ms))
            return None

        if self.dialect == "sqlite":
            # SQLite: interrupt the underlying connection after timeout_ms.
            raw = conn.connection.dbapi_connection
            timer = threading.Timer(self.timeout_ms / 1000.0, raw.interrupt)
            timer.daemon = True
            timer.start()
            return timer

        return None

    # -- EXPLAIN dry-run ----------------------------------------------------

    def explain(self, sql: str) -> str:
        """Plan the query without executing it. Raises :class:`ExecutionError`."""
        if self.dialect == "sqlite":
            explain_sql = f"EXPLAIN QUERY PLAN {sql}"
        else:
            explain_sql = f"EXPLAIN {sql}"

        try:
            with self.engine.connect() as conn:
                timer = self._apply_timeout(conn)
                try:
                    result = conn.execute(text(explain_sql))
                    plan_rows = result.fetchall()
                finally:
                    if timer is not None:
                        timer.cancel()
            return "\n".join(" ".join(str(c) for c in row) for row in plan_rows)
        except Exception as exc:  # noqa: BLE001 - we re-wrap for the agent loop
            raise ExecutionError(_clean_db_error(exc)) from exc

    # -- real execution -----------------------------------------------------

    def run(self, sql: str, max_rows: int = 1000) -> ExecutionResult:
        """Execute ``sql`` and return columns + rows. Raises :class:`ExecutionError`."""
        try:
            with self.engine.connect() as conn:
                timer = self._apply_timeout(conn)
                try:
                    result = conn.execute(text(sql))
                    columns = list(result.keys())
                    fetched = result.fetchmany(max_rows + 1)
                finally:
                    if timer is not None:
                        timer.cancel()
        except Exception as exc:  # noqa: BLE001
            raise ExecutionError(_clean_db_error(exc)) from exc

        truncated = len(fetched) > max_rows
        rows = [tuple(r) for r in fetched[:max_rows]]
        return ExecutionResult(columns=columns, rows=rows, truncated=truncated)
