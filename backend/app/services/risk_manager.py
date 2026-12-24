"""Rule-based risk manager (no LLM). It sizes orders and can veto them.

The same checks run twice: when the worker proposes an order after the
close, and again right before the worker sends it to the broker.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from app.core.config import settings
from app.schemas.trading import RiskLimit

# Market buy orders reserve a little more than the last price; keep a margin.
CASH_BUFFER = 1.03
# Modes in which signals become orders (on the paper account only).
ORDER_MODES = ("APPROVAL", "PAPER_AUTO")
_SYMBOL = re.compile(r"^[0-9A-Z]{6}$")


@dataclass
class Limits:
    max_order_amount: float
    max_positions: int
    max_weight_per_symbol: float
    max_daily_loss: float | None
    whitelist: list[str]
    stop_loss_rate: float = 0.0  # 0: off

    @classmethod
    def from_risk(cls, risk: RiskLimit | None) -> "Limits":
        def pick(value, default):
            return default if value is None else value

        return cls(
            max_order_amount=float(pick(risk and risk.max_order_amount, settings.DEFAULT_MAX_ORDER_AMOUNT)),
            max_positions=int(pick(risk and risk.max_positions, settings.DEFAULT_MAX_POSITIONS)),
            max_weight_per_symbol=float(
                pick(risk and risk.max_weight_per_symbol, settings.DEFAULT_MAX_WEIGHT_PER_SYMBOL)
            ),
            max_daily_loss=risk.max_daily_loss if risk else None,
            whitelist=list(risk.whitelist or []) if risk else [],
            stop_loss_rate=float(pick(risk and risk.stop_loss_rate, settings.DEFAULT_STOP_LOSS_RATE)),
        )


@dataclass
class Account:
    """What the risk manager needs to know about the account right now."""

    cash: float
    total_value: float
    asset_change: float
    holdings: dict[str, tuple[int, float]] = field(default_factory=dict)  # symbol -> (qty, value)


@dataclass
class Check:
    name: str
    passed: bool
    detail: str

    def as_dict(self) -> dict:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclass
class Decision:
    checks: list[Check]

    @property
    def approved(self) -> bool:
        return all(check.passed for check in self.checks)

    @property
    def veto_reason(self) -> str | None:
        failed = [check.detail for check in self.checks if not check.passed]
        return " / ".join(failed) if failed else None

    def as_list(self) -> list[dict]:
        return [check.as_dict() for check in self.checks]


def _won(value: float) -> str:
    return f"{value:,.0f}원"


def size_order(side: str, symbol: str, price: float, limits: Limits, account: Account) -> int:
    """How many shares to propose. 0 means no sensible order."""
    held_qty, held_value = account.holdings.get(symbol, (0, 0.0))
    if side == "SELL":
        return held_qty  # daily-bar exits sell the whole position
    if price <= 0:
        return 0
    budget = min(
        limits.max_order_amount,
        limits.max_weight_per_symbol * account.total_value - held_value,
        account.cash / CASH_BUFFER,
    )
    return max(0, math.floor(budget / price))


def auto_allowed(risk: RiskLimit, is_stop_loss: bool) -> bool:
    """May an order go out that the user did not approve?"""
    return risk.automation_mode == "PAPER_AUTO" or (
        is_stop_loss and risk.stop_loss_auto and risk.automation_mode in ORDER_MODES
    )


def _mode_check(automation_mode: str, is_auto: bool, stop_loss_auto: bool) -> Check:
    if is_auto and stop_loss_auto:
        ok = automation_mode in ORDER_MODES
        return Check("mode", ok, "손절 자동 매도" if ok else "주문이 꺼져 있습니다")
    if is_auto:
        # Nobody approved this order, so it dies when automatic mode is off.
        ok = automation_mode == "PAPER_AUTO"
        return Check("mode", ok, "모의투자 자동 매매 모드" if ok else "자동 매매가 꺼져 있습니다")
    ok = automation_mode in ORDER_MODES
    return Check("mode", ok, "승인 매매 모드" if ok else "승인 매매 모드가 아닙니다")


def evaluate(
    side: str,
    symbol: str,
    quantity: int,
    price: float,
    limits: Limits,
    account: Account,
    kill_switch: bool,
    automation_mode: str,
    is_auto: bool = False,
    auto_halted: bool = False,
    is_stop_loss: bool = False,
    stop_loss_auto: bool = False,
) -> Decision:
    amount = quantity * price
    held_qty, held_value = account.holdings.get(symbol, (0, 0.0))
    checks = [
        Check("kill_switch", not kill_switch, "긴급 정지 꺼짐" if not kill_switch else "긴급 정지가 켜져 있습니다"),
        _mode_check(automation_mode, is_auto, is_stop_loss and stop_loss_auto),
        Check(
            "symbol",
            bool(_SYMBOL.match(symbol)),
            "국내 종목 코드" if _SYMBOL.match(symbol) else "국내 6자리 종목 코드만 주문할 수 있습니다",
        ),
        Check("quantity", quantity >= 1, f"{quantity}주" if quantity >= 1 else "주문할 수량이 없습니다"),
    ]
    if is_auto:
        checks.append(Check(
            "auto_halt", not auto_halted,
            "잔고 비교 정상" if not auto_halted
            else "잔고가 앱 기록과 달라 자동 매매가 멈춰 있습니다",
        ))
    # The list limits what to trade; it must not trap a losing stock.
    if limits.whitelist and not is_stop_loss:
        allowed = symbol in limits.whitelist
        checks.append(Check(
            "whitelist", allowed, "허용 종목" if allowed else "허용 종목 목록에 없습니다"
        ))

    if side == "SELL":
        enough = held_qty >= quantity
        checks.append(Check(
            "holding", enough,
            f"보유 {held_qty}주" if enough else f"보유 수량({held_qty}주)보다 많이 팔 수 없습니다",
        ))
        return Decision(checks)

    # BUY only: selling always reduces risk, so these limits do not block it.
    checks.append(Check(
        "max_order_amount",
        amount <= limits.max_order_amount,
        f"주문 금액 {_won(amount)} ≤ 한도 {_won(limits.max_order_amount)}"
        if amount <= limits.max_order_amount
        else f"주문 금액 {_won(amount)}이 1회 한도 {_won(limits.max_order_amount)}를 넘습니다",
    ))
    need = amount * CASH_BUFFER
    checks.append(Check(
        "cash",
        need <= account.cash,
        f"주문 가능 현금 {_won(account.cash)}"
        if need <= account.cash
        else f"현금이 부족합니다 (필요 {_won(need)}, 보유 {_won(account.cash)})",
    ))
    if held_qty == 0:
        count = len([s for s, (q, _) in account.holdings.items() if q > 0])
        checks.append(Check(
            "max_positions",
            count < limits.max_positions,
            f"보유 종목 {count}/{limits.max_positions}개"
            if count < limits.max_positions
            else f"보유 종목이 이미 {count}개라 새 종목을 살 수 없습니다 (한도 {limits.max_positions}개)",
        ))
    if account.total_value > 0:
        weight = (held_value + amount) / account.total_value
        checks.append(Check(
            "max_weight",
            weight <= limits.max_weight_per_symbol + 1e-9,
            f"매수 후 비중 {weight:.0%} ≤ {limits.max_weight_per_symbol:.0%}"
            if weight <= limits.max_weight_per_symbol + 1e-9
            else f"매수 후 한 종목 비중이 {weight:.0%}로 한도 {limits.max_weight_per_symbol:.0%}를 넘습니다",
        ))
    if limits.max_daily_loss:
        ok = account.asset_change > -limits.max_daily_loss
        checks.append(Check(
            "max_daily_loss", ok,
            f"오늘 손익 {_won(account.asset_change)}"
            if ok
            else f"오늘 손실({_won(account.asset_change)})이 하루 한도 {_won(limits.max_daily_loss)}에 닿았습니다",
        ))
    return Decision(checks)
