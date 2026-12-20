from apscheduler.schedulers.base import BaseScheduler

from app.container import container
from app.core.database import SessionLocal
from app.services.agent_activity import track


def collect_news_job(priority: list[int]):
    news_service = container.news_collect_service
    with track(SessionLocal, "news") as run:
        count = 0
        for p in priority:
            result = news_service.collect_news_with_priority(p) or {}
            count += int(result.get("news_count", 0))
        run.detail = f"새 기사 {count}건"


def register_jobs(scheduler: BaseScheduler):

    scheduler.add_job(
        collect_news_job,
        'cron',
        minute='10',
        args=[[9, 10]],
        id='news_collect_9_10',
        replace_existing=True
    )

    scheduler.add_job(
        collect_news_job,
        'cron',
        minute='30',
        args=[[7, 8]],
        id='news_collect_7_8',
        replace_existing=True
    )

    scheduler.add_job(
        collect_news_job,
        'cron',
        hour='2',
        args=[[5, 6]],
        id='news_collect_5_6',
        replace_existing=True
    )

    scheduler.add_job(
        collect_news_job,
        'cron',
        hour='12',
        args=[[3, 4]],
        id='news_collect_3_4',
        replace_existing=True
    )

    scheduler.add_job(
        collect_news_job,
        'interval',
        hours=48,
        args=[[1, 2]],
        id='news_collect_1_2',
        replace_existing=True
    )

