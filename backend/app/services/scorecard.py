"""Scorecard: were the hub's decisions and each agent's opinions right?

Everything is computed by code from stored rows and prices, no LLM. The result
is only shown; nothing reads it to change how the hub decides.

An opinion is right when, some trading days later, the stock did better
(긍정, 매수) or worse (주의, 매도) than KOSPI. 중립 names no direction, so it
is not scored. An opinion repeated every day counts once per scoring period.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.schemas.trading import AgentReport, HubDecision, RiskLimit
from app.services import risk_manager
from app.services.agent_activity import AGENTS
from app.services.agent_reports import MAX_AGE, aware
from app.services.hub_agent import SPECIALISTS
from app.technical_analysis import StrategyName, get_strategy

KOSPI = "KS11"
LOOKBACK = timedelta(days=365)
# Trading days after which an opinion is scored. A financial report works slowly.
HORIZONS = {"news": (5,), "financial": (5, 20), "sentiment": (5,), "technical": (5,)}
HUB_HORIZON = 5
BIG_MOVE = 5.0  # %p against KOSPI; staying put through more than this is a miss
ENOUGH = 20  # with fewer scored opinions, luck decides most of the result
DIRECTION = {"POSITIVE": 1, "NEGATIVE": -1, "BUY": 1, "SELL": -1}

# The virtual accounts: the same rules for the hub and for the technical signals.
SLOT = 0.1  # of the starting money, per stock
NEW_BUYS_A_DAY = 2
COMMISSION = 0.00015
SLIPPAGE = 0.0005


@dataclass
class _Tally:
    """Counts one agent's scored opinions, leaving out overlapping repeats."""

    right: int = 0
    total: int = 0
    last: dict[str, tuple[str, int]] = field(default_factory=dict)

    def is_new(self, symbol: str, view: str, day: int, horizon: int) -> bool:
        previous = self.last.get(symbol)
        if previous and previous[0] == view and day < previous[1] + horizon:
            return False
        self.last[symbol] = (view, day)
        return True

    def add(self, right: bool):
        self.total += 1
        self.right += right

    def as_dict(self) -> dict:
        return {"right": self.right, "total": self.total, "enough": self.total >= ENOUGH}


class _Market:
    """Prices of the scored stocks on KOSPI's trading days, up to one day."""

    def __init__(self, kospi: pd.Series, prices: dict[str, pd.DataFrame]):
        self.kospi = kospi
        self.days = [stamp.date() for stamp in kospi.index]
        self.position = {day: i for i, day in enumerate(self.days)}
        self.prices = prices

    def excess(self, symbol: str, day: date, horizon: int) -> float | None:
        """Return against KOSPI in %p, or None while it cannot be known."""
        start = self.position.get(day)
        if start is None or start + horizon >= len(self.days) or symbol not in self.prices:
            return None
        first, last = self.kospi.index[start], self.kospi.index[start + horizon]
        close = self.prices[symbol]["close"]
        if first not in close.index:
            return None
        # A halted stock keeps its last price.
        stock = float(close.asof(last)) / float(close[first])
        return (stock - float(self.kospi[last]) / float(self.kospi[first])) * 100


def opinions_seen(
    reports: dict[tuple[str, str], list[AgentReport]], decision: HubDecision
) -> dict[str, str]:
    """Each agent's verdict on the stock as it stood when the hub decided."""
    when, seen = aware(decision.created_at), {}
    for agent in SPECIALISTS:
        rows = [
            row for row in reports.get((agent, decision.symbol), [])
            if aware(row.created_at) <= when
        ]
        # A row stays valid until checked_at; after that it only ages.
        if rows and when - aware(rows[-1].checked_at) <= MAX_AGE.get(agent, timedelta.max):
            seen[agent] = rows[-1].verdict
    return seen


def technical_sides(prices: pd.DataFrame) -> dict[date, str]:
    """BUY or SELL per day from the basic strategies; opposite signals cancel out."""
    votes: dict[date, int] = defaultdict(int)
    for name in StrategyName:
        frame, _ = get_strategy(name).apply(prices)
        for stamp, signal in frame["signal"].items():
            votes[stamp.date()] += DIRECTION.get(str(signal), 0)
    return {day: "BUY" if vote > 0 else "SELL" for day, vote in votes.items() if vote}


def simulate(
    market: _Market, start: date, orders: dict[date, list[tuple[str, str]]], stop_loss: float = 0.0,
) -> dict:
    """Return of a virtual account that trades each order at the next day's open.

    ``orders`` holds (symbol, side) per day, the preferred buys first. A stock that
    closes ``stop_loss`` below its buy price is sold too, like in the real account.
    """
    cash, held, buys = 1.0, {}, 0
    paid: dict[str, float] = {}
    waiting: list[tuple[str, str]] = []
    for stamp, day in zip(market.kospi.index, market.days):
        if day < start:
            continue
        bought, halted = 0, []
        for symbol, side in sorted(waiting, key=lambda order: order[1] != "SELL"):
            frame = market.prices[symbol]
            is_open = stamp in frame.index and frame.at[stamp, "open"] > 0
            if side == "SELL" and symbol in held:
                if is_open:
                    price = float(frame.at[stamp, "open"]) * (1 - SLIPPAGE)
                    cash += held.pop(symbol) * price * (1 - COMMISSION)
                else:
                    halted.append((symbol, side))  # sold on the first day it trades
            elif (
                side == "BUY" and is_open and symbol not in held
                and bought < NEW_BUYS_A_DAY and cash >= SLOT
            ):
                price = float(frame.at[stamp, "open"]) * (1 + SLIPPAGE)
                held[symbol] = SLOT / (price * (1 + COMMISSION))
                paid[symbol] = price
                cash -= SLOT
                bought += 1
        buys += bought
        fallen = [
            (symbol, "SELL") for symbol in held
            if stop_loss and market.prices[symbol]["close"].asof(stamp) <= paid[symbol] * (1 - stop_loss)
        ]
        waiting = list(dict.fromkeys(halted + fallen + orders.get(day, [])))
    value = cash + sum(
        shares * float(market.prices[symbol]["close"].iloc[-1]) for symbol, shares in held.items()
    )
    return {"return_rate": round((value - 1) * 100, 2), "buys": buys, "holding": len(held)}


class Scorecard:

    def __init__(self, load_prices: Callable, load_index: Callable):
        """``load_prices(symbol, start, end)`` gives (_, _, frame);
        ``load_index(symbol, start, end)`` a frame with a Close column."""
        self.load_prices = load_prices
        self.load_index = load_index

    def build(self, db: Session, user_id: int, end: date) -> dict | None:
        """Scores up to ``end``; None when the hub has decided nothing yet."""
        decisions = db.scalars(
            select(HubDecision)
            .where(
                HubDecision.user_id == user_id,
                HubDecision.decision_date > end - LOOKBACK, HubDecision.decision_date <= end,
            )
            .order_by(HubDecision.decision_date, HubDecision.symbol)
        ).all()
        if not decisions:
            return None
        start = decisions[0].decision_date
        symbols = sorted({row.symbol for row in decisions})
        market = self._market(symbols, start, end)
        risk = db.scalar(select(RiskLimit).where(RiskLimit.user_id == user_id))
        stop_loss = risk_manager.Limits.from_risk(risk).stop_loss_rate
        reports: dict[tuple[str, str], list[AgentReport]] = {}
        for row in db.scalars(
            select(AgentReport).where(AgentReport.symbol.in_(symbols)).order_by(AgentReport.id)
        ):
            reports.setdefault((row.agent, row.symbol), []).append(row)
        return {
            "since": start.isoformat(),
            "as_of": market.days[-1].isoformat(),
            "agents": self._agents(market, decisions, reports),
            "hub": self._hub(market, decisions),
            "virtual": self._virtual(market, decisions, start, stop_loss),
            "without_price": len(symbols) - len(market.prices),
        }

    def _market(self, symbols: list[str], start: date, end: date) -> _Market:
        index = self.load_index(KOSPI, start.isoformat(), end.isoformat())
        if index is None or index.empty:
            raise RuntimeError("코스피 지수를 가져오지 못했습니다.")
        kospi = index["Close"].dropna().sort_index()
        kospi.index = pd.to_datetime(kospi.index)
        if kospi.empty or kospi.index[0].date() > start:
            raise RuntimeError("코스피 지수에 채점 시작일이 없습니다.")
        prices = {}
        for symbol in symbols:
            try:
                _, _, frame = self.load_prices(symbol, start, end)
            except Exception:
                logger.exception("성적표 시세 조회 실패: %s", symbol)
                continue
            frame = frame[frame.index <= kospi.index[-1]]
            if not frame.empty:
                prices[symbol] = frame
        if not prices:
            raise RuntimeError("채점할 종목의 시세를 하나도 가져오지 못했습니다.")
        return _Market(kospi, prices)

    @staticmethod
    def _agents(market: _Market, decisions: list[HubDecision], reports: dict) -> list[dict]:
        tallies = {(a, days): _Tally() for a in SPECIALISTS for days in HORIZONS[a]}
        for decision in decisions:
            for agent, verdict in opinions_seen(reports, decision).items():
                for days in HORIZONS[agent]:
                    excess = market.excess(decision.symbol, decision.decision_date, days)
                    if excess is None:
                        continue
                    tally = tallies[agent, days]
                    position = market.position[decision.decision_date]
                    if tally.is_new(decision.symbol, verdict, position, days) and verdict in DIRECTION:
                        tally.add(excess * DIRECTION[verdict] > 0)
        return [
            {"agent": agent, "label": AGENTS[agent][0], "days": days, **tally.as_dict()}
            for (agent, days), tally in tallies.items()
        ]

    @staticmethod
    def _hub(market: _Market, decisions: list[HubDecision]) -> dict:
        trades, holds, seen = _Tally(), _Tally(), _Tally()
        for decision in decisions:
            if decision.source == "ERROR":
                continue  # nothing was decided
            excess = market.excess(decision.symbol, decision.decision_date, HUB_HORIZON)
            if excess is None:
                continue
            position = market.position[decision.decision_date]
            if not seen.is_new(decision.symbol, decision.action, position, HUB_HORIZON):
                continue
            if decision.action in DIRECTION:
                trades.add(excess * DIRECTION[decision.action] > 0)
            else:
                # Not bought before a big rise, or kept through a big fall.
                missed = -excess if decision.data.get("held") else excess
                holds.add(missed < BIG_MOVE)
        return {
            "days": HUB_HORIZON,
            "trades": trades.as_dict(),
            "holds": {"missed": holds.total - holds.right, "total": holds.total},
        }

    @staticmethod
    def _virtual(market: _Market, decisions: list[HubDecision], start: date, stop_loss: float) -> dict:
        hub, technical = defaultdict(list), defaultdict(list)
        sides = {symbol: technical_sides(frame) for symbol, frame in market.prices.items()}
        # Both only trade stocks the hub looked at that day.
        for row in sorted(decisions, key=lambda row: (-row.confidence, row.symbol)):
            if row.symbol in market.prices and row.action in DIRECTION:
                hub[row.decision_date].append((row.symbol, row.action))
        for row in decisions:
            side = sides.get(row.symbol, {}).get(row.decision_date)
            if side:
                technical[row.decision_date].append((row.symbol, side))
        return {
            "hub": simulate(market, start, hub, stop_loss),
            "technical": simulate(market, start, technical, stop_loss),
            "kospi": round((float(market.kospi.iloc[-1] / market.kospi.iloc[0]) - 1) * 100, 2),
        }
