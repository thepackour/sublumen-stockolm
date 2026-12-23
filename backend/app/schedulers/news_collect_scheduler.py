from apscheduler.schedulers.base import BaseScheduler
from sqlalchemy.orm import Session

from app.container import container
from app.core.database import SessionLocal
from app.services.agent_activity import track
from app.services.agent_reports import analysed_symbols, watched_symbols


MAX_STOCKS = 60


def interesting_symbols(db: Session) -> list[str]:
    """The stocks the agents check, then foreign ones analysed in the app lately."""
    return list(dict.fromkeys([*watched_symbols(db), *analysed_symbols(db)]))[:MAX_STOCKS]


def collect_news_job(priority: list[int], stocks: bool = False):
    news_service = container.news_collect_service
    if not stocks and not any(
        container.news_keyword_repository.find_targets_by_priority(p) for p in priority
    ):
        return  # no registered keywords: nothing to do, nothing to show
    with track(SessionLocal, "news") as run:
        results = []
        if stocks:
            with SessionLocal() as db:
                symbols = interesting_symbols(db)
            results.append(news_service.collect_news_for_symbols(symbols))
        results += [news_service.collect_news_with_priority(p) for p in priority]
        run.detail = f"새 기사 {sum(r['news_count'] for r in results)}건"
        failed = sum(r["failed_keywords"] for r in results)
        if failed:
            run.detail += f" · 검색 실패 {failed}"


def register_jobs(scheduler: BaseScheduler):

    scheduler.add_job(
        collect_news_job,
        'cron',
        minute='10',
        args=[[9, 10]],
        kwargs={'stocks': True},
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

