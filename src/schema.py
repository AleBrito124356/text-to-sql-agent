"""Schema introspection and prompt rendering.

The model is only as good as the schema you show it. This module turns a live
database into a compact, readable description -- tables, columns with types,
primary keys, foreign keys, row counts, and a few sample rows -- and merges in
optional human annotations from ``data/schema_notes.yaml``.

Those annotations are the single biggest accuracy lever you have. Telling the
model that ``orders.status`` is one of ``pending|paid|shipped|delivered|cancelled``
and that "revenue" means ``status IN ('paid','shipped','delivered')`` removes an
entire class of wrong-but-plausible queries. See the README accuracy section.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


@dataclass
class ColumnInfo:
    name: str
    type: str
    nullable: bool
    is_pk: bool = False
    fk_target: str | None = None  # "other_table.other_column"
    note: str = ""


@dataclass
class TableInfo:
    name: str
    columns: list[ColumnInfo]
    row_count: int | None
    sample_rows: list[tuple]
    note: str = ""


@dataclass
class SchemaInfo:
    dialect: str
    tables: list[TableInfo] = field(default_factory=list)

    def table_names(self) -> list[str]:
        return [t.name for t in self.tables]


def _load_notes(notes_path: str | Path | None) -> dict[str, Any]:
    if not notes_path:
        return {}
    path = Path(notes_path)
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data.get("tables", {}) if isinstance(data, dict) else {}


def _row_count(engine: Engine, table: str) -> int | None:
    try:
        with engine.connect() as conn:
            # Quote the identifier for the active dialect to be safe.
            quoted = engine.dialect.identifier_preparer.quote(table)
            result = conn.execute(text(f"SELECT COUNT(*) FROM {quoted}"))
            return int(result.scalar_one())
    except Exception:  # noqa: BLE001 - a view or permissions issue shouldn't crash us
        return None


def _sample_rows(engine: Engine, table: str, n: int) -> list[tuple]:
    try:
        with engine.connect() as conn:
            quoted = engine.dialect.identifier_preparer.quote(table)
            result = conn.execute(text(f"SELECT * FROM {quoted} LIMIT {int(n)}"))
            return [tuple(r) for r in result.fetchall()]
    except Exception:  # noqa: BLE001
        return []


def introspect(
    engine: Engine,
    sample_rows: int = 3,
    notes_path: str | Path | None = None,
    include_row_counts: bool = True,
) -> SchemaInfo:
    """Reflect ``engine`` into a :class:`SchemaInfo`, merging optional notes."""
    inspector = inspect(engine)
    notes = _load_notes(notes_path)

    schema = SchemaInfo(dialect=engine.dialect.name)

    for table_name in sorted(inspector.get_table_names()):
        table_notes = notes.get(table_name, {}) if isinstance(notes, dict) else {}
        column_notes = table_notes.get("columns", {}) if isinstance(table_notes, dict) else {}

        pk_cols = set(inspector.get_pk_constraint(table_name).get("constrained_columns") or [])

        fk_map: dict[str, str] = {}
        for fk in inspector.get_foreign_keys(table_name):
            constrained = fk.get("constrained_columns") or []
            referred_table = fk.get("referred_table")
            referred_cols = fk.get("referred_columns") or []
            for i, col in enumerate(constrained):
                target_col = referred_cols[i] if i < len(referred_cols) else (referred_cols[0] if referred_cols else "")
                fk_map[col] = f"{referred_table}.{target_col}"

        columns: list[ColumnInfo] = []
        for col in inspector.get_columns(table_name):
            name = col["name"]
            columns.append(
                ColumnInfo(
                    name=name,
                    type=str(col.get("type", "")),
                    nullable=bool(col.get("nullable", True)),
                    is_pk=name in pk_cols,
                    fk_target=fk_map.get(name),
                    note=str(column_notes.get(name, "")),
                )
            )

        schema.tables.append(
            TableInfo(
                name=table_name,
                columns=columns,
                row_count=_row_count(engine, table_name) if include_row_counts else None,
                sample_rows=_sample_rows(engine, table_name, sample_rows),
                note=str(table_notes.get("description", "")) if isinstance(table_notes, dict) else "",
            )
        )

    return schema


def _format_value(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, str):
        text_val = value if len(value) <= 40 else value[:37] + "..."
        return "'" + text_val.replace("\n", " ") + "'"
    return str(value)


def render_prompt(schema: SchemaInfo, max_sample_rows: int = 3) -> str:
    """Render a compact, model-friendly text description of the schema."""
    lines: list[str] = []
    lines.append(f"Database dialect: {schema.dialect}")
    lines.append("")

    for table in schema.tables:
        header = f"Table: {table.name}"
        if table.row_count is not None:
            header += f"  (rows: {table.row_count})"
        if table.note:
            header += f"  -- {table.note}"
        lines.append(header)

        lines.append("Columns:")
        for col in table.columns:
            flags = []
            if col.is_pk:
                flags.append("PK")
            if col.fk_target:
                flags.append(f"FK -> {col.fk_target}")
            if not col.nullable:
                flags.append("NOT NULL")
            flag_str = ("  [" + ", ".join(flags) + "]") if flags else ""
            note_str = f"  -- {col.note}" if col.note else ""
            lines.append(f"  {col.name} {col.type}{flag_str}{note_str}")

        if table.sample_rows:
            col_names = ", ".join(c.name for c in table.columns)
            lines.append(f"Sample rows ({col_names}):")
            for row in table.sample_rows[:max_sample_rows]:
                rendered = ", ".join(_format_value(v) for v in row)
                lines.append(f"  ({rendered})")

        lines.append("")

    return "\n".join(lines).strip()
