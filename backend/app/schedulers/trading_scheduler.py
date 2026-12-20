from datetime import datetime, timezone

from apscheduler.schedulers.base import BaseScheduler

from app.container import container
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logger import logger
from sqlalchemy import select

from app.schemas.trading import RiskLimit, WorkerHeartbeat
from app.services.agent_activity import track


def daily_signal_job():
    with track(SessionLocal, "hub") as hub:
        with track(SessionLocal, "technical") as technical:
            with SessionLocal() as db:
                signals = container.signal_service.run_daily(db)
            technical.detail = f"신호 {len(signals)}건"
        # run_daily already skips everything while the kill switch is on;
        # this records that gate for the dashboard.
        with track(SessionLocal, "risk") as risk:
            with SessionLocal() as db:
                paused = any(r.kill_switch for r in db.scalars(select(RiskLimit)))
            risk.detail = "긴급 정지 중" if paused else "통과"
        hub.detail = "장 마감 판단 완료"
    logger.info("장 마감 신호 작업 완료: 신호 %d건", len(signals))


def heartbeat_job():
    with SessionLocal() as db:
        beat = db.get(WorkerHeartbeat, "worker")
        now = datetime.now(timezone.utc)
        if beat is None:
            db.add(WorkerHeartbeat(name="worker", beat_at=now))
        else:
            beat.beat_at = now
        db.commit()


def register_jobs(scheduler: BaseScheduler):
    scheduler.add_job(
        daily_signal_job,
        "cron",
        day_of_week="mon-fri",
        hour=settings.SIGNAL_JOB_HOUR,
        minute=settings.SIGNAL_JOB_MINUTE,
        id="daily_signals",
        replace_existing=True,
        misfire_grace_time=60 * 60,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        heartbeat_job,
        "interval",
        minutes=1,
        id="heartbeat",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
