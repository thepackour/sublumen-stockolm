from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime

from typing_extensions import deprecated

from app.clients.news_client import NewsClient
from app.core.exceptions import ProjectException
from app.core.logger import logger
from app.dto.StockInfo import StockInfo
from app.repositories.news_keyword_repository import NewsKeywordRepository
from app.repositories.postgres_news_embedding_repository import NewsEmbeddingRepository
from app.repositories.postgres_news_repository import NewsRepository
from app.schemas.news_keyword import NewsKeyword
from app.services.crawlers.crawler_factory import CrawlerFactory
from app.services.news_embedding_service import NewsEmbeddingService
from app.services.stock_search_service import StockSearchService


# news.title and news.url are VARCHAR(255).
NEWS_COLUMN_LENGTH = 255


class NewsCollectService:
    def __init__(
            self,
            news_repository: NewsRepository,
            news_embedding_repository: NewsEmbeddingRepository,
            news_keyword_repository: NewsKeywordRepository,
            news_client: NewsClient,
            news_embedding_service: NewsEmbeddingService,
            stock_search_service: StockSearchService,
    ):
        self.news_repository = news_repository
        self.news_embedding_repository = news_embedding_repository
        self.news_keyword_repository = news_keyword_repository
        self.news_client = news_client
        self.news_embedding_service = news_embedding_service
        self.stock_search_service = stock_search_service

        self.last_collected_at: datetime = datetime.now()

    @deprecated("collect_news_with_priority()를 사용하세요.")
    def collect_news(self) -> dict:
        targets = self.news_keyword_repository.find_collect_targets(datetime.now())
        news = []
        for target in targets:
            data = self.news_client.get_news_by_news_keyword(target)

            stock = self._find_stock(target.keyword)
            if not stock:
                logger.info(
                    "collect_news: No related stocks with the keyword (%s)\n",
                    target
                )

            crawlers = CrawlerFactory()
            for item in data:
                article = None
                try:
                    crawler = crawlers.get_crawler(item["originallink"])
                    article = crawler.get_article(item["originallink"])
                except AttributeError as e:
                    logger.error(
                        "Crawler Error: Cannot parse the article (%s)\n%s",
                        item["originallink"],
                        str(e.obj)
                    )
                news.append(
                    {
                        "title": item["title"],
                        "content": item["description"] if article is None else article,
                        "summary": item["description"], # 요약하는 기능 구현하면 사용하면 바꿀 예정
                        "url": item["originallink"],
                        "published_at": parsedate_to_datetime(item["pubDate"]),
                        "stock_ticker": None if stock is None else stock.symbol,
                        "stock_name": None if stock is None else stock.name,
                    }
                )
        saved_news = self.news_repository.save_all(news)
        embeddings = []
        for n in saved_news: embeddings.extend(self.news_embedding_service.embed_news(n))
        self.news_embedding_repository.save_all(embeddings)

        return {"news_count": len(saved_news), "embeddings_count": len(embeddings)}

    def collect_news_with_priority(self, priority: int) -> dict:
        """Collect for the keywords registered with this priority."""
        targets = self.news_keyword_repository.find_targets_by_priority(priority)
        return self._collect([(t.keyword, self._find_stock(t.keyword)) for t in targets])

    def collect_news_for_symbols(self, symbols: list[str]) -> dict:
        """Collect for stocks, searching by their names."""
        targets = []
        for symbol in symbols:
            try:
                stock = self.stock_search_service.find_by_symbol(symbol)
            except ProjectException:
                logger.warning("뉴스 수집: 모르는 종목 코드라 건너뜁니다 (%s)", symbol)
                continue
            targets.append((stock.name, stock))
        return self._collect(targets)

    def _collect(self, targets: list[tuple[str, StockInfo | None]]) -> dict:
        """Search, store and embed. One bad keyword or article does not stop the rest."""
        news, failed, last_error = [], 0, None
        for keyword, stock in targets:
            try:
                items = self.news_client.get_news_by_news_keyword(
                    NewsKeyword(keyword=keyword)
                )
            except Exception as exc:
                logger.exception("뉴스 검색 실패 (%s)", keyword)
                failed, last_error = failed + 1, exc
                continue
            rows = (self._to_row(item, stock) for item in items)
            news.extend(row for row in rows if row is not None)
        if last_error is not None and failed == len(targets):
            raise last_error  # e.g. a wrong API key: show the run as failed

        saved_news = self.news_repository.save_all(news)
        embeddings, not_embedded = [], 0
        for n in saved_news:
            try:
                embeddings.extend(self.news_embedding_service.embed_news(n))
            except Exception:
                logger.exception("뉴스 임베딩 실패 (%s)", n.url)
                not_embedded += 1
        self.news_embedding_repository.save_all(embeddings)

        return {
            "news_count": len(saved_news),
            "embeddings_count": len(embeddings),
            "failed_keywords": failed,
            "not_embedded": not_embedded,
        }

    @staticmethod
    def _to_row(item: dict, stock: StockInfo | None) -> dict | None:
        """A news table row, or None when the article cannot be stored."""
        url = item.get("originallink") or item.get("link")
        title = item.get("title")
        if not title or not url or len(url) > NEWS_COLUMN_LENGTH:
            logger.info("뉴스 수집: 저장할 수 없는 기사를 건너뜁니다 (%s)", url)
            return None
        try:
            published_at = parsedate_to_datetime(item["pubDate"])
        except (KeyError, TypeError, ValueError):
            logger.info("뉴스 수집: 날짜를 읽을 수 없는 기사를 건너뜁니다 (%s)", url)
            return None
        return {
            "title": title[:NEWS_COLUMN_LENGTH],
            "content": item.get("description"),  # 크롤러 도입하면 바꿀 예정
            "summary": item.get("description"),
            "url": url,
            "published_at": published_at,
            "stock_ticker": None if stock is None else stock.symbol,
            "stock_name": None if stock is None else stock.name,
        }

    def _find_stock(self, keyword: str):
        try:
            stocks = self.stock_search_service.search(keyword, limit=1)
        except Exception:
            logger.exception(
                "Failed to resolve a stock for news keyword (%s)",
                keyword,
            )
            return None
        return stocks[0] if stocks else None

    def collect_latest_news_for_agent(
            self,
            keyword: str,
            limit = 10
    ) -> str:
        news_list = self.news_client.get_news_by_keyword(keyword, limit)

        contexts = []
        for news in news_list:
            contexts.append(
                f"""
                [뉴스]
    
                제목:
                {news["title"]}
    
                요약:
                {news["description"]}
    
                발행일:
                {news["pubDate"]}
    
                URL:
                {news["originallink"]}
                """
            )

        return "\n\n".join(contexts)
