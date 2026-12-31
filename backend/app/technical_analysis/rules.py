"""Conditions that a strategy made in the app is put together from.

The AI only picks conditions and numbers from this list; it never writes code.
A rule looks like {"buy": [condition, ...], "sell": [condition, ...]} with
conditions like {"kind": "price_drop", "days": 20, "value": 15}. Every condition
reads daily bars only, so the live job and the backtest see the same thing.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from numbers import Real

import pandas as pd

from app.technical_analysis.indicators import (
    bollinger_bands,
    relative_strength_index,
    simple_moving_average,
)

MAX_CONDITIONS = 3


@dataclass(frozen=True)
class ConditionKind:
    guide: str  # tells the AI what days and value mean
    days: tuple[int, int]
    value: tuple[float, float] | None  # None: value is not used
    label: Callable[[int, str], str]  # plain words for the app
    compute: Callable[[pd.DataFrame, int, float], tuple[pd.Series, pd.Series]]
    bars_before: Callable[[int, float], int] = lambda days, value: days + 1


def _change(prices, days):
    # Rounded, so that 100 -> 90 counts as a drop of 10%.
    return ((prices["close"] / prices["close"].shift(days) - 1) * 100).round(6)


def _known(*series: pd.Series) -> pd.Series:
    return pd.concat(series, axis=1).notna().all(axis=1)


def _drop(prices, days, value):
    change = _change(prices, days)
    return change <= -value, _known(change)


def _rise(prices, days, value):
    change = _change(prices, days)
    return change >= value, _known(change)


def _rsi_below(prices, days, value):
    rsi = relative_strength_index(prices["close"], days)
    return rsi <= value, _known(rsi)


def _rsi_above(prices, days, value):
    rsi = relative_strength_index(prices["close"], days)
    return rsi >= value, _known(rsi)


def _rsi_recovers(prices, days, value):
    rsi = relative_strength_index(prices["close"], days)
    return (rsi >= value) & (rsi.shift(1) < value), _known(rsi, rsi.shift(1))


def _above_average(prices, days, value):
    average = simple_moving_average(prices["close"], days)
    return prices["close"] > average, _known(average)


def _below_average(prices, days, value):
    average = simple_moving_average(prices["close"], days)
    return prices["close"] < average, _known(average)


def _average_gap(prices, days, value):
    close = prices["close"]
    return simple_moving_average(close, days) - simple_moving_average(close, int(value))


def _cross_up(prices, days, value):
    gap = _average_gap(prices, days, value)
    return (gap > 0) & (gap.shift(1) <= 0), _known(gap, gap.shift(1))


def _cross_down(prices, days, value):
    gap = _average_gap(prices, days, value)
    return (gap < 0) & (gap.shift(1) >= 0), _known(gap, gap.shift(1))


def _below_band(prices, days, value):
    _, _, lower = bollinger_bands(prices["close"], days, value)
    return prices["close"] < lower, _known(lower)


def _above_band(prices, days, value):
    _, upper, _ = bollinger_bands(prices["close"], days, value)
    return prices["close"] > upper, _known(upper)


def _back_in_band(prices, days, value):
    _, _, lower = bollinger_bands(prices["close"], days, value)
    outside = prices["close"] < lower
    return ~outside & outside.shift(1, fill_value=False), _known(lower, lower.shift(1))


def _volume_surge(prices, days, value):
    if "volume" not in prices:
        raise ValueError("거래량 자료가 없습니다.")
    usual = prices["volume"].shift(1).rolling(days, min_periods=days).mean()
    return (usual > 0) & (prices["volume"] >= usual * value), _known(usual)


def _new_high(prices, days, value):
    highest = prices["close"].shift(1).rolling(days, min_periods=days).max()
    return prices["close"] > highest, _known(highest)


def _new_low(prices, days, value):
    lowest = prices["close"].shift(1).rolling(days, min_periods=days).min()
    return prices["close"] < lowest, _known(lowest)


def _during(days: int) -> str:
    return "하루에" if days == 1 else f"{days}일 동안"


def _average_name(days: int) -> str:
    return "주가" if days == 1 else f"{days}일 평균"


CONDITIONS: dict[str, ConditionKind] = {
    "price_drop": ConditionKind(
        "days거래일 전보다 value% 이상 떨어짐", (1, 120), (0.5, 60),
        lambda d, v: f"{_during(d)} {v}% 이상 떨어짐", _drop),
    "price_rise": ConditionKind(
        "days거래일 전보다 value% 이상 오름", (1, 120), (0.5, 100),
        lambda d, v: f"{_during(d)} {v}% 이상 오름", _rise),
    "rsi_below": ConditionKind(
        "RSI(days)가 value 이하", (2, 50), (5, 60),
        lambda d, v: f"RSI({d}일)가 {v} 이하", _rsi_below),
    "rsi_above": ConditionKind(
        "RSI(days)가 value 이상", (2, 50), (40, 95),
        lambda d, v: f"RSI({d}일)가 {v} 이상", _rsi_above),
    "rsi_recovers": ConditionKind(
        "RSI(days)가 value 아래에 있다가 value 이상으로 올라온 날", (2, 50), (5, 60),
        lambda d, v: f"RSI({d}일)가 {v} 아래에서 다시 올라옴", _rsi_recovers,
        lambda d, v: d + 2),
    "above_average": ConditionKind(
        "주가가 days일 평균보다 높음", (3, 250), None,
        lambda d, v: f"주가가 {d}일 평균보다 높음", _above_average),
    "below_average": ConditionKind(
        "주가가 days일 평균보다 낮음", (3, 250), None,
        lambda d, v: f"주가가 {d}일 평균보다 낮음", _below_average),
    "average_cross_up": ConditionKind(
        "days일 평균이 value일 평균을 위로 넘은 날 (days < value, days가 1이면 주가 자체)",
        (1, 120), (3, 250),
        lambda d, v: f"{_average_name(d)}{'가' if d == 1 else '이'} {v}일 평균을 위로 넘음", _cross_up,
        lambda d, v: int(v) + 1),
    "average_cross_down": ConditionKind(
        "days일 평균이 value일 평균 아래로 내려간 날 (days < value, days가 1이면 주가 자체)",
        (1, 120), (3, 250),
        lambda d, v: f"{_average_name(d)}{'가' if d == 1 else '이'} {v}일 평균 아래로 내려감", _cross_down,
        lambda d, v: int(v) + 1),
    "below_band": ConditionKind(
        "주가가 볼린저 밴드(days일, 표준편차 value배) 아래로 벗어남", (5, 120), (0.5, 4),
        lambda d, v: f"주가가 볼린저 밴드({d}일, {v}배) 아래로 벗어남", _below_band),
    "above_band": ConditionKind(
        "주가가 볼린저 밴드(days일, 표준편차 value배) 위로 벗어남", (5, 120), (0.5, 4),
        lambda d, v: f"주가가 볼린저 밴드({d}일, {v}배) 위로 벗어남", _above_band),
    "back_in_band": ConditionKind(
        "주가가 볼린저 밴드(days일, 표준편차 value배) 아래에 있다가 안으로 돌아온 날",
        (5, 120), (0.5, 4),
        lambda d, v: f"주가가 볼린저 밴드({d}일, {v}배) 아래에서 안으로 돌아옴", _back_in_band),
    "volume_surge": ConditionKind(
        "거래량이 앞선 days거래일 평균의 value배 이상", (3, 120), (1.1, 10),
        lambda d, v: f"거래량이 {d}일 평균의 {v}배 이상", _volume_surge),
    "new_high": ConditionKind(
        "주가가 앞선 days거래일의 가장 높은 종가를 넘음", (3, 250), None,
        lambda d, v: f"주가가 {d}일 최고가를 넘음", _new_high),
    "new_low": ConditionKind(
        "주가가 앞선 days거래일의 가장 낮은 종가보다 낮음", (3, 250), None,
        lambda d, v: f"주가가 {d}일 최저가보다 낮음", _new_low),
}


def conditions_guide() -> str:
    """The list as the AI reads it."""
    lines = []
    for name, kind in CONDITIONS.items():
        limits = f"days {kind.days[0]}~{kind.days[1]}"
        limits += f", value {kind.value[0]}~{kind.value[1]}" if kind.value else ", value는 0"
        lines.append(f"- {name}: {kind.guide} ({limits})")
    return "\n".join(lines)


def _is_number(value) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)


def _clean_condition(condition) -> dict:
    kind = CONDITIONS.get(condition.get("kind")) if isinstance(condition, dict) else None
    if kind is None:
        raise ValueError("지원하지 않는 조건입니다.")
    days, value = condition.get("days"), condition.get("value", 0)
    if not _is_number(days) or not _is_number(value) or int(days) != days:
        raise ValueError("조건의 days는 정수, value는 숫자여야 합니다.")
    if not kind.days[0] <= days <= kind.days[1]:
        raise ValueError(f"{condition['kind']}의 days는 {kind.days[0]}~{kind.days[1]}이어야 합니다.")
    if kind.value is None:
        value = 0
    elif not kind.value[0] <= value <= kind.value[1]:
        raise ValueError(f"{condition['kind']}의 value는 {kind.value[0]}~{kind.value[1]}이어야 합니다.")
    if condition["kind"].startswith("average_cross") and (int(value) != value or days >= value):
        raise ValueError("이동평균 교차는 days보다 큰 정수 value가 필요합니다.")
    return {
        "kind": condition["kind"], "days": int(days),
        "value": int(value) if int(value) == value else round(float(value), 2),
    }


def clean_rule(rule: dict | None) -> dict:
    """The rule in its one stored form, or ValueError when it is not allowed."""
    if not isinstance(rule, dict) or set(rule) != {"buy", "sell"}:
        raise ValueError("전략에는 사는 조건과 파는 조건이 모두 있어야 합니다.")
    cleaned = {}
    for side in ("buy", "sell"):
        conditions = rule[side]
        if not isinstance(conditions, list) or not 1 <= len(conditions) <= MAX_CONDITIONS:
            raise ValueError(f"조건은 사는 쪽과 파는 쪽에 1~{MAX_CONDITIONS}개씩 있어야 합니다.")
        cleaned[side] = []
        for condition in map(_clean_condition, conditions):
            if condition not in cleaned[side]:
                cleaned[side].append(condition)
    return cleaned


def describe(condition: dict) -> str:
    return CONDITIONS[condition["kind"]].label(condition["days"], f"{condition['value']:g}")


def describe_rule(rule: dict) -> dict[str, list[str]]:
    return {side: [describe(condition) for condition in rule[side]] for side in ("buy", "sell")}


def bars_needed(rule: dict) -> int:
    """Daily bars before the first day on which the whole rule can be judged."""
    return max(
        CONDITIONS[c["kind"]].bars_before(c["days"], c["value"])
        for side in ("buy", "sell") for c in rule[side]
    )


def evaluate(condition: dict, prices: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """(does the condition hold, is there enough history to tell) for each day."""
    return CONDITIONS[condition["kind"]].compute(prices, condition["days"], condition["value"])
