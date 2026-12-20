"""Pipeline stages ("agents") and their run history for the public dashboard.

The worker wraps each stage in ``track(agent)``; the backend reads the
latest run per agent and streams changes over SSE.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.schemas.trading import AgentRun

# id -> (label, Material Symbols icon, built yet?)
AGENTS: dict[str, tuple[str, str, bool]] = {
    "news": ("뉴스", "newspaper", True),
    "sentiment": ("정서", "sentiment_satisfied", False),
    "technical": ("기술", "candlestick_chart", True),
    "financial": ("재무", "account_balance", False),
    "hub": ("허브", "hub", True),
    "risk": ("리스크", "shield", True),
    "order": ("주문", "bolt", False),
    "explainer": ("설명", "lightbulb", False),
}


class RunHandle:
    """Lets the tracked block set a short public result text."""

    def __init__(self) -> None:
        self.detail: str | None = None


@contextmanager
def track(session_factory, agent: str):
    """Record a RUNNING row, then DONE or FAILED. Never breaks the job itself."""
    if agent not in AGENTS:
        raise ValueError(f"unknown agent: {agent}")
    handle = RunHandle()
    run_id = None
    try:
        with session_factory() as db:
            run = AgentRun(agent=agent, status="RUNNING", started_at=datetime.now(timezone.utc))
            db.add(run)
            db.commit()
            run_id = run.id
    except Exception:  # dashboard bookkeeping must not stop trading jobs
        logger.exception("agent run start not recorded: %s", agent)
    status = "FAILED"
    try:
        yield handle
        status = "DONE"
    finally:
        if run_id is not None:
            try:
                with session_factory() as db:
                    run = db.get(AgentRun, run_id)
                    run.status = status
                    run.finished_at = datetime.now(timezone.utc)
                    run.detail = (handle.detail or None) if status == "DONE" else "실패"
                    db.commit()
            except Exception:
                logger.exception("agent run finish not recorded: %s", agent)


def snapshot(db: Session) -> list[dict]:
    """Latest run of every agent, in display order."""
    latest_ids = select(func.max(AgentRun.id)).group_by(AgentRun.agent)
    runs = {run.agent: run for run in db.scalars(select(AgentRun).where(AgentRun.id.in_(latest_ids)))}
    items = []
    for agent, (label, icon, built) in AGENTS.items():
        run = runs.get(agent)
        if not built:
            state = "planned"
        elif run is None:
            state = "idle"
        else:
            state = run.status.lower()
        items.append({
            "id": agent,
            "label": label,
            "icon": icon,
            "state": state,  # planned | idle | running | done | failed
            "started_at": run.started_at.isoformat() if run else None,
            "finished_at": run.finished_at.isoformat() if run and run.finished_at else None,
            "detail": run.detail if run else None,
        })
    return items
