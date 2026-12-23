"""News collection: searched by the stocks the user cares about."""
import os
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("GEMINI_API_KEY", "test-key")

import pytest

from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.dto.StockInfo import StockInfo
from app.repositories.postgres_news_repository import NewsRepository
from app.schedulers import news_collect_scheduler as scheduler
from app.schemas.trading import Position, StockAnalysis, StrategyConfig
from app.services.news_collect_service import NewsCollectService
from tests.test_app_api import session_factory  # noqa: F401 (fixture)

NAMES = {"005930": "삼성전자", "000660": "SK하이닉스"}


def article(number, **changes):
    return {
        "title": f"기사 {number}", "originallink": f"https://n/{number}", "description": "요약",
        "pubDate": "Wed, 23 Dec 2026 21:00:00 +0900", **changes,
    }


class FakeSearch:
    def find_by_symbol(self, symbol):
        if symbol not in NAMES:
            raise ProjectException(ErrorCode.STOCK404_1)
        return StockInfo(symbol, NAMES[symbol], "KOSPI", None, None, True, "KRW")


class FakeClient:
    def __init__(self, results):
        self.results, self.searched = results, []

    def get_news_by_news_keyword(self, keyword):
        self.searched.append(keyword.keyword)
        result = self.results.get(keyword.keyword, [])
        if isinstance(result, Exception):
            raise result
        return result


class FakeNewsRepo:
    def __init__(self):
        self.saved = []

    def save_all(self, rows):
        self.saved += rows
        return [SimpleNamespace(**row) for row in rows]


def make(results, embed=lambda news: ["vector"]):
    repo, client = FakeNewsRepo(), FakeClient(results)
    service = NewsCollectService(
        repo, SimpleNamespace(save_all=lambda rows: None), None, client,
        SimpleNamespace(embed_news=embed), FakeSearch(),
    )
    return service, repo, client


def test_stocks_are_searched_by_name_and_unknown_codes_skipped():
    service, repo, client = make({"삼성전자": [article(1)]})
    result = service.collect_news_for_symbols(["005930", "003500", "000660"])
    assert client.searched == ["삼성전자", "SK하이닉스"]
    assert result["news_count"] == 1 and result["failed_keywords"] == 0
    assert repo.saved[0]["stock_ticker"] == "005930"


def test_unstorable_articles_do_not_stop_the_rest():
    service, repo, _ = make({"삼성전자": [
        article(1, originallink="https://n/" + "a" * 300),
        article(2, title="가" * 300),
        article(3, originallink="", link="https://naver/3"),
        article(4, pubDate="?"),
    ]})
    service.collect_news_for_symbols(["005930"])
    assert [row["url"] for row in repo.saved] == ["https://n/2", "https://naver/3"]
    assert len(repo.saved[0]["title"]) == 255


def test_one_failed_search_is_counted_and_all_failed_raises():
    service, _, _ = make({"삼성전자": RuntimeError("x"), "SK하이닉스": [article(1)]})
    result = service.collect_news_for_symbols(["005930", "000660"])
    assert result["news_count"] == 1 and result["failed_keywords"] == 1
    with pytest.raises(RuntimeError):
        service.collect_news_for_symbols(["005930"])


def test_embedding_failure_keeps_the_news():
    def fail(news):
        raise RuntimeError("quota")

    service, _, _ = make({"삼성전자": [article(1)]}, embed=fail)
    result = service.collect_news_for_symbols(["005930"])
    assert result["news_count"] == 1 and result["not_embedded"] == 1


def test_saving_nothing_does_not_touch_the_database():
    assert NewsRepository(None).save_all([]) == []


def test_interesting_stocks_come_from_strategies_holdings_and_recent_analyses(session_factory):
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        db.add(StrategyConfig(user_id=1, name="s", strategy="sma_crossover", symbols=["005930"]))
        db.add(Position(account_type="PAPER", symbol="000660", quantity=1))
        for symbol, days in (("035720", 1), ("005930", 2), ("035420", 60)):
            db.add(StockAnalysis(
                user_id=1, symbol=symbol, name=symbol, status="DONE",
                created_at=now - timedelta(days=days),
            ))
        db.commit()
        assert scheduler.interesting_symbols(db) == ["000660", "005930", "035720"]


def test_keyword_jobs_without_keywords_leave_the_dashboard_alone(monkeypatch):
    runs = []

    def track(factory, agent):
        runs.append(SimpleNamespace(detail=None))
        return nullcontext(runs[-1])

    service, _, _ = make({"삼성전자": [article(1)]})
    keywords = SimpleNamespace(find_targets_by_priority=lambda p: [])
    service.news_keyword_repository = keywords
    monkeypatch.setattr(scheduler, "track", track)
    monkeypatch.setattr(scheduler, "SessionLocal", lambda: nullcontext(None))
    monkeypatch.setattr(scheduler, "interesting_symbols", lambda db: ["005930"])
    monkeypatch.setattr(scheduler, "container", SimpleNamespace(
        news_collect_service=service, news_keyword_repository=keywords
    ))
    scheduler.collect_news_job([7, 8])
    assert runs == []
    scheduler.collect_news_job([9, 10], stocks=True)
    assert runs[0].detail == "새 기사 1건"
