"""Technical agent: does the price chart of a stock look good or bad?

Code computes the indicators, the three strategies' signals and how those
strategies did on this stock before; an LLM explains what they mean together.
Order signals are made separately by ``SignalService`` and do not read this.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy.orm import Session

from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.schemas.trading import AgentReport
from app.services import agent_reports
from app.services.agent_interpreter import Fact, interpret
from app.services.agent_reports import MAX_REASONS, Opinion
from app.technical_analysis import StrategyName, get_strategy
from app.technical_analysis.backtester import run_backtest
from app.technical_analysis.indicators import relative_strength_index, simple_moving_average

AGENT = "technical"
KST = ZoneInfo("Asia/Seoul")
BACKTEST_YEARS = 3
MIN_BARS = 80
MAX_BAR_AGE = timedelta(days=10)  # older: halted, or no longer in the data source
BACKTEST_CAPITAL = 100_000_000
# Starting values, not tuned on past returns.
OVERHEATED_RSI = 80
SHARP_RISE = 30
SHARP_DROP = -15

ROLE = """너는 주가 차트만 보는 기술적 분석 전문가다. 재무나 뉴스는 다른 담당이 본다.
아래는 한 종목의 가격 흐름, 지표, 매매 전략의 신호와 과거 성적이다.
- 상승 흐름에서 잠깐 쉬는 것과 하락 흐름에서 잠깐 오르는 것을 구분한다.
- 전략의 과거 성적이 그냥 보유한 것보다 나쁘거나 매매 횟수가 적으면, 그 전략의 신호를 약하게 본다.
- 여러 전략의 신호가 서로 다르면 지금 흐름에 맞는 쪽을 설명한다.
"""


def _change(value: float) -> str:
    return f"{abs(value):.1f}% {'올랐' if value >= 0 else '내렸'}어요"


def _strategy_facts(prices: pd.DataFrame, start: date) -> tuple[list[Fact], list[dict]]:
    facts, results = [], []
    tested_from = max(prices.index[0].date(), start)
    months = round((prices.index[-1].date() - tested_from).days / 30.4)
    # A newer listing has less history than asked for.
    period = f"{BACKTEST_YEARS}년" if months >= BACKTEST_YEARS * 12 - 1 else f"{months}개월"
    for name in StrategyName:
        strategy = get_strategy(name)
        frame, _ = strategy.apply(prices)
        last = frame.iloc[-1]
        signal = str(last["signal"])
        tested = run_backtest(frame.loc[frame.index.date >= start], BACKTEST_CAPITAL)
        if signal != "HOLD":
            side = "매수" if signal == "BUY" else "매도"
            facts.append(Fact(
                f"{strategy.display_name} 전략에서 {side} 신호가 나왔어요",
                points=1 if signal == "BUY" else -1,
            ))
        trades, earned = tested["trade_count"], tested["return_rate"]
        if trades:
            facts.append(Fact(
                f"{strategy.display_name} 전략을 최근 {period} 동안 따랐다면 "
                f"{abs(earned):.1f}% {'벌었' if earned >= 0 else '잃었'}어요 "
                f"(매매 {trades}번, 가장 크게 줄었을 때 {abs(tested['max_drawdown']):.1f}%)"
            ))
        results.append({
            "strategy": name.value, "signal": signal, "return_rate": earned,
            "max_drawdown": tested["max_drawdown"], "trades": trades,
            "buy_and_hold": tested["buy_and_hold_return_rate"],
        })
    held = results[0]["buy_and_hold"]
    facts.append(Fact(
        f"같은 {period} 동안 그냥 가지고 있었다면 "
        f"{abs(held):.1f}% {'벌었' if held >= 0 else '잃었'}어요"
    ))
    return facts, results


def find_facts(prices: pd.DataFrame, start: date) -> tuple[list[Fact], dict]:
    close = prices["close"]
    now = float(close.iloc[-1])
    average = {
        days: float(simple_moving_average(close, days).iloc[-1])
        for days in (20, 60, 200) if len(close) >= days
    }
    change = {
        days: (now / float(close.iloc[-1 - days]) - 1) * 100 for days in (1, 20, 60)
    }
    rsi = float(relative_strength_index(close).iloc[-1])
    facts = []

    if now > average[60] and average[20] > average[60]:
        facts.append(Fact("최근 평균 가격이 석 달 평균보다 높은 상승 흐름이에요", points=1))
    elif now < average[60] and average[20] < average[60]:
        facts.append(Fact("최근 평균 가격이 석 달 평균보다 낮은 하락 흐름이에요", points=-1))
    else:
        facts.append(Fact("오르는 흐름인지 내리는 흐름인지 뚜렷하지 않아요"))
    if 200 in average:
        gap = (now / average[200] - 1) * 100
        facts.append(Fact(
            f"주가가 200일 평균보다 {abs(gap):.1f}% {'높아요' if gap >= 0 else '낮아요'}",
            points=1 if gap >= 0 else -1,
        ))
    facts.append(Fact(f"마지막 거래일에 {_change(change[1])}"))
    facts.append(Fact(
        f"최근 20거래일 동안 {_change(change[20])}",
        points=-1 if change[20] >= SHARP_RISE or change[20] <= SHARP_DROP else 0,
    ))
    facts.append(Fact(f"최근 60거래일 동안 {_change(change[60])}"))
    mood = (
        "너무 빨리 올라 과열된 수준" if rsi >= 70
        else "너무 많이 내려 지친 수준" if rsi <= 30 else "보통 수준"
    )
    facts.append(Fact(
        f"오르내린 힘을 재는 RSI가 {rsi:.0f}로 {mood}이에요",
        points=-1 if rsi >= OVERHEATED_RSI else 0,
    ))
    year = close.iloc[-250:]
    facts.append(Fact(
        f"최근 1년 중 가장 높았던 가격보다 {(1 - now / float(year.max())) * 100:.1f}% 낮고, "
        f"가장 낮았던 가격보다 {(now / float(year.min()) - 1) * 100:.1f}% 높아요"
    ))
    volume_ratio = None
    if "volume" in prices:
        usual = float(prices["volume"].iloc[-21:-1].mean())
        if usual > 0:
            volume_ratio = float(prices["volume"].iloc[-1]) / usual
            facts.append(Fact(f"거래량이 최근 20거래일 평균의 {volume_ratio:.1f}배예요"))
    strategy_facts, strategies = _strategy_facts(prices, start)
    data = {
        "date": close.index[-1].date().isoformat(),
        "close": now,
        "rsi": round(rsi, 1),
        "change": {str(days): round(value, 1) for days, value in change.items()},
        "volume_ratio": None if volume_ratio is None else round(volume_ratio, 1),
        "strategies": strategies,
    }
    return facts + strategy_facts, data


def judge(facts: list[Fact], data: dict) -> Opinion:
    """Opinion from the rules alone."""
    score = sum(fact.points for fact in facts)
    if score >= 2:
        verdict, lead = "POSITIVE", "차트 흐름이 좋은 편이에요."
    elif score <= -2:
        verdict, lead = "NEGATIVE", "차트 흐름에 조심할 점이 있어요."
    else:
        verdict, lead = "NEUTRAL", "차트 흐름은 크게 좋지도 나쁘지도 않아요."
    direction = {"POSITIVE": 1, "NEGATIVE": -1, "NEUTRAL": 0}[verdict]
    # Those that support the verdict first, then the other ones that counted.
    shown = sorted(facts, key=lambda fact: (fact.points * direction <= 0, -abs(fact.points)))
    shown = shown[:MAX_REASONS]
    day = date.fromisoformat(data["date"])
    basis = f"{day.year}년 {day.month}월 {day.day}일 시세"
    return Opinion(
        verdict=verdict,
        # A rough strength of the rule score, not a probability of being right.
        confidence=round(min(0.8, 0.3 + 0.1 * abs(score)), 2),
        explanation=(
            f"{lead} {'. '.join(fact.text for fact in shown)}. {_footer(basis)}"
        ),
        basis=basis,
        reasons=[{"text": fact.text, "url": None} for fact in shown],
        data={**data, "score": score, "facts": [fact.text for fact in facts]},
    )


def _footer(basis: str) -> str:
    return f"{basis}로 본 참고용 의견이고, 과거 흐름이 앞으로도 이어진다는 뜻은 아니에요."


class TechnicalAgent:

    def __init__(
            self, technical_analysis_service, llm_factory: Callable[[], object] | None = None,
            today: Callable[[], date] | None = None,
    ):
        self.technical = technical_analysis_service
        self.llm_factory = llm_factory
        self.today = today or (lambda: datetime.now(KST).date())

    def assess(self, symbol: str, previous: AgentReport | None = None) -> Opinion | None:
        """None without enough recent prices (new listing, long halt, wrong code)."""
        today = self.today()
        start = today - timedelta(days=365 * BACKTEST_YEARS)
        try:
            _, _, prices = self.technical.load_prices(symbol, start, today)
        except ProjectException as exc:
            if exc.code == ErrorCode.STOCK404_1.code:
                return None
            raise
        # Days without trading come with an open price of 0.
        prices = prices[(prices["open"] > 0) & (prices["close"] > 0)]
        if len(prices) < MIN_BARS or today - prices.index[-1].date() > MAX_BAR_AGE:
            return None
        facts, data = find_facts(prices, start)
        opinion = judge(facts, data)
        if self.llm_factory is None:
            return opinion
        return interpret(
            self.llm_factory, ROLE, facts, opinion, _footer(opinion.basis), previous
        )

    def run(self, db: Session) -> str:
        """Check every watched stock and return a short public result."""
        return agent_reports.run_watched(
            db, AGENT, lambda symbol: self.assess(symbol, agent_reports.latest(db, AGENT, symbol))
        )
