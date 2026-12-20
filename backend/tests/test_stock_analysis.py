"""Deep analysis: reuse of valid results, push on completion, follow-up chat, overview."""
import os
from datetime import datetime, timezone

os.environ.setdefault("GEMINI_API_KEY", "test-key")

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import analyses, auth
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.dto.StockInfo import StockInfo
from app.schemas.trading import Device, StockAnalysis
from app.services.notification_service import NotificationService
from app.services.stock_analysis_service import (
    AnalysisCard,
    AnalysisOutput,
    StockAnalysisService,
    next_valid_until,
)
from app.services.stock_overview_service import StockOverviewService

from tests.test_app_api import (  # noqa: F401  (fixtures)
    RecordingPush,
    login,
    make_prices,
    session_factory,
)

SAMSUNG = StockInfo("005930", "삼성전자", "KOSPI", None, None, True, "KRW")


class FakeSearch:
    def find_by_symbol(self, symbol):
        return SAMSUNG


class FakeFdr:
    def get_stock_price(self, symbol, start, end=None):
        frame = make_prices(300).rename(columns={"open": "Open", "close": "Close"})
        frame.index = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=len(frame))
        return frame.loc[str(start):]


class FakeFinancials:
    def get_key_financial_accounts(self, company, year, report_type):
        return {"items": [
            {"fs_div": "CFS", "account_nm": "매출액", "thstrm_amount": "1,000", "frmtrm_amount": "900"},
            {"fs_div": "OFS", "account_nm": "매출액", "thstrm_amount": "500", "frmtrm_amount": "400"},
            {"fs_div": "CFS", "account_nm": "부채총계", "thstrm_amount": "300", "frmtrm_amount": "-"},
            {"fs_div": "CFS", "account_nm": "자본총계", "thstrm_amount": "600", "frmtrm_amount": "550"},
        ]}


class FakeNewsRepo:
    def find_latest_by_stock_ticker(self, symbol, page, size):
        return []


class FakeNewsClient:
    def get_news_by_keyword(self, keyword, size):
        return [{"title": "<b>삼성전자</b> 실적 &amp; 전망", "description": "요약", "originallink": "https://n/1", "pubDate": "x"}]


class FakeTechnical:
    def analyze(self, symbol, strategy, include_history=False):
        return {"strategy_display_name": strategy, "latest": {"signal": "HOLD", "reason": "조건 없음"}}


class FakeLLM:
    def __init__(self):
        self.prompts = []

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if isinstance(prompt, list):
            return type("Msg", (), {"content": "답변입니다."})()
        card = AnalysisCard(label="중립", tone="neutral", summary="요약")
        return AnalysisOutput(overall=card, technical=card, financial=card, news=card, detail="자세히")


@pytest.fixture
def overview():
    return StockOverviewService(FakeSearch(), FakeFdr(), FakeFinancials(), FakeNewsRepo(), FakeNewsClient())


@pytest.fixture
def push():
    return RecordingPush()


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def service(session_factory, overview, push, llm):
    return StockAnalysisService(
        session_factory, overview, FakeTechnical(), NotificationService(push),
        lambda: llm, runner=lambda task: task(),
    )


@pytest.fixture
def client(session_factory, service):
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth.router)
    app.include_router(analyses.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[analyses.get_stock_analysis_service] = lambda: service
    return TestClient(app)


def test_overview_has_chart_financials_and_news(overview):
    data = overview.overview("005930")
    assert data["name"] == "삼성전자" and len(data["chart"]) > 50
    assert data["latest"]["close"] == data["chart"][-1]["close"]
    assert data["financials"]["statement"] == "연결"
    assert [a["name"] for a in data["financials"]["accounts"]] == ["매출액", "부채총계", "자본총계"]
    assert data["financials"]["accounts"][0]["current"] == 1000
    assert data["financials"]["debt_ratio"] == 50.0
    assert data["news"][0]["title"] == "삼성전자 실적 & 전망"


def test_candles_resample_and_carry_indicators(overview):
    day = overview.candles("005930", "day")["candles"]
    week = overview.candles("005930", "week")["candles"]
    month = overview.candles("005930", "month")["candles"]
    assert len(day) == 120 and day[0]["ma60"] is not None and day[-1]["rsi"] is not None
    assert all(c["low"] <= c["close"] <= c["high"] for c in day)
    assert 50 < len(week) <= 104 and len(month) <= 72
    assert week[-1]["close"] == day[-1]["close"]
    assert month[0]["ma5"] is None  # not enough months for the first ones
    with pytest.raises(Exception):
        overview.candles("005930", "hour")


def test_valid_until_is_next_weekday_close():
    friday_evening = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)  # 18:00 KST Fri
    assert next_valid_until(friday_evening) == datetime(2026, 12, 21, 7, 0, tzinfo=timezone.utc)
    monday_morning = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)  # 09:00 KST Mon
    assert next_valid_until(monday_morning) == datetime(2026, 12, 21, 7, 0, tzinfo=timezone.utc)


def test_analysis_runs_once_pushes_and_is_reused(client, session_factory, push, llm):
    headers = login(client)
    with session_factory() as db:
        db.add(Device(user_id=1, expo_push_token="ExponentPushToken[abc123]", platform="android"))
        db.commit()

    first = client.post("/api/v1/analyses", json={"symbol": "005930"}, headers=headers).json()
    assert first["reused"] is False
    done = client.get(f"/api/v1/analyses/{first['id']}", headers=headers).json()
    assert done["status"] == "DONE" and done["valid"]
    assert [c["title"] for c in done["cards"]] == ["종합 의견", "차트·기술", "재무", "뉴스"]
    assert push.sent[0][0]["data"] == {"type": "analysis", "analysis_id": first["id"], "symbol": "005930"}

    again = client.post("/api/v1/analyses", json={"symbol": "005930"}, headers=headers).json()
    assert again["reused"] is True and again["id"] == first["id"]
    assert len(llm.prompts) == 1

    cards = client.get("/api/v1/analyses", headers=headers).json()
    assert [c["symbol"] for c in cards] == ["005930"]
    assert client.get("/api/v1/analyses", params={"symbol": "005930"}, headers=headers).json()[0]["id"] == first["id"]


def test_expired_analysis_runs_again(client, session_factory, llm):
    headers = login(client)
    first = client.post("/api/v1/analyses", json={"symbol": "005930"}, headers=headers).json()
    with session_factory() as db:
        db.get(StockAnalysis, first["id"]).valid_until = datetime(2020, 1, 1, tzinfo=timezone.utc)
        db.commit()
    second = client.post("/api/v1/analyses", json={"symbol": "005930"}, headers=headers).json()
    assert second["reused"] is False and second["id"] != first["id"]
    assert len(llm.prompts) == 2


def test_follow_up_chat_uses_the_analysis(client, llm):
    headers = login(client)
    first = client.post("/api/v1/analyses", json={"symbol": "005930"}, headers=headers).json()
    response = client.post(
        f"/api/v1/analyses/{first['id']}/chat",
        json={"messages": [{"role": "user", "content": "왜 중립이야?"}]},
        headers=headers,
    )
    assert response.status_code == 200 and response.json()["answer"] == "답변입니다."
    system = llm.prompts[-1][0].content
    assert "삼성전자" in system and "자세히" in system
    bad = client.post(
        f"/api/v1/analyses/{first['id']}/chat",
        json={"messages": [{"role": "assistant", "content": "hi"}]},
        headers=headers,
    )
    assert bad.status_code in (400, 422)


def test_analysis_needs_login(client):
    assert client.get("/api/v1/analyses").status_code == 401


def test_slow_part_does_not_hold_up_the_overview():
    import time

    class SlowFinancials:
        def get_key_financial_accounts(self, *args):
            time.sleep(2)
            return {"items": []}

    service = StockOverviewService(
        FakeSearch(), FakeFdr(), SlowFinancials(), FakeNewsRepo(), FakeNewsClient(), part_timeout=0.3
    )
    started = time.monotonic()
    data = service.overview("005930")
    assert time.monotonic() - started < 1.5
    assert data["financials"] is None and data["chart"] and data["news"]
