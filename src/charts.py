"""Matplotlib chart rendering for query results.

The agent asks the LLM to pick a chart type and the x / y columns; this module
does the actual drawing. We force the non-interactive ``Agg`` backend so it works
headless (CI, servers, containers) and never tries to open a window.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # headless; must be set before pyplot import
import matplotlib.pyplot as plt  # noqa: E402


SUPPORTED = {"bar", "line", "pie", "scatter"}


def _coerce_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def render_chart(
    columns: list[str],
    rows: list[tuple],
    chart_type: str,
    x_col: str,
    y_col: str,
    title: str = "",
    out_path: str | Path = "results/chart.png",
    max_points: int = 30,
) -> str:
    """Render ``rows`` to a PNG and return the path.

    Raises ``ValueError`` if the chart spec doesn't fit the data (unknown type,
    missing column, or no numeric y values).
    """
    chart_type = chart_type.lower().strip()
    if chart_type not in SUPPORTED:
        raise ValueError(f"Unsupported chart type: {chart_type!r} (use {sorted(SUPPORTED)})")
    if x_col not in columns:
        raise ValueError(f"x column {x_col!r} not in result columns {columns}")
    if y_col not in columns:
        raise ValueError(f"y column {y_col!r} not in result columns {columns}")

    xi = columns.index(x_col)
    yi = columns.index(y_col)

    sliced = rows[:max_points]
    x_vals = [r[xi] for r in sliced]
    y_vals = [_coerce_number(r[yi]) for r in sliced]

    pairs = [(x, y) for x, y in zip(x_vals, y_vals) if y is not None]
    if not pairs:
        raise ValueError(f"Column {y_col!r} has no numeric values to plot.")
    x_vals = [p[0] for p in pairs]
    y_vals = [p[1] for p in pairs]
    x_labels = [str(x) for x in x_vals]

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    fig, ax = plt.subplots(figsize=(9, 5))
    try:
        if chart_type == "bar":
            ax.bar(range(len(x_vals)), y_vals, color="#2563EB")
            ax.set_xticks(range(len(x_vals)))
            ax.set_xticklabels(x_labels, rotation=45, ha="right")
            ax.set_xlabel(x_col)
            ax.set_ylabel(y_col)
        elif chart_type == "line":
            ax.plot(range(len(x_vals)), y_vals, marker="o", color="#2563EB")
            ax.set_xticks(range(len(x_vals)))
            ax.set_xticklabels(x_labels, rotation=45, ha="right")
            ax.set_xlabel(x_col)
            ax.set_ylabel(y_col)
        elif chart_type == "pie":
            ax.pie(y_vals, labels=x_labels, autopct="%1.1f%%", startangle=90)
            ax.axis("equal")
        elif chart_type == "scatter":
            numeric_x = [_coerce_number(x) for x in x_vals]
            if all(v is not None for v in numeric_x):
                ax.scatter(numeric_x, y_vals, color="#2563EB")
            else:
                ax.scatter(range(len(x_vals)), y_vals, color="#2563EB")
                ax.set_xticks(range(len(x_vals)))
                ax.set_xticklabels(x_labels, rotation=45, ha="right")
            ax.set_xlabel(x_col)
            ax.set_ylabel(y_col)

        ax.set_title(title or f"{y_col} by {x_col}")
        fig.tight_layout()
        fig.savefig(out, dpi=120)
    finally:
        plt.close(fig)

    return str(out)
