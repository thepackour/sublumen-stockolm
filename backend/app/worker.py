"""Background worker: the only process that runs scheduled jobs.

Run exactly one worker (``python -m app.worker``). The API process no longer
starts a scheduler, so adding uvicorn workers can never run a job twice.
It is also the only process with broker (KIS) keys, so orders can only
be sent from here.
"""
from apscheduler.schedulers.blocking import BlockingScheduler

from app.core.config import settings
from app.core.database import init_db
from app.core.logger import logger
from app.schedulers import embedding_scheduler, news_collect_scheduler, trading_scheduler


def main():
    init_db()
    scheduler = BlockingScheduler(timezone=settings.MARKET_TIMEZONE)
    news_collect_scheduler.register_jobs(scheduler)
    embedding_scheduler.register_jobs(scheduler)
    trading_scheduler.register_jobs(scheduler)
    trading_scheduler.heartbeat_job()
    if settings.KIS_APP_KEY:
        try:
            trading_scheduler.account_sync_job()  # show the balance right away
        except Exception:
            logger.exception("시작 시 계좌 동기화 실패")
    logger.info("worker 시작 (시간대 %s)", settings.MARKET_TIMEZONE)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("worker 종료")


if __name__ == "__main__":
    main()
