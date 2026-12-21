from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.base import BaseScheduler

from app.container import container
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logger import logger
from sqlalchemy import func, select

from app.schemas.trading import Order, RiskLimit, WorkerHeartbeat
from app.services.agent_activity import track


def daily_signal_job():
    with track(SessionLocal, "hub") as hub:
        with track(SessionLocal, "technical") as technical:
            with SessionLocal() as db:
                # Pushes are sent below: as order proposals in stage 2,
                # as plain signal alerts otherwise.
                signals = container.signal_service.run_daily(db, notify=False)
            technical.detail = f"신호 {len(signals)}건"
        # run_daily already skips everything while the kill switch is on;
        # the risk manager sizes and vetoes the stage-2 proposals here.
        with track(SessionLocal, "risk") as risk:
            with SessionLocal() as db:
                paused = any(r.kill_switch for r in db.scalars(select(RiskLimit)))
                orders = container.order_service.handle_new_signals(db, signals)
            proposed = sum(1 for o in orders if o.status == "PROPOSED")
            vetoed = sum(1 for o in orders if o.status == "VETOED")
            if paused:
                risk.detail = "긴급 정지 중"
            elif orders:
                risk.detail = f"제안 {proposed}건 · 차단 {vetoed}건"
            else:
                risk.detail = "통과"
        hub.detail = "장 마감 판단 완료"
    logger.info("장 마감 신호 작업 완료: 신호 %d건, 주문 제안 %d건", len(signals), len(orders))


def _market_now() -> datetime:
    return datetime.now(ZoneInfo(settings.MARKET_TIMEZONE))


def order_submit_job():
    """Send approved orders (09:00-15:15 KST). Only this worker talks to the broker."""
    now = _market_now()
    if not (time(9, 0) <= now.time() <= time(15, 15)):
        return
    with SessionLocal() as db:
        approved = db.scalar(select(func.count()).select_from(Order).where(Order.status == "APPROVED"))
        if not approved:
            container.order_service.expire_stale(db)
            return
    with track(SessionLocal, "order") as order:
        with SessionLocal() as db:
            sent = container.order_service.submit_approved(db)
        order.detail = f"주문 {len(sent)}건 전송"


def fill_sync_job(final: bool = False):
    with SessionLocal() as db:
        open_orders = db.scalar(
            select(func.count()).select_from(Order).where(Order.status.in_(("SUBMITTED", "UNKNOWN")))
        )
    if not open_orders and not final:
        return
    with track(SessionLocal, "order") as order:
        with SessionLocal() as db:
            changed = container.order_service.sync_fills(db, final=final)
        order.detail = f"체결 확인 {len(changed)}건" if changed else "체결 확인"


def account_sync_job():
    with SessionLocal() as db:
        container.order_service.sync_account(db)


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
    # Stage 2 broker jobs. They do nothing until KIS keys are configured.
    if settings.KIS_APP_KEY:
        common = dict(replace_existing=True, coalesce=True, max_instances=1)
        scheduler.add_job(
            order_submit_job, "cron", day_of_week="mon-fri", hour="9-15", minute="*",
            id="order_submit", misfire_grace_time=50, **common,
        )
        scheduler.add_job(
            fill_sync_job, "cron", day_of_week="mon-fri", hour="9-15", minute="*/2",
            id="fill_sync", misfire_grace_time=100, **common,
        )
        scheduler.add_job(
            fill_sync_job, "cron", day_of_week="mon-fri", hour=15, minute=45,
            kwargs={"final": True}, id="fill_sync_final", misfire_grace_time=60 * 60, **common,
        )
        scheduler.add_job(
            # Every day, so a failed first sync (bad key, new account not
            # active yet) is retried and the app shows the latest result.
            account_sync_job, "cron", minute="*/10",
            id="account_sync", misfire_grace_time=300, **common,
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
