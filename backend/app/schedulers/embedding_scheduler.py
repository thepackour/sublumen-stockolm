from apscheduler.schedulers.base import BaseScheduler

from app.container import container
from app.core.logger import logger

# News embedded per run; the rest waits for the next hour.
BATCH = 200


def embed_missing_news_job():
    """Embed stored news that has none: after a model change, a failed call or
    a time without an API key."""
    if not container.embedding_client.configured:
        return
    repository = container.news_embedding_repository
    done = failed = 0
    for news in repository.find_news_without_embedding(BATCH):
        try:
            repository.save_all(container.news_embedding_service.embed_news(news))
            done += 1
        except Exception:
            logger.exception("뉴스 임베딩 실패 (news %d)", news.id)
            failed += 1
            if failed >= 3 and not done:
                break  # a wrong key or an outage: try again next hour
    if done or failed:
        logger.info("빠진 뉴스 임베딩: %d건 완료, %d건 실패", done, failed)


def register_jobs(scheduler: BaseScheduler):
    scheduler.add_job(
        embed_missing_news_job,
        "cron",
        minute=40,
        id="embed_missing_news",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=600,
    )
