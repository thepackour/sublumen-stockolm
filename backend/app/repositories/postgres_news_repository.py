from datetime import datetime

from fastapi import Depends

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.schemas.news import News
from app.core.database import get_db


class NewsRepository:

    def __init__(self, session_factory):
        self.session_factory = session_factory

    def save(self, news: News):
        with self.session_factory() as db:
            db.add(news)
            db.commit()
            db.refresh(news)
            return news

    def save_all(self, news: list[dict]) -> list[News]:
        if not news:
            return []  # an empty VALUES list would insert one blank row
        with self.session_factory() as db:
            stmt = (insert(News)
            .values(news)
            .on_conflict_do_nothing(
                index_elements=["url"]
            )
            .returning(News))

            result = db.execute(stmt)
            db.commit()

            return result.scalars().all()

    def find_by_url(self, url: str):
        with self.session_factory() as db:
            stmt = select(News).where(News.url == url)
            return db.scalar(stmt)

    def find_latest_by_stock_ticker(
            self,
            stock_ticker: str,
            page: int = 1,
            size: int = 10,
    ):
        with self.session_factory() as db:
            stmt = (
                select(News)
                .where(News.stock_ticker == stock_ticker)
                .order_by(News.published_at.desc())
                .offset((page - 1) * size)
                .limit(size)
            )

            return db.scalars(stmt).all()

    def find_by_stock_ticker_since(
            self, stock_ticker: str, since: datetime, limit: int
    ) -> list[News]:
        """Newest first."""
        with self.session_factory() as db:
            return list(db.scalars(
                select(News)
                .where(News.stock_ticker == stock_ticker, News.published_at >= since)
                .order_by(News.published_at.desc())
                .limit(limit)
            ))

    def delete(self, news: News):
        with self.session_factory() as db:
            db.delete(news)
            db.commit()

    def find_all_by_ids(
            self,
            id_list: list[int],
    ) -> list[News]:
        with self.session_factory() as db:
            stmt = (
                select(News)
                .where(News.id.in_(id_list))
            )

            return db.scalars(stmt).all()


def get_news_repository(
    db: Session = Depends(get_db),
):
    return NewsRepository(db)
