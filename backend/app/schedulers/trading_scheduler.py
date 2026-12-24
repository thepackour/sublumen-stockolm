from datetime import datetime, time, timezone
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from apscheduler.schedulers.base import BaseScheduler

from app.container import container
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logger import logger
from app.core.market_calendar import is_trading_day
from sqlalchemy import func, select

from app.schemas.trading import (
    AgentReport,
    AgentRun,
    Order,
    RiskLimit,
    StrategyConfig,
    WorkerHeartbeat,
)
from app.services.agent_activity import track
from app.services.hub_agent import count_text
from app.services.order_service import IN_FLIGHT
from app.services.signal_service import market_today


# Held while an agent works, so that the next step can wait for it.
_busy = {agent: Lock() for agent in ("news", "financial", "sentiment", "technical")}
HUB_WAIT_SECONDS = 20 * 60


def _wait_for_opinions():
    """The more stocks, the longer the agents take; the hub needs them finished."""
    deadline = monotonic() + HUB_WAIT_SECONDS
    for agent, lock in _busy.items():
        if lock.acquire(timeout=max(0, deadline - monotonic())):
            lock.release()
        else:
            logger.warning("%s 의견이 끝나지 않아 기다리지 않고 판단합니다.", agent)


def popular_job():
    """Pick today's popular stocks and collect their news before it is judged."""
    today = market_today()
    if not is_trading_day(today):
        return
    with _busy["news"], track(SessionLocal, "news") as run:
        with SessionLocal() as db:
            picks = container.popular_stock_service.run(db, today)
        news = container.news_collect_service.collect_news_for_symbols(
            [pick.symbol for pick in picks]
        )
        run.detail = f"인기 종목 {len(picks)}개 · 새 기사 {news['news_count']}건"


def news_job():
    """Judge recent news of the watched stocks, for the hub."""
    with _busy["news"], track(SessionLocal, "news") as run:
        with SessionLocal() as db:
            run.detail = container.news_agent.run(db)


def financial_job():
    """Financial check of the watched stocks, before the 16:10 signal job.

    A failure here never holds up the signals; the hub is told what is missing.
    """
    with _busy["financial"], track(SessionLocal, "financial") as run:
        with SessionLocal() as db:
            run.detail = container.financial_agent.run(db)


def sentiment_job():
    """Mood of community posts about the watched stocks, for the hub."""
    with _busy["sentiment"], track(SessionLocal, "sentiment") as run:
        with SessionLocal() as db:
            run.detail = container.sentiment_agent.run(db)


def technical_job():
    """Chart check of the watched stocks, for the hub. The strategies' signals are
    computed separately in ``daily_signal_job``."""
    with _busy["technical"], track(SessionLocal, "technical") as run:
        with SessionLocal() as db:
            run.detail = container.technical_agent.run(db)


def _hub_decisions(signals: list) -> list | None:
    """The hub's decisions of today; None when it is off."""
    if not settings.HUB_ENABLED:
        return None
    today = market_today()
    if not is_trading_day(today):
        return []
    _wait_for_opinions()
    with SessionLocal() as db:
        decisions = container.hub_agent.run(db, today)
        read = {(decision.user_id, decision.symbol) for decision in decisions}
        for signal in signals:
            signal = db.merge(signal)
            config = db.get(StrategyConfig, signal.strategy_config_id)
            if (config.user_id, signal.symbol) in read:
                signal.status = "REVIEWED"
        db.commit()
    return decisions


def _stop_losses() -> list:
    """Sells of holdings that fell too far; a failure must not hold up the rest."""
    today = market_today()
    if not settings.KIS_APP_KEY or not is_trading_day(today):
        return []
    try:
        with SessionLocal() as db:
            return container.order_service.stop_losses(db, today)
    except Exception:
        logger.exception("손절 확인 실패")
        return []


def daily_signal_job():
    # First, so that a slow or failing hub can never hold up a stop-loss.
    stops = _stop_losses()
    with track(SessionLocal, "hub") as hub:
        with track(SessionLocal, "technical") as technical:
            with SessionLocal() as db:
                # Pushes are sent below: as order proposals or automatic orders,
                # as plain signal alerts otherwise.
                signals = container.signal_service.run_daily(db, notify=False)
            technical.detail = f"신호 {len(signals)}건"
        # The hub weighs these signals with the other opinions (HUB_ENABLED).
        decisions = _hub_decisions(signals)
        # run_daily already skips everything while the kill switch is on;
        # the risk manager sizes and vetoes the stage-2 proposals here.
        with track(SessionLocal, "risk") as risk:
            with SessionLocal() as db:
                paused = any(r.kill_switch for r in db.scalars(select(RiskLimit)))
                if decisions is None:
                    orders = container.order_service.handle_new_signals(db, signals)
                else:
                    orders = container.order_service.handle_hub_decisions(
                        db, [db.merge(decision) for decision in decisions]
                    )
            orders = [*stops, *orders]
            proposed = sum(1 for o in orders if o.status in ("PROPOSED", "APPROVED"))
            vetoed = sum(1 for o in orders if o.status == "VETOED")
            if paused:
                risk.detail = "긴급 정지 중"
            elif orders:
                risk.detail = f"제안 {proposed}건 · 차단 {vetoed}건"
            else:
                risk.detail = "통과"
        hub.detail = count_text(decisions) if decisions else "장 마감 판단 완료"
    if decisions:
        # The decisions and orders are done; a failure here only costs the summary.
        try:
            explain_job()
        except Exception:
            logger.exception("하루 요약 실패")
    logger.info("장 마감 신호 작업 완료: 신호 %d건, 주문 제안 %d건", len(signals), len(orders))


def explain_job():
    """Summarise the hub's latest decisions for the app and the dashboard."""
    with track(SessionLocal, "explainer") as run:
        with SessionLocal() as db:
            run.detail = container.explainer_agent.run(db)


def _market_now() -> datetime:
    return datetime.now(ZoneInfo(settings.MARKET_TIMEZONE))


def order_submit_job():
    """Send approved orders (09:00-15:15 KST). Only this worker talks to the broker."""
    now = _market_now()
    if not (time(9, 0) <= now.time() <= time(15, 15)) or not is_trading_day(now.date()):
        return
    with SessionLocal() as db:
        approved = db.scalars(select(Order).where(Order.status == "APPROVED")).all()
        if not approved:
            container.order_service.expire_stale(db)
            return
        if any(order.is_auto for order in approved):
            # Usually done at 08:30; this catches up if it could not run then.
            # Without a result, automatic orders wait and approved ones still go.
            try:
                container.reconciliation_service.run(db)
            except Exception:
                logger.exception("잔고 비교 실패")
    with track(SessionLocal, "order") as order:
        with SessionLocal() as db:
            sent = container.order_service.submit_approved(db)
        order.detail = f"주문 {len(sent)}건 전송"


def reconcile_job():
    """Compare holdings before the market opens (stage 3)."""
    if not is_trading_day(_market_now().date()):
        return
    with SessionLocal() as db:
        container.reconciliation_service.run(db)


def weekly_report_job():
    with SessionLocal() as db:
        container.weekly_report_service.run(db, _market_now().date())


def fill_sync_job(final: bool = False):
    with SessionLocal() as db:
        open_orders = db.scalar(
            select(func.count()).select_from(Order).where(Order.status.in_(IN_FLIGHT))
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
    scheduler.add_job(
        popular_job,
        "cron",
        day_of_week="mon-fri",
        hour=settings.POPULAR_JOB_HOUR,
        minute=settings.POPULAR_JOB_MINUTE,
        id="popular",
        replace_existing=True,
        misfire_grace_time=60 * 60,
        coalesce=True,
        max_instances=1,
    )
    opinion_jobs = (
        ("news", news_job, settings.NEWS_JOB_HOUR, settings.NEWS_JOB_MINUTE),
        ("financial", financial_job, settings.FINANCIAL_JOB_HOUR, settings.FINANCIAL_JOB_MINUTE),
        ("sentiment", sentiment_job, settings.SENTIMENT_JOB_HOUR, settings.SENTIMENT_JOB_MINUTE),
        ("technical", technical_job, settings.TECHNICAL_JOB_HOUR, settings.TECHNICAL_JOB_MINUTE),
    )
    with SessionLocal() as db:
        already_ran = set(db.scalars(select(AgentRun.agent).distinct()))
        # News collection and signals are recorded under these names too, so
        # runs do not tell whether an opinion was made before; the opinions do.
        have_opinions = set(db.scalars(select(AgentReport.agent).distinct()))
        already_ran -= {"news", "technical"} - have_opinions
        if "explainer" not in already_ran and settings.HUB_ENABLED:
            # First start with this agent: explain the last decisions right away.
            scheduler.add_job(explain_job, id="explainer_first", misfire_grace_time=None)
    for agent, job, hour, minute in opinion_jobs:
        scheduler.add_job(
            job,
            "cron",
            day_of_week="mon-fri",
            hour=hour,
            minute=minute,
            id=agent,
            replace_existing=True,
            misfire_grace_time=60 * 60,
            coalesce=True,
            max_instances=1,
        )
        if agent not in already_ran:
            # First start with this agent: do not wait for the next weekday.
            scheduler.add_job(job, id=f"{agent}_first", misfire_grace_time=None)
    # Broker jobs. They do nothing until KIS keys are configured.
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
            # Runs once a day; the later times only retry a failed one.
            reconcile_job, "cron", day_of_week="mon-fri", hour=8, minute="30,40,50",
            id="reconcile", misfire_grace_time=300, **common,
        )
        scheduler.add_job(
            # Saturday; the other days only catch up if the worker was down.
            weekly_report_job, "cron", day_of_week="sat,sun,mon", hour=9, minute=0,
            id="weekly_report", misfire_grace_time=60 * 60 * 6, **common,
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
