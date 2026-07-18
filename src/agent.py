"""The text-to-SQL agent loop.

Flow for one question:

    question + schema  --LLM(temp 0)-->  candidate SQL (or a clarifying question)
        -> guards.validate_and_fix   (block writes, inject/clamp LIMIT)
        -> executor.explain          (EXPLAIN dry-run, cheap error catch)
        -> executor.run              (real execution)
        -> on any failure, feed the error back and retry (up to max_corrections)
        -> summarize the rows in plain language
        -> optionally render a chart

Two behaviours worth calling out:

* **Self-correction.** When a guard blocks the query, or EXPLAIN/execution errors,
  or the result is empty when the model expected rows, we send the exact error
  back to the model and ask for a fix. Every attempt is recorded in
  ``AgentResult.attempts`` so you can see how it got there.
* **Clarify instead of guess.** The model is instructed to return a clarifying
  question -- rather than inventing a WHERE clause -- when the request is
  genuinely ambiguous or missing information. This avoids confident-but-wrong
  answers, which are the worst failure mode for a SQL agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .charts import render_chart
from .executor import ExecutionError, QueryExecutor
from .feedback import FeedbackStore
from .guards import GuardConfig, validate_and_fix
from .llm import LLM
from .schema import SchemaInfo, render_prompt


@dataclass
class Attempt:
    sql: str
    stage: str  # "guard" | "explain" | "execute" | "empty"
    error: str


@dataclass
class AgentResult:
    question: str
    success: bool
    needs_clarification: bool = False
    clarification: str = ""
    sql: str = ""
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    summary: str = ""
    assumptions: str = ""
    attempts: list[Attempt] = field(default_factory=list)
    chart_path: str = ""
    error: str = ""
    feedback_row_id: int | None = None


_SYSTEM_TEMPLATE = """You are a careful {dialect} SQL analyst. You translate a user's question into ONE read-only SQL query.

Hard rules:
- Output a single SELECT (or WITH ... SELECT) statement. Never write to the database.
- Use only tables and columns that exist in the schema below. Do not invent names.
- Use {dialect} syntax and functions.
- Prefer explicit column lists over SELECT * when you can.
- When the question is genuinely ambiguous or is missing information you need to
  write a CORRECT query (an undefined term, an unspecified time range that changes
  the answer, "top" without a metric), do NOT guess -- ask a short clarifying
  question instead.

Respond with ONLY a JSON object, no prose, in this exact shape:
{{"needs_clarification": <true|false>,
  "clarification": <string question for the user, or null>,
  "sql": <the SQL string, or null if clarifying>,
  "assumptions": <one short sentence naming any assumption you made, or null>}}

Schema:
{schema}
{notes_hint}{few_shot}"""

_NOTES_HINT = (
    "\nColumn comments above encode business meaning. Treat them as ground truth "
    "for what values mean and how to compute metrics.\n"
)


def _build_few_shot(examples) -> str:
    if not examples:
        return ""
    lines = ["\nHere are examples of good question -> SQL pairs for this database:"]
    for ex in examples:
        lines.append(f"Q: {ex.question}")
        lines.append(f"SQL: {ex.sql}")
    return "\n".join(lines) + "\n"


class TextToSQLAgent:
    def __init__(
        self,
        executor: QueryExecutor,
        schema: SchemaInfo,
        llm: LLM,
        guard_config: GuardConfig | None = None,
        feedback: FeedbackStore | None = None,
        max_corrections: int = 3,
        max_result_rows: int = 1000,
    ):
        self.executor = executor
        self.schema = schema
        self.llm = llm
        self.guard_config = guard_config or GuardConfig()
        self.feedback = feedback
        self.max_corrections = max_corrections
        self.max_result_rows = max_result_rows
        self.dialect = schema.dialect

    # -- prompt construction ------------------------------------------------

    def _system_prompt(self) -> str:
        examples = self.feedback.few_shot_examples(self.dialect) if self.feedback else []
        has_notes = any(
            c.note for t in self.schema.tables for c in t.columns
        ) or any(t.note for t in self.schema.tables)
        return _SYSTEM_TEMPLATE.format(
            dialect=self.dialect,
            schema=render_prompt(self.schema),
            notes_hint=_NOTES_HINT if has_notes else "",
            few_shot=_build_few_shot(examples),
        )

    # -- the loop -----------------------------------------------------------

    def ask(self, question: str, want_chart: bool = False) -> AgentResult:
        result = AgentResult(question=question, success=False)

        messages: list[dict[str, str]] = [
            {"role": "system", "content": self._system_prompt()},
            {"role": "user", "content": question},
        ]

        for attempt_no in range(self.max_corrections + 1):
            try:
                decision = self.llm.json(messages)
            except ValueError as exc:
                result.error = f"Could not parse model reply: {exc}"
                return result

            # Record what the model said so the next correction turn has context.
            messages.append({"role": "assistant", "content": _compact_json(decision)})

            if decision.get("needs_clarification"):
                result.needs_clarification = True
                result.clarification = (decision.get("clarification") or "").strip()
                result.success = True  # asking a good question is a valid outcome
                return result

            candidate = (decision.get("sql") or "").strip()
            result.assumptions = (decision.get("assumptions") or "").strip()
            if not candidate:
                result.error = "Model returned neither SQL nor a clarifying question."
                return result

            # 1) Guard: block writes, enforce LIMIT.
            guard = validate_and_fix(candidate, self.guard_config)
            if not guard.ok:
                result.attempts.append(Attempt(candidate, "guard", guard.reason))
                if attempt_no >= self.max_corrections:
                    result.error = f"Blocked by guards after retries: {guard.reason}"
                    result.sql = candidate
                    return result
                messages.append(_correction_msg(
                    f"That query was blocked by the safety layer: {guard.reason} "
                    "Rewrite it as a single read-only SELECT."
                ))
                continue

            safe_sql = guard.sql

            # 2) EXPLAIN dry-run.
            try:
                self.executor.explain(safe_sql)
            except ExecutionError as exc:
                result.attempts.append(Attempt(safe_sql, "explain", str(exc)))
                if attempt_no >= self.max_corrections:
                    result.error = f"Query failed to plan after retries: {exc}"
                    result.sql = safe_sql
                    return result
                messages.append(_correction_msg(
                    f"The database rejected the query while planning it. Error: {exc} "
                    "Fix the SQL. Check table and column names against the schema."
                ))
                continue

            # 3) Real execution.
            try:
                execution = self.executor.run(safe_sql, max_rows=self.max_result_rows)
            except ExecutionError as exc:
                result.attempts.append(Attempt(safe_sql, "execute", str(exc)))
                if attempt_no >= self.max_corrections:
                    result.error = f"Query failed to execute after retries: {exc}"
                    result.sql = safe_sql
                    return result
                messages.append(_correction_msg(
                    f"The query failed to execute. Error: {exc} Fix the SQL."
                ))
                continue

            # 4) Empty-when-it-probably-should-not-be: one gentle retry.
            if not execution.rows and attempt_no < self.max_corrections and not _looks_like_zero_ok(question):
                result.attempts.append(Attempt(safe_sql, "empty", "Query returned 0 rows."))
                messages.append(_correction_msg(
                    "The query executed but returned 0 rows. If that is genuinely the "
                    "correct answer, return the same SQL again. Otherwise, reconsider "
                    "filters, JOINs, and value spellings, and return corrected SQL."
                ))
                # Re-ask, but if the model repeats the same SQL we accept it below.
                try:
                    retry_decision = self.llm.json(messages)
                except ValueError:
                    retry_decision = {"sql": safe_sql}
                retry_sql = (retry_decision.get("sql") or "").strip()
                messages.append({"role": "assistant", "content": _compact_json(retry_decision)})
                if retry_sql and _normalize(retry_sql) != _normalize(candidate):
                    # Model changed its mind -- run the new query through the loop.
                    guard2 = validate_and_fix(retry_sql, self.guard_config)
                    if guard2.ok:
                        try:
                            self.executor.explain(guard2.sql)
                            execution = self.executor.run(guard2.sql, max_rows=self.max_result_rows)
                            safe_sql = guard2.sql
                        except ExecutionError:
                            pass  # keep the original empty result

            # Success (even if empty after we gave it a chance).
            result.success = True
            result.sql = safe_sql
            result.columns = execution.columns
            result.rows = execution.rows
            result.truncated = execution.truncated
            result.summary = self._summarize(question, safe_sql, execution.columns, execution.rows)

            if want_chart and execution.rows:
                result.chart_path = self._maybe_chart(question, execution.columns, execution.rows)

            if self.feedback:
                result.feedback_row_id = self.feedback.log(
                    question=question,
                    sql=safe_sql,
                    dialect=self.dialect,
                    success=True,
                    attempts=attempt_no + 1,
                )
            return result

        result.error = "Exhausted correction attempts."
        return result

    # -- summarization ------------------------------------------------------

    def _summarize(self, question: str, sql: str, columns: list[str], rows: list[tuple]) -> str:
        preview = _rows_preview(columns, rows, limit=25)
        messages = [
            {
                "role": "system",
                "content": (
                    "You explain SQL query results to a non-technical reader in 1-3 "
                    "sentences. Be specific: cite the actual numbers. Do not mention "
                    "SQL, tables, or columns. If the result is a single value, state it."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Question: {question}\n"
                    f"Row count: {len(rows)}\n"
                    f"Columns: {', '.join(columns)}\n"
                    f"Results:\n{preview}\n\n"
                    "Write the plain-language answer."
                ),
            },
        ]
        try:
            return self.llm.chat(messages, temperature=0.0, max_tokens=400)
        except Exception:  # noqa: BLE001 - summary is best-effort
            return f"Returned {len(rows)} row(s)."

    # -- charting -----------------------------------------------------------

    def _maybe_chart(self, question: str, columns: list[str], rows: list[tuple]) -> str:
        if len(columns) < 2:
            return ""
        preview = _rows_preview(columns, rows, limit=10)
        messages = [
            {
                "role": "system",
                "content": (
                    "You choose a chart for a table of query results. Reply with ONLY "
                    'JSON: {"chart_type": "bar|line|pie|scatter|none", "x": "<column>", '
                    '"y": "<numeric column>", "title": "<short title>"}. '
                    "Pick 'none' if no chart makes sense. y must be a numeric column."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Question: {question}\nColumns: {', '.join(columns)}\n"
                    f"Sample:\n{preview}\n\nChoose the chart."
                ),
            },
        ]
        try:
            spec = self.llm.json(messages)
        except Exception:  # noqa: BLE001 - chart is optional, never fatal
            return ""

        chart_type = str(spec.get("chart_type", "none")).lower()
        if chart_type == "none":
            return ""
        try:
            return render_chart(
                columns=columns,
                rows=rows,
                chart_type=chart_type,
                x_col=str(spec.get("x", "")),
                y_col=str(spec.get("y", "")),
                title=str(spec.get("title", "")),
            )
        except ValueError:
            return ""


# --- module-level helpers --------------------------------------------------


def _compact_json(decision: dict[str, Any]) -> str:
    import json

    return json.dumps(decision, ensure_ascii=False)


def _correction_msg(text: str) -> dict[str, str]:
    return {"role": "user", "content": text + " Respond again with the same JSON shape."}


def _rows_preview(columns: list[str], rows: list[tuple], limit: int = 25) -> str:
    lines = [" | ".join(columns)]
    for row in rows[:limit]:
        lines.append(" | ".join("NULL" if v is None else str(v) for v in row))
    if len(rows) > limit:
        lines.append(f"... ({len(rows) - limit} more rows)")
    return "\n".join(lines)


def _normalize(sql: str) -> str:
    return " ".join(sql.lower().split())


def _looks_like_zero_ok(question: str) -> bool:
    """Heuristic: for existence/negation questions, 0 rows can be the right answer,
    so we don't force a retry."""
    q = question.lower()
    signals = ["any ", "are there", "were there", "who never", "that never",
               "without ", "no orders", "zero ", "not have", "haven't", "hasn't"]
    return any(s in q for s in signals)
