import hashlib
import threading
from datetime import timezone

from app.ai.tools import (
    BacktestTool,
    FinancialStatementTool,
    StockTool,
    TechnicalAnalysisTool,
)
from app.ai.tools.news_tools import NewsTool
from app.clients.dart_client import DartClient
from app.clients.expo_push_client import ExpoPushClient
from app.clients.jongto_client import JongtoClient
from app.clients.sec_client import SecClient
from app.clients.kis_client import KisClient, KisRankingClient, StoredToken
from app.clients.krx_client import KrxClient
from app.clients.fdr_client import FdrClient
from app.services.stock_search_service import StockSearchService
from app.clients.openai_embedding import EmbeddingClient
from app.clients.news_client import NewsClient
from app.core.config import settings
from app.core.logger import logger
from app.core.database import SessionLocal
from app.repositories.news_keyword_repository import NewsKeywordRepository
from app.repositories.corp_info_repository import CorpInfoRepository
from app.repositories.postgres_news_embedding_repository import NewsEmbeddingRepository
from app.repositories.postgres_news_repository import NewsRepository
from app.services.explainer_agent import ExplainerAgent
from app.services.exchange_rate_service import ExchangeRateService
from app.services.financial_agent import FinancialAgent
from app.services.financial_statement_service import FinancialStatementService
from app.services.hub_agent import HubAgent
from app.services.news_agent import NewsAgent
from app.services.news_collect_service import NewsCollectService
from app.services.news_embedding_service import NewsEmbeddingService
from app.services.news_query_service import NewsQueryService
from app.services.stock_query_service import StockQueryService
from app.services.backtest_service import BacktestService
from app.services.notification_service import NotificationService
from app.services.order_service import OrderService
from app.services.popular_stocks import PopularStockService
from app.services.reconciliation_service import ReconciliationService
from app.services.market_filter import MarketFilter
from app.services.scorecard import Scorecard
from app.services.weekly_report_service import WeeklyReportService
from app.services.sentiment_agent import SentimentAgent
from app.services.signal_service import SignalService
from app.services.technical_agent import TechnicalAgent
from app.services.technical_analysis_service import TechnicalAnalysisService
from app.services.us_reports import UsReports
from app.services.stock_overview_service import StockOverviewService
from app.services.stock_analysis_service import StockAnalysisService
from app.services.strategy_maker import StrategyMaker


def build_llm(
    effort: str = "low", timeout: int = 60, max_retries: int = 2, model: str | None = None,
):
    """An OpenAI chat model. ``effort`` is how long it may think: none, low, medium...

    No temperature: OpenAI refuses it whenever the model thinks before answering.
    """
    from langchain_openai import ChatOpenAI  # lazy: slow to import
    return ChatOpenAI(
        model=model or settings.LLM_MODEL,
        reasoning_effort=effort,
        timeout=timeout,
        max_retries=max_retries,
        api_key=settings.OPENAI_API_KEY,
    )


def build_hub_llm(model: str):
    """The hub weighs opinions against each other, so it gets time to think.

    Equal answers are checked by asking again (see HubAgent).
    """
    return build_llm("medium", timeout=90, model=model)


def _token_key(env: str, app_key: str) -> str:
    """A token belongs to one app key: changing kis.env must not reuse the old one."""
    digest = hashlib.sha256(f"{env}:{app_key}".encode()).hexdigest()
    return digest[:10]  # broker_tokens.env is VARCHAR(10)


def _load_kis_token(key: str) -> StoredToken | None:
    from app.schemas.trading import BrokerToken

    with SessionLocal() as db:
        row = db.get(BrokerToken, key)
        if row is None:
            return None
        expires_at = row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        return StoredToken(row.access_token, expires_at)


def _save_kis_token(key: str, token: StoredToken) -> None:
    from app.schemas.trading import BrokerToken

    with SessionLocal() as db:
        db.merge(BrokerToken(
            env=key, access_token=token.access_token, expires_at=token.expires_at
        ))
        db.commit()


def _kis_options(env: str, app_key: str) -> dict:
    key = _token_key(env, app_key)
    return dict(
        load_token=lambda: _load_kis_token(key),
        save_token=lambda token: _save_kis_token(key, token),
        min_interval=settings.KIS_MIN_INTERVAL_SECONDS,
    )


def build_kis_ranking_client() -> KisRankingClient | None:
    """For rankings only: the live key if there is one, else the paper key."""
    if settings.KIS_RANKING_APP_KEY:
        return KisRankingClient(
            settings.KIS_RANKING_APP_KEY, settings.KIS_RANKING_APP_SECRET, settings.KIS_LIVE_URL,
            **_kis_options("live", settings.KIS_RANKING_APP_KEY),
        )
    if settings.KIS_APP_KEY:
        return KisRankingClient(
            settings.KIS_APP_KEY, settings.KIS_APP_SECRET, settings.KIS_PAPER_URL,
            **_kis_options(settings.KIS_ENV, settings.KIS_APP_KEY),
        )
    return None


def build_kis_client() -> KisClient | None:
    """KIS client from env, or None when the keys are not set (API container)."""
    if not settings.KIS_APP_KEY:
        return None
    if settings.KIS_ENV != "paper":
        raise ValueError("2단계에서는 KIS_ENV=paper(모의투자)만 지원합니다.")
    return KisClient(
        settings.KIS_APP_KEY,
        settings.KIS_APP_SECRET,
        settings.KIS_ACCOUNT_NO,
        settings.KIS_PAPER_URL,
        **_kis_options(settings.KIS_ENV, settings.KIS_APP_KEY),
    )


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
        self.us_reports = UsReports(SecClient(settings.SEC_CONTACT_EMAIL))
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
        self.market_filter = MarketFilter(self.fdr_client.get_stock_price)
        # Broker access is built lazily and only ever used by the worker.
        self.order_service = OrderService(
            build_kis_client, self.notification_service,
            buy_danger=lambda symbol: self.news_agent.buy_danger(symbol),
            explain=lambda decision, name: self.explainer_agent.push_text(decision, name),
            market_block=self.market_filter.buy_block,
        )
        self.reconciliation_service = ReconciliationService(
            self.order_service, self.notification_service
        )
        self.weekly_report_service = WeeklyReportService(
            self.notification_service,
            Scorecard(self.technical_analysis_service.load_prices, self.fdr_client.get_stock_price),
        )
        self.financial_statement_service = FinancialStatementService(
            self.dart_client,
            self.corp_info_repository,
        )
        self.financial_agent = FinancialAgent(
            self.financial_statement_service, llm_factory=build_llm, us_reports=self.us_reports,
        )
        self.technical_agent = TechnicalAgent(self.technical_analysis_service, build_llm)
        self.sentiment_agent = SentimentAgent(JongtoClient(), build_llm)
        self.news_agent = NewsAgent(
            self.news_repository, self.financial_statement_service, build_llm,
            us_reports=self.us_reports,
        )
        self.popular_stock_service = PopularStockService(KrxClient(), build_kis_ranking_client)
        self.hub_agent = HubAgent(
            lambda: build_hub_llm(settings.HUB_MODEL), market_block=self.market_filter.buy_block
        )
        # A push waits 10 seconds at most, then goes out with the hub's own words.
        self.explainer_agent = ExplainerAgent(
            build_llm, lambda: build_llm("none", timeout=10, max_retries=1)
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
            us_reports=self.us_reports,
        )
        self.stock_analysis_service = StockAnalysisService(
            SessionLocal,
            self.stock_overview_service,
            self.technical_analysis_service,
            self.notification_service,
            # Runs in the background, so it may think longer than the chat.
            lambda: build_llm("medium", timeout=180),
            chat_llm_factory=build_llm,
            financial_agent=self.financial_agent,
            disclosure_risks=self.news_agent.disclosure_risks,
        )
        self.strategy_maker = StrategyMaker(
            SessionLocal,
            self.technical_analysis_service,
            self.notification_service,
            lambda: build_llm("medium", timeout=180),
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
