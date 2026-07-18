"""Feedback log and the self-improving few-shot loop.

Every question the agent answers is logged to a small SQLite table together with
the SQL it produced and whether execution succeeded. In the REPL the user can
give a thumbs up / thumbs down, which is stored as a rating.

The payoff: :meth:`FeedbackStore.few_shot_examples` returns the best-rated
question -> SQL pairs, and the agent injects them into future prompts. Over a few
sessions the agent learns your schema's idioms (how *you* phrase "active customer",
which JOINs you prefer) without any fine-tuning. This is the cheapest accuracy
win after schema notes.

The store is deliberately a plain SQLite file so it is portable, inspectable with
any SQLite browser, and needs no server.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Example:
    question: str
    sql: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL    NOT NULL,
    dialect   TEXT    NOT NULL,
    question  TEXT    NOT NULL,
    sql       TEXT    NOT NULL,
    success   INTEGER NOT NULL,   -- 1 executed cleanly, 0 failed
    rating    INTEGER NOT NULL DEFAULT 0,  -- +1 thumbs up, -1 thumbs down, 0 none
    attempts  INTEGER NOT NULL DEFAULT 1
);
"""


class FeedbackStore:
    def __init__(self, path: str | Path = "feedback.db"):
        self.path = str(path)
        self._conn = sqlite3.connect(self.path)
        self._conn.execute(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # -- writing ------------------------------------------------------------

    def log(
        self,
        question: str,
        sql: str,
        dialect: str,
        success: bool,
        attempts: int = 1,
    ) -> int:
        """Record one answered question. Returns the row id for later rating."""
        cur = self._conn.execute(
            "INSERT INTO query_log (ts, dialect, question, sql, success, rating, attempts) "
            "VALUES (?, ?, ?, ?, ?, 0, ?)",
            (time.time(), dialect, question, sql, 1 if success else 0, attempts),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def rate(self, row_id: int, rating: int) -> None:
        """Attach a rating (+1 / -1) to a previously logged row."""
        clamped = 1 if rating > 0 else (-1 if rating < 0 else 0)
        self._conn.execute("UPDATE query_log SET rating = ? WHERE id = ?", (clamped, row_id))
        self._conn.commit()

    # -- reading ------------------------------------------------------------

    def few_shot_examples(self, dialect: str, limit: int = 5) -> list[Example]:
        """Best-rated, successful, thumbs-up pairs for the given dialect.

        We only surface examples the user explicitly liked (rating > 0) and that
        actually executed. That keeps the few-shot set clean -- a wrong query the
        user downvoted will never be shown to the model again.
        """
        rows = self._conn.execute(
            "SELECT question, sql FROM query_log "
            "WHERE dialect = ? AND success = 1 AND rating > 0 "
            "GROUP BY question "
            "ORDER BY rating DESC, ts DESC "
            "LIMIT ?",
            (dialect, limit),
        ).fetchall()
        return [Example(question=q, sql=s) for q, s in rows]

    def export_examples(self, out_path: str | Path, dialect: str | None = None) -> int:
        """Write all thumbs-up pairs to a JSON file. Returns the count written."""
        if dialect:
            rows = self._conn.execute(
                "SELECT question, sql, dialect FROM query_log "
                "WHERE success = 1 AND rating > 0 AND dialect = ? ORDER BY ts DESC",
                (dialect,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT question, sql, dialect FROM query_log "
                "WHERE success = 1 AND rating > 0 ORDER BY ts DESC"
            ).fetchall()

        payload = [{"question": q, "sql": s, "dialect": d} for q, s, d in rows]
        out = Path(out_path)
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return len(payload)

    def stats(self) -> dict[str, int]:
        """Quick counts for the CLI status line."""
        total = self._conn.execute("SELECT COUNT(*) FROM query_log").fetchone()[0]
        good = self._conn.execute("SELECT COUNT(*) FROM query_log WHERE rating > 0").fetchone()[0]
        bad = self._conn.execute("SELECT COUNT(*) FROM query_log WHERE rating < 0").fetchone()[0]
        return {"total": int(total), "thumbs_up": int(good), "thumbs_down": int(bad)}
