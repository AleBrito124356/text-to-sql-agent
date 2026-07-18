"""FastAPI wrapper around the agent.

    uvicorn api:app --reload

Configuration comes from environment variables (see .env.example):

    DATABASE_URL   full SQLAlchemy URL, e.g. postgresql+psycopg2://user:pass@host/db
    SQLITE_DB      path to a SQLite file (used if DATABASE_URL is unset). Default demo.db
    SCHEMA_NOTES   path to the YAML notes file. Default data/schema_notes.yaml
    NVIDIA_API_KEY your NIM key (required for the LLM).

Endpoints:
    GET  /health         liveness probe
    GET  /schema         the schema text the model sees
    POST /ask            {"question": "...", "chart": false} -> answer JSON
    POST /feedback       {"row_id": 12, "rating": 1} -> record a thumbs up/down
"""

from __future__ import annotations

import os

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import create_engine

from src.agent import TextToSQLAgent
from src.executor import QueryExecutor
from src.feedback import FeedbackStore
from src.guards import GuardConfig
from src.llm import LLM
from src.schema import introspect, render_prompt

load_dotenv()

app = FastAPI(title="text-to-sql-agent", version="0.1.0")

_agent: TextToSQLAgent | None = None
_feedback: FeedbackStore | None = None
_schema_text: str = ""


def _build_engine():
    url = os.getenv("DATABASE_URL")
    if url:
        return create_engine(url)
    sqlite_path = os.getenv("SQLITE_DB", "demo.db")
    return create_engine(f"sqlite:///{sqlite_path}")


@app.on_event("startup")
def _startup() -> None:
    global _agent, _feedback, _schema_text
    engine = _build_engine()
    notes = os.getenv("SCHEMA_NOTES", "data/schema_notes.yaml")
    notes = notes if os.path.exists(notes) else None
    schema = introspect(engine, notes_path=notes)
    _schema_text = render_prompt(schema)

    _feedback = FeedbackStore(os.getenv("FEEDBACK_DB", "feedback.db"))
    _agent = TextToSQLAgent(
        executor=QueryExecutor(engine, timeout_ms=int(os.getenv("TIMEOUT_MS", "5000"))),
        schema=schema,
        llm=LLM(model=os.getenv("NIM_MODEL")),
        guard_config=GuardConfig(max_limit=int(os.getenv("MAX_LIMIT", "500"))),
        feedback=_feedback,
    )


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, description="Natural language question.")
    chart: bool = Field(False, description="Also render a chart PNG when it makes sense.")


class AttemptModel(BaseModel):
    sql: str
    stage: str
    error: str


class AskResponse(BaseModel):
    question: str
    success: bool
    needs_clarification: bool
    clarification: str
    sql: str
    columns: list[str]
    rows: list[list]
    truncated: bool
    summary: str
    assumptions: str
    attempts: list[AttemptModel]
    chart_path: str
    error: str
    feedback_row_id: int | None


class FeedbackRequest(BaseModel):
    row_id: int
    rating: int = Field(..., description="+1 for thumbs up, -1 for thumbs down.")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/schema")
def schema() -> dict[str, str]:
    return {"schema": _schema_text}


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest) -> AskResponse:
    if _agent is None:
        raise HTTPException(status_code=503, detail="Agent not initialized.")
    result = _agent.ask(req.question, want_chart=req.chart)
    return AskResponse(
        question=result.question,
        success=result.success,
        needs_clarification=result.needs_clarification,
        clarification=result.clarification,
        sql=result.sql,
        columns=result.columns,
        rows=[list(r) for r in result.rows],
        truncated=result.truncated,
        summary=result.summary,
        assumptions=result.assumptions,
        attempts=[AttemptModel(sql=a.sql, stage=a.stage, error=a.error) for a in result.attempts],
        chart_path=result.chart_path,
        error=result.error,
        feedback_row_id=result.feedback_row_id,
    )


@app.post("/feedback")
def feedback(req: FeedbackRequest) -> dict[str, str]:
    if _feedback is None:
        raise HTTPException(status_code=503, detail="Feedback store not initialized.")
    _feedback.rate(req.row_id, req.rating)
    return {"status": "recorded"}
