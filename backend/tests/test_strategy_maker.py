"""Strategies made from conditions: the rules, the tests on past prices, the API."""
import os
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1 import auth, public, strategy_configs, strategy_ideas
from app.core.config import settings
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.schemas.trading import Device, Signal, StrategyConfig, StrategyIdea
from app.services.notification_service import NotificationService
from app.services.signal_service import SignalService
from app.services.stock_query_service import StockQueryService
from app.services.strategy_maker import Candidates, StrategyMaker, _summary, verdict
from app.services.technical_analysis_service import TechnicalAnalysisService
from app.technical_analysis import get_strategy, rules
from app.technical_analysis.backtester import run_backtest
from app.technical_analysis.strategies import StrategyParameterError

from tests.test_app_api import (  # noqa: F401  (fixtures)
    TOKEN,
    KnownStocks,
    RecordingPush,
    login,
    session_factory,
)

TODAY = date(2026, 12, 31)
NOW = datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc)
DIP = {
    "buy": [{"kind": "price_drop", "days": 10, "value": 5}, {"kind": "price_rise", "days": 1, "value": 1}],
    "sell": [{"kind": "price_rise", "days": 10, "value": 5}],
}
TREND = {
    "buy": [{"kind": "average_cross_up", "days": 5, "value": 20}],
    "sell": [{"kind": "average_cross_down", "days": 5, "value": 20}],
}
NEVER = {
    "buy": [{"kind": "price_drop", "days": 1, "value": 60}],
    "sell": [{"kind": "price_rise", "days": 1, "value": 100}],
}


def frame(closes, volumes=None):
    data = {"open": closes, "close": closes, "volume": volumes or [100] * len(closes)}
    return pd.DataFrame(data, index=pd.bdate_range("2026-01-01", periods=len(closes)), dtype=float)


def long_prices(days=1900, seed=3):
    rng = np.random.default_rng(seed)
    close = 1000 * np.exp(np.cumsum(rng.normal(0.0002, 0.02, days)))
    return pd.DataFrame(
        {"open": close * 0.999, "close": close, "volume": rng.integers(100, 1000, days)},
        index=pd.bdate_range(end=TODAY, periods=days),
    )


class FakeFdr:
    def __init__(self, prices):
        self.prices = prices

    def get_stock_price(self, symbol, start, end=None):
        return self.prices[symbol].loc[str(start):str(end)]


def candidate(rule, name="전략", idea="많이 내린 뒤 오를 때 사요."):
    return {"name": name, "idea": idea, **rule}


class FakeLLM:
    """Gives one prepared answer per call; an exception is raised."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def with_structured_output(self, schema):
        assert schema is Candidates
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Candidates.model_validate({"not_covered": "", **answer})


def maker_with(llm, prices, session_factory=None, push=None, runner=lambda task: task()):
    return StrategyMaker(
        session_factory, TechnicalAnalysisService(FakeFdr(prices)),
        NotificationService(push or RecordingPush()), lambda: llm, runner=runner, clock=lambda: NOW,
    )


# ---- conditions ------------------------------------------------------------

@pytest.mark.parametrize("kind, days, value, closes, expected", [
    ("price_drop", 2, 10, [100, 100, 90, 95], [2]),
    ("price_rise", 1, 5, [100, 104, 110, 110], [2]),
    ("above_average", 3, 0, [10, 10, 10, 13, 9], [3]),
    ("below_average", 3, 0, [10, 10, 10, 13, 9], [4]),
    ("average_cross_up", 1, 3, [10, 10, 10, 13, 14], [3]),
    ("average_cross_down", 1, 3, [10, 10, 10, 7, 6], [3]),
    ("new_high", 3, 0, [10, 11, 12, 12, 13], [4]),
    ("new_low", 3, 0, [10, 9, 8, 8, 7], [4]),
    ("below_band", 5, 1.5, [10, 10, 10, 10, 5, 10], [4]),
    ("above_band", 5, 1.5, [10, 10, 10, 10, 15, 10], [4]),
    ("back_in_band", 5, 1.5, [10, 10, 10, 10, 5, 10], [5]),
    ("rsi_below", 2, 20, [10, 9, 8, 7, 8], [2, 3]),
    ("rsi_above", 2, 90, [10, 11, 12, 13, 5], [2, 3]),
    ("rsi_recovers", 2, 30, [10, 9, 8, 7, 8], [4]),
])
def test_each_condition(kind, days, value, closes, expected):
    holds, known = rules.evaluate({"kind": kind, "days": days, "value": value}, frame(closes))
    assert [i for i, (h, k) in enumerate(zip(holds, known)) if h and k] == expected


def test_volume_surge_compares_with_the_days_before():
    prices = frame([10] * 5, [100, 100, 100, 200, 100])
    holds, _ = rules.evaluate({"kind": "volume_surge", "days": 3, "value": 2}, prices)
    assert holds.tolist() == [False, False, False, True, False]
    with pytest.raises(StrategyParameterError):
        get_strategy("custom_rule").apply(prices.drop(columns="volume"), {
            **NEVER, "buy": [{"kind": "volume_surge", "days": 3, "value": 2}],
        })


@pytest.mark.parametrize("rule", [
    None, {}, {"buy": DIP["buy"]}, {**DIP, "extra": []}, {**DIP, "sell": []},
    {**DIP, "buy": DIP["buy"] * 2},
    {**DIP, "buy": [{"kind": "import os", "days": 5, "value": 1}]},
    {**DIP, "buy": [{"kind": "price_drop", "days": 0, "value": 5}]},
    {**DIP, "buy": [{"kind": "price_drop", "days": 5.5, "value": 5}]},
    {**DIP, "buy": [{"kind": "price_drop", "days": 5, "value": float("nan")}]},
    {**DIP, "buy": [{"kind": "price_drop", "days": "5", "value": 5}]},
    {**DIP, "buy": [{"kind": "average_cross_up", "days": 60, "value": 20}]},
])
def test_rules_outside_the_list_are_refused(rule):
    with pytest.raises(StrategyParameterError):
        get_strategy("custom_rule").resolve_parameters(rule)


def test_signal_only_on_the_first_day_and_selling_wins():
    strategy = get_strategy("custom_rule")
    above = {"buy": [{"kind": "above_average", "days": 3, "value": 0}],
             "sell": [{"kind": "price_drop", "days": 1, "value": 10}]}
    result, _ = strategy.apply(frame([10, 10, 10, 10, 11, 12, 13, 11, 14]), above)
    assert result["signal"].tolist() == ["HOLD"] * 4 + ["BUY", "HOLD", "HOLD", "SELL", "BUY"]
    assert "3일 평균보다 높음" in result["reason"].iloc[4]

    both = {"buy": above["buy"], "sell": above["buy"]}
    assert "BUY" not in set(strategy.apply(frame([10, 10, 10, 10, 11, 12]), both)[0]["signal"])


def test_live_signals_match_the_backtest():
    prices = long_prices(1200)
    service = SignalService(TechnicalAnalysisService(FakeFdr({"005930": prices})), None)
    for rule in (DIP, TREND):
        checked = service.verify_against_backtest(
            "005930", "custom_rule", rule, date(2026, 6, 1), TODAY
        )
        assert checked["passed"], checked["mismatches"]
        assert checked["backtest_signal_count"] > 0


def test_sell_tax_lowers_the_result():
    prices = frame([100, 100, 100])
    prices["signal"] = ["BUY", "SELL", "HOLD"]
    assert run_backtest(prices, 1000, 0, 0, sell_tax_rate=0.002)["final_value"] == 998


# ---- making ----------------------------------------------------------------

def test_the_ai_never_sees_the_last_part():
    changed = {}
    for name, factor in (("a", 1), ("b", 3)):
        prices = long_prices()
        split = TODAY - timedelta(days=365 * 5) + timedelta(days=int(365 * 5 * 0.7))
        prices.loc[prices.index.date >= split, ["open", "close"]] *= factor
        prices.loc[prices.index[-200:], ["open", "close"]] *= factor
        llm = FakeLLM({"candidates": [candidate(DIP), candidate(TREND)]}, {"candidates": []})
        result = maker_with(llm, {"005930": prices}).make("반등", ["005930"])
        changed[name] = (llm.prompts, [c["seen"] for c in result["candidates"]],
                         [c["unseen"] for c in result["candidates"]])
    assert "005930" not in "".join(changed["a"][0])
    assert "return_rate" in changed["a"][0][1]
    assert changed["a"][:1] == changed["b"][:1] and changed["a"][1] == changed["b"][1]
    assert changed["a"][2] != changed["b"][2]


def test_bad_candidates_are_left_out_and_reported_back():
    broken = {**DIP, "buy": [{"kind": "price_drop", "days": 999, "value": 5}]}
    llm = FakeLLM(
        {"candidates": [candidate(broken), candidate(NEVER), candidate(DIP)], "not_covered": "뉴스는 못 봐요."},
        {"candidates": [candidate(DIP), candidate(TREND, idea="지금 사세요")]},
    )
    result = maker_with(llm, {"005930": long_prices()}).make("반등", ["005930"])
    assert sorted(c["rule"]["buy"][0]["kind"] for c in result["candidates"]) == [
        "average_cross_up", "price_drop"]
    assert "problem" in llm.prompts[1]
    trend = next(c for c in result["candidates"] if c["buy"][0].startswith("5일 평균"))
    assert trend["idea"] == "" and trend["sell"] == ["5일 평균이 20일 평균 아래로 내려감"]
    assert result["not_covered"] == "뉴스는 못 봐요."


def test_first_candidates_are_kept_when_the_second_answer_fails():
    llm = FakeLLM({"candidates": [candidate(DIP)]}, RuntimeError("timeout"))
    assert len(maker_with(llm, {"005930": long_prices()}).make("반등", ["005930"])["candidates"]) == 1


def test_young_stocks_are_skipped():
    llm = FakeLLM({"candidates": [candidate(DIP)]}, {"candidates": []})
    prices = {"005930": long_prices(), "111111": long_prices(200)}
    assert maker_with(llm, prices).make("반등", ["005930", "111111"])["skipped"] == ["111111"]


def test_summary_adds_the_accounts_together():
    def result(values, hold):
        return {"equity_curve": [{"date": f"2026-01-0{i}", "value": v * 1e6} for i, v in enumerate(values, 1)],
                "trade_count": 2, "win_rate": 50.0, "buy_and_hold_return_rate": hold, "open_position": False}
    assert _summary([result([100, 120, 90], 10), result([100, 100, 130], 20)]) == {
        "return_rate": 10.0, "buy_and_hold": 15.0, "max_drawdown": 0.0,
        "trades": 4, "wins": 2, "open_positions": 0,
    }


@pytest.mark.parametrize("earned, held, trades, tone", [
    (10, 5, 9, "good"), (10, 5, 2, "neutral"), (3, 5, 9, "neutral"), (-1, -5, 9, "bad"), (0, 5, 0, "neutral"),
])
def test_verdict(earned, held, trades, tone):
    assert verdict({"return_rate": earned, "buy_and_hold": held, "trades": trades, "open_positions": 0})["tone"] == tone


# ---- API -------------------------------------------------------------------

@pytest.fixture
def push():
    return RecordingPush()


@pytest.fixture
def waiting():
    return []


@pytest.fixture
def client(session_factory, push, waiting, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_STATUS_ENABLED", True)
    llm = FakeLLM({"candidates": [candidate(DIP, "반등 노리기")]}, {"candidates": []})
    maker = maker_with(llm, {"005930": long_prices()}, session_factory, push, waiting.append)
    app = FastAPI()
    register_exception_handlers(app)
    for module in (auth, strategy_configs, strategy_ideas, public):
        app.include_router(module.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[strategy_ideas.get_strategy_maker] = lambda: maker
    app.dependency_overrides[strategy_configs.get_stock_query_service] = lambda: StockQueryService(
        None, KnownStocks())
    return TestClient(app)


URL = "/api/v1/strategy-ideas"


def test_make_choose_and_register(client, session_factory, push, waiting):
    assert client.get(f"{URL}/latest").status_code == 401
    headers = login(client)
    with session_factory() as db:
        db.add(Device(user_id=1, expo_push_token=TOKEN))
        db.commit()
    assert client.get(f"{URL}/latest", headers=headers).json() is None

    body = {"wish": " 많이 떨어졌다가 반등할 때 사고 싶어 ", "symbols": ["005930"]}
    started = client.post(URL, json=body, headers=headers).json()
    assert started["status"] == "RUNNING"
    assert client.post(URL, json=body, headers=headers).json()["code"] == "STRATEGY409_1"
    adopt = f"{URL}/{started['id']}/adopt"
    assert client.post(adopt, json={"candidate": 0}, headers=headers).status_code == 404

    waiting.pop()()
    done = client.get(f"{URL}/{started['id']}", headers=headers).json()
    assert done["status"] == "DONE" and done["result"]["candidates"][0]["name"] == "반등 노리기"
    assert push.sent[0][0]["data"] == {"type": "strategy_idea", "idea_id": started["id"]}
    assert client.get("/api/v1/strategy-configs", headers=headers).json() == []

    config = client.post(adopt, json={"candidate": 0}, headers=headers).json()
    assert config["strategy"] == "custom_rule" and config["symbols"] == ["005930"]
    assert config["rule_text"]["buy"] == ["10일 동안 5% 이상 떨어짐", "하루에 1% 이상 오름"]
    assert client.post(adopt, json={"candidate": 0}, headers=headers).json()["id"] == config["id"]
    assert client.post(adopt, json={"candidate": 1}, headers=headers).status_code == 404
    assert client.get(f"{URL}/latest", headers=headers).json()["result"]["candidates"][0]["config_id"] == config["id"]

    # Its rule cannot be replaced with something else through the general API.
    url = f"/api/v1/strategy-configs/{config['id']}"
    assert client.patch(url, json={"parameters": {"days": 1}}, headers=headers).status_code == 400
    assert client.patch(url, json={"enabled": False}, headers=headers).status_code == 200


def test_only_korean_stocks_with_prices(client):
    headers = login(client)
    for symbols in (["AAPL"], ["111111"], [], ["005930"] + [f"00000{i}" for i in range(5)]):
        assert client.post(URL, json={"wish": "반등", "symbols": symbols}, headers=headers).status_code in (400, 422)


def test_failed_and_lost_runs(client, session_factory):
    headers = login(client)
    with session_factory() as db:
        db.add(StrategyIdea(user_id=1, wish="x", symbols=["005930"], status="RUNNING",
                            created_at=NOW - timedelta(hours=1)))
        db.commit()
    assert client.get(f"{URL}/latest", headers=headers).json()["status"] == "FAILED"
    body = {"wish": "반등", "symbols": ["005930"]}
    assert client.post(URL, json=body, headers=headers).json()["status"] == "RUNNING"

    push = RecordingPush()
    maker = maker_with(FakeLLM(RuntimeError("key sk-secret")), {"005930": long_prices()}, session_factory, push)
    with session_factory() as db:
        idea = maker.start(db, 1, "반등", ["005930"])
    with session_factory() as db:
        stored = db.get(StrategyIdea, idea.id)
        assert stored.status == "FAILED" and "sk-secret" not in stored.error


def test_the_public_page_does_not_show_the_rule(client, session_factory):
    with session_factory() as db:
        config = StrategyConfig(user_id=1, name="비밀", strategy="custom_rule", parameters=DIP, symbols=["005930"])
        db.add(config)
        db.flush()
        db.add(Signal(dedup_key="k", strategy_config_id=config.id, symbol="005930", strategy="custom_rule",
                      side="BUY", signal_date=date(2025, 1, 2), close_price=1, reason="10일 동안 5% 이상 떨어짐"))
        db.commit()
    shown = client.get("/api/v1/public/signals").json()[0]
    assert shown["strategy"] == "직접 만든 전략" and "5%" not in shown["reason"]


def test_daily_job_stores_a_signal_of_a_made_strategy(session_factory):
    prices = long_prices(1200)
    analyzed, _ = get_strategy("custom_rule").apply(prices, DIP)
    day = analyzed.index[analyzed["signal"] != "HOLD"][-1].date()
    service = SignalService(TechnicalAnalysisService(FakeFdr({"005930": prices})), NotificationService(RecordingPush()))
    with session_factory() as db:
        db.add(StrategyConfig(user_id=1, name="반등", strategy="custom_rule", parameters=DIP, symbols=["005930"]))
        db.commit()
        assert len(service.run_daily(db, as_of=day)) == 1
        assert db.scalar(select(Signal)).indicators["buy_matched"] >= 0
