import threading

from app.ai.tools import (
    BacktestTool,
    FinancialStatementTool,
    StockTool,
    TechnicalAnalysisTool,
)
from app.ai.tools.news_tools import NewsTool
from app.clients.dart_client import DartClient
from app.clients.expo_push_client import ExpoPushClient
from app.clients.fdr_client import FdrClient
from app.services.stock_search_service import StockSearchService
from app.clients.gemini_embedding import EmbeddingClient
from app.clients.news_client import NewsClient
from app.core.config import settings
from app.core.logger import logger
from app.core.database import SessionLocal
from app.repositories.news_keyword_repository import NewsKeywordRepository
from app.repositories.corp_info_repository import CorpInfoRepository
from app.repositories.postgres_news_embedding_repository import NewsEmbeddingRepository
from app.repositories.postgres_news_repository import NewsRepository
from app.services.exchange_rate_service import ExchangeRateService
from app.services.financial_statement_service import FinancialStatementService
from app.services.news_collect_service import NewsCollectService
from app.services.news_embedding_service import NewsEmbeddingService
from app.services.news_query_service import NewsQueryService
from app.services.stock_query_service import StockQueryService
from app.services.backtest_service import BacktestService
from app.services.notification_service import NotificationService
from app.services.signal_service import SignalService
from app.services.technical_analysis_service import TechnicalAnalysisService
from app.services.stock_overview_service import StockOverviewService
from app.services.stock_analysis_service import StockAnalysisService


def _analysis_llm():
    # Imported lazily: the chat agent module builds its LLM client on import.
    from app.ai.agent import llm
    return llm


class Container:

    def __init__(self):

        # repositories
        self.news_repository = NewsRepository(SessionLocal)
        self.news_embedding_repository = NewsEmbeddingRepository(SessionLocal)
        self.news_keyword_repository = NewsKeywordRepository(SessionLocal)
        self.corp_info_repository = CorpInfoRepository(SessionLocal)

        # clients
        self.news_client = NewsClient()
        self.dart_client = DartClient(
            settings.DART_API_KEY,
            settings.DART_BASE_URL,
            settings.DART_TIMEOUT_SECONDS,
        )
        self.embedding_client = EmbeddingClient()
        self.fdr_client = FdrClient()
        self.expo_push_client = ExpoPushClient()
        self.stock_search_service = StockSearchService(
            self.fdr_client,
            settings.STOCK_CATALOG_CACHE_TTL_SECONDS,
        )

        # services
        self.news_embedding_service = NewsEmbeddingService(
            self.embedding_client
        )
        self.stock_query_service = StockQueryService(
            self.stock_search_service,
            self.fdr_client,
        )
        self.exchange_rate_service = ExchangeRateService(self.fdr_client)
        self.technical_analysis_service = TechnicalAnalysisService(self.fdr_client)
        self.backtest_service = BacktestService(self.technical_analysis_service)
        self.notification_service = NotificationService(self.expo_push_client)
        self.signal_service = SignalService(
            self.technical_analysis_service,
            self.notification_service,
        )
        self.financial_statement_service = FinancialStatementService(
            self.dart_client,
            self.corp_info_repository,
        )
        self.news_query_service = NewsQueryService(
            self.news_repository,
            self.news_embedding_repository,
            self.stock_search_service,
            self.embedding_client
        )
        self.news_collect_service = NewsCollectService(
            self.news_repository,
            self.news_embedding_repository,
            self.news_keyword_repository,
            self.news_client,
            self.news_embedding_service,
            self.stock_search_service,
        )
        self.stock_overview_service = StockOverviewService(
            self.stock_search_service,
            self.fdr_client,
            self.financial_statement_service,
            self.news_repository,
            self.news_client,
        )
        self.stock_analysis_service = StockAnalysisService(
            SessionLocal,
            self.stock_overview_service,
            self.technical_analysis_service,
            self.notification_service,
            _analysis_llm,
        )

        # tools
        self.stock_tool = StockTool(
            self.stock_query_service,
            self.stock_search_service,
        )
        self.news_tool = NewsTool(
            self.news_query_service,
            self.news_collect_service,
        )
        self.financial_statement_tool = FinancialStatementTool(
            self.financial_statement_service
        )
        self.technical_analysis_tool = TechnicalAnalysisTool(
            self.technical_analysis_service,
            self.stock_search_service,
        )
        self.backtest_tool = BacktestTool(
            self.backtest_service,
            self.stock_search_service,
        )


    def initialize(self):
        # self.news_keyword_repository.initialize()
        # Loading the stock list (KRX + NASDAQ) takes a while, and so does the
        # DART company list on a fresh database. Do both in the background at
        # startup so the first search or stock page is not the one that waits.
        threading.Thread(target=self._warm_up, daemon=True, name="warm-up").start()

    def _warm_up(self):
        try:
            self.stock_search_service.search("삼성전자", 1)
        except Exception:
            logger.exception("stock list warm-up failed")
        try:
            if self.corp_info_repository.find_by_stock_code("005930") is None:
                self.financial_statement_service._refresh_corp_catalog_once()
        except Exception:
            logger.exception("DART company list warm-up failed")

    def shutdown(self):
        pass

container = Container()
