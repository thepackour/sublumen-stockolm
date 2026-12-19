"""Background worker: the only process that runs scheduled jobs.

Run exactly one worker (``python -m app.worker``). The API process no longer
starts a scheduler, so adding uvicorn workers can never run a job twice.
Later stages will also place broker orders only from here.
"""
from apscheduler.schedulers.blocking import BlockingScheduler

from app.core.config import settings
from app.core.database import init_db
from app.core.logger import logger
from app.schedulers import news_collect_scheduler, trading_scheduler


def main():
    init_db()
    scheduler = BlockingScheduler(timezone=settings.MARKET_TIMEZONE)
    news_collect_scheduler.register_jobs(scheduler)
    trading_scheduler.register_jobs(scheduler)
    trading_scheduler.heartbeat_job()
    logger.info("worker 시작 (시간대 %s)", settings.MARKET_TIMEZONE)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("worker 종료")


if __name__ == "__main__":
    main()
