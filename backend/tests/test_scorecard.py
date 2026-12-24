"""Scorecard: opinions against KOSPI, and the virtual accounts."""
from datetime import date, datetime, time, timedelta, timezone

import pandas as pd
import pytest
from sqlalchemy import select

from app.schemas.trading import AgentReport, HubDecision, RiskLimit, WeeklyReport
from app.services import scorecard as module
from app.services.notification_service import NotificationService
from app.services.scorecard import Scorecard
from app.services.weekly_report_service import WeeklyReportService
from tests.test_orders import clock, push, session_factory  # noqa: F401 (fixtures)

DAYS = [stamp.date() for stamp in pd.bdate_range("2026-11-02", periods=40)]
UP, DOWN = "000001", "000002"


def frame(daily: float, days=DAYS) -> pd.DataFrame:
    close = [100 * (1 + daily) ** i for i in range(len(days))]
    return pd.DataFrame({"open": close, "close": close}, index=pd.to_datetime(days))


class Prices:
    """UP gains 2% a day, DOWN loses 2%, KOSPI gains 0.5%."""

    def __init__(self):
        self.frames = {UP: frame(0.02), DOWN: frame(-0.02)}
        self.index_works = True

    def load(self, symbol, start, end):
        prices = self.frames[symbol]
        return start, end, prices[prices.index <= pd.Timestamp(end)]

    def index(self, symbol, start, end):
        assert symbol == "KS11"
        if not self.index_works:
            raise OSError("blocked")
        prices = frame(0.005)
        return prices[start:end].rename(columns={"close": "Close"})


def at(day: date) -> datetime:
    return datetime.combine(day, time(7, 10), tzinfo=timezone.utc)


def decide(db, day, symbol=UP, action="HOLD", source="AI", held=False, confidence=0.5):
    user_id = db.scalar(select(RiskLimit.user_id))
    db.add(HubDecision(
        user_id=user_id, symbol=symbol, decision_date=day, action=action, source=source,
        confidence=confidence, summary="", evidence=[], data={"held": held}, model="m",
        prompt_version="1", created_at=at(day),
    ))
    db.commit()


def opine(db, agent, verdict, first, last=None, symbol=UP):
    db.add(AgentReport(
        agent=agent, symbol=symbol, verdict=verdict, confidence=0.5, reasons=[], explanation="",
        basis="", data={}, created_at=at(first) - timedelta(minutes=5),
        checked_at=at(last or first) - timedelta(minutes=5),
    ))
    db.commit()


def build(db, end, prices=None):
    prices = prices or Prices()
    user_id = db.scalar(select(RiskLimit.user_id))
    return Scorecard(prices.load, prices.index).build(db, user_id, end)


def score(result, agent, days=5):
    [found] = [a for a in result["agents"] if (a["agent"], a["days"]) == (agent, days)]
    return found["right"], found["total"]


@pytest.fixture
def db(session_factory):
    with session_factory() as session:
        yield session


def test_nothing_decided_yet(db):
    assert build(db, DAYS[10]) is None


def test_opinions_are_scored_after_their_horizon(db):
    decide(db, DAYS[0])
    opine(db, "technical", "POSITIVE", DAYS[0])
    opine(db, "news", "NEGATIVE", DAYS[0])
    opine(db, "sentiment", "NEUTRAL", DAYS[0])
    opine(db, "financial", "POSITIVE", DAYS[0])
    assert score(build(db, DAYS[4]), "technical") == (0, 0)  # only 4 trading days later
    result = build(db, DAYS[5])
    assert score(result, "technical") == (1, 1)
    assert score(result, "news") == (0, 1)
    assert score(result, "sentiment") == (0, 0)
    assert score(result, "financial") == (1, 1) and score(result, "financial", 20) == (0, 0)
    assert score(build(db, DAYS[20]), "financial", 20) == (1, 1)


def test_a_rise_smaller_than_kospi_is_wrong_for_positive(db):
    decide(db, DAYS[0])
    opine(db, "news", "POSITIVE", DAYS[0])
    prices = Prices()
    prices.frames[UP] = frame(0.001)
    assert score(build(db, DAYS[5], prices), "news") == (0, 1)


def test_a_repeated_opinion_counts_once_per_period(db):
    for day in DAYS[:7]:
        decide(db, day)
    opine(db, "technical", "POSITIVE", DAYS[0], DAYS[6])  # unchanged, checked every day
    result = build(db, DAYS[30])
    assert score(result, "technical") == (2, 2)  # days 0 and 5
    assert result["hub"]["holds"]["total"] == 2


def test_only_the_opinion_the_hub_could_see_counts(db):
    decide(db, DAYS[5])
    opine(db, "news", "POSITIVE", DAYS[2])  # not checked again: too old
    opine(db, "technical", "POSITIVE", DAYS[6])  # came later
    result = build(db, DAYS[30])
    assert score(result, "news") == score(result, "technical") == (0, 0)


def test_hub_decisions(db):
    decide(db, DAYS[0], UP, "BUY")
    decide(db, DAYS[0], DOWN, "BUY")
    decide(db, DAYS[1], UP, "HOLD")  # not bought, rose a lot
    decide(db, DAYS[1], DOWN, "HOLD", held=True)  # kept, fell a lot
    decide(db, DAYS[7], UP, "HOLD", held=True)
    decide(db, DAYS[7], DOWN, "HOLD", source="ERROR")
    hub = build(db, DAYS[20])["hub"]
    assert (hub["trades"]["right"], hub["trades"]["total"]) == (1, 2)
    assert hub["holds"] == {"missed": 2, "total": 3}


def test_virtual_accounts(db, monkeypatch):
    signals = {DAYS[0]: "BUY"}
    monkeypatch.setattr(
        module, "technical_sides",
        lambda prices: signals if prices["close"].iloc[-1] < prices["close"].iloc[0] else {},
    )
    decide(db, DAYS[0], UP, "BUY")
    decide(db, DAYS[0], DOWN, "HOLD")
    decide(db, DAYS[10], UP, "SELL")
    virtual = build(db, DAYS[20])["virtual"]
    # A tenth of the money, bought at the open of day 1 and sold at that of day 11.
    assert virtual["hub"]["return_rate"] == pytest.approx((1.02 ** 10 - 1) * 10, abs=0.05)
    assert virtual["hub"]["buys"] == 1 and virtual["hub"]["holding"] == 0
    assert -2 < virtual["technical"]["return_rate"] < -1  # sold by the stop-loss
    assert virtual["technical"]["holding"] == 0
    assert virtual["kospi"] == pytest.approx((1.005 ** 20 - 1) * 100, abs=0.01)


def test_virtual_account_buys_two_a_day_and_waits_for_a_halted_stock_to_sell(db):
    prices = Prices()
    halted = frame(0.02).drop(pd.Timestamp(DAYS[3]))
    prices.frames = {UP: halted, DOWN: frame(0.0), "000003": frame(0.0)}
    for symbol, confidence in ((UP, 0.9), (DOWN, 0.8), ("000003", 0.7)):
        decide(db, DAYS[0], symbol, "BUY", confidence=confidence)
    decide(db, DAYS[2], UP, "SELL")
    hub = build(db, DAYS[10], prices)["virtual"]["hub"]
    assert hub["buys"] == 2 and hub["holding"] == 1
    assert hub["return_rate"] == pytest.approx((1.02 ** 3 - 1) * 10, abs=0.05)


def test_technical_sides_follow_the_strategies():
    closes = [100 - i for i in range(40)] + [60 + 3 * i for i in range(30)]
    index = pd.bdate_range("2026-01-01", periods=len(closes))
    prices = pd.DataFrame({"open": closes, "close": closes}, index=index).astype(float)
    assert "BUY" in module.technical_sides(prices).values()


def test_stock_without_prices_is_left_out(db):
    decide(db, DAYS[0], UP, "BUY")
    decide(db, DAYS[0], "000009", "BUY")
    result = build(db, DAYS[10])
    assert result["without_price"] == 1 and result["hub"]["trades"]["total"] == 1


def test_report_goes_out_without_prices_and_is_filled_in_later(db, push):
    db.scalar(select(RiskLimit)).automation_mode = "PAPER_AUTO"
    decide(db, DAYS[0], UP, "BUY")
    prices = Prices()
    prices.index_works = False
    service = WeeklyReportService(NotificationService(push), Scorecard(prices.load, prices.index))
    saturday = DAYS[9] + timedelta(days=1)
    [report] = service.run(db, saturday)
    assert "scorecard" not in report.data
    pushes = len(push.sent)
    prices.index_works = True
    assert service.run(db, saturday + timedelta(days=1)) == []
    db.expire_all()
    assert db.scalar(select(WeeklyReport)).data["scorecard"]["hub"]["trades"]["total"] == 1
    assert len(push.sent) == pushes
