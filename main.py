"""Interactive REPL for the text-to-SQL agent.

    python main.py --db demo.db
    python main.py --url postgresql+psycopg2://user:pass@localhost/mydb

Then just type questions. Slash commands:

    /sql       show the SQL from the last answer
    /chart     render a chart for the last result to results/chart.png
    /schema    print the schema the model sees
    /export    export your thumbs-up examples to good_examples.json
    /stats     show feedback counts
    /help      list commands
    /quit      exit

After each answer you can rate it (y / n / Enter to skip). Thumbs-up answers are
reused as few-shot examples in later questions, so the agent gets better the more
you use it.
"""

from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv
from sqlalchemy import create_engine
from tabulate import tabulate

from src.agent import AgentResult, TextToSQLAgent
from src.executor import QueryExecutor
from src.feedback import FeedbackStore
from src.guards import GuardConfig
from src.llm import LLM
from src.schema import introspect, render_prompt


def _make_engine(args: argparse.Namespace):
    if args.url:
        return create_engine(args.url)
    if args.db:
        return create_engine(f"sqlite:///{args.db}")
    print("Provide a database with --db <sqlite-file> or --url <sqlalchemy-url>.", file=sys.stderr)
    sys.exit(1)


def _print_result(result: AgentResult, max_rows: int = 30) -> None:
    if result.needs_clarification:
        print(f"\n[?] I need a bit more detail: {result.clarification}\n")
        return

    if not result.success:
        print(f"\n[x] {result.error}")
        if result.attempts:
            print("    Tried:")
            for att in result.attempts:
                print(f"      - ({att.stage}) {att.error}")
        print()
        return

    print()
    if result.rows:
        display = result.rows[:max_rows]
        print(tabulate(display, headers=result.columns, tablefmt="github"))
        extra = len(result.rows) - len(display)
        if extra > 0 or result.truncated:
            note = f"... {extra} more row(s) not shown" if extra > 0 else "... result was truncated"
            print(note)
    else:
        print("(no rows)")

    if result.summary:
        print(f"\n{result.summary}")
    if result.assumptions:
        print(f"\n(assumption: {result.assumptions})")
    if len(result.attempts) > 0:
        print(f"\n(self-corrected {len(result.attempts)} time(s) before this answer)")
    if result.chart_path:
        print(f"\nChart saved to {result.chart_path}")
    print()


def _rate(store: FeedbackStore | None, result: AgentResult) -> None:
    if store is None or not result.success or result.needs_clarification:
        return
    if result.feedback_row_id is None:
        return
    try:
        answer = input("Was this correct? [y/n/Enter to skip] ").strip().lower()
    except EOFError:
        return
    if answer in ("y", "yes"):
        store.rate(result.feedback_row_id, 1)
        print("Saved as a good example. It will help future questions.")
    elif answer in ("n", "no"):
        store.rate(result.feedback_row_id, -1)
        print("Noted. This one won't be reused.")


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Natural language to SQL, safely.")
    parser.add_argument("--db", help="Path to a SQLite database file.")
    parser.add_argument("--url", help="Full SQLAlchemy database URL (for Postgres etc.).")
    parser.add_argument("--notes", default="data/schema_notes.yaml",
                        help="YAML file with per-column business notes.")
    parser.add_argument("--model", help="Override the NIM model (default meta/llama-3.3-70b-instruct).")
    parser.add_argument("--limit", type=int, default=500, help="Max rows LIMIT cap (default 500).")
    parser.add_argument("--timeout-ms", type=int, default=5000, help="Statement timeout in ms.")
    parser.add_argument("--feedback-db", default="feedback.db", help="Feedback SQLite file.")
    parser.add_argument("--no-feedback", action="store_true", help="Disable the feedback log.")
    args = parser.parse_args()

    engine = _make_engine(args)
    notes_path = args.notes if os.path.exists(args.notes) else None

    print("Introspecting database schema...")
    schema = introspect(engine, notes_path=notes_path)
    print(f"Connected to {schema.dialect}. Tables: {', '.join(schema.table_names())}\n")

    llm = LLM(model=args.model)
    executor = QueryExecutor(engine, timeout_ms=args.timeout_ms)
    feedback = None if args.no_feedback else FeedbackStore(args.feedback_db)
    agent = TextToSQLAgent(
        executor=executor,
        schema=schema,
        llm=llm,
        guard_config=GuardConfig(max_limit=args.limit),
        feedback=feedback,
    )

    last: AgentResult | None = None
    print("Ask a question in plain English. Type /help for commands, /quit to exit.\n")

    while True:
        try:
            line = input("ask> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue

        if line.startswith("/"):
            cmd = line.lower()
            if cmd in ("/quit", "/exit", "/q"):
                break
            elif cmd == "/help":
                print(__doc__)
            elif cmd == "/sql":
                print(last.sql if last and last.sql else "(no query yet)")
            elif cmd == "/schema":
                print(render_prompt(schema))
            elif cmd == "/chart":
                if last and last.success and last.rows:
                    path = agent._maybe_chart(last.question, last.columns, last.rows)
                    print(f"Chart saved to {path}" if path else "No sensible chart for this result.")
                else:
                    print("Run a question that returns rows first.")
            elif cmd == "/export":
                if feedback:
                    n = feedback.export_examples("good_examples.json")
                    print(f"Exported {n} good example(s) to good_examples.json")
                else:
                    print("Feedback is disabled.")
            elif cmd == "/stats":
                if feedback:
                    s = feedback.stats()
                    print(f"logged={s['total']}  thumbs_up={s['thumbs_up']}  thumbs_down={s['thumbs_down']}")
                else:
                    print("Feedback is disabled.")
            else:
                print(f"Unknown command: {line}. Type /help.")
            continue

        want_chart = False
        result = agent.ask(line, want_chart=want_chart)
        _print_result(result)
        _rate(feedback, result)
        last = result

    if feedback:
        feedback.close()
    print("Bye.")


if __name__ == "__main__":
    main()
