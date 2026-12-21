"""Daily-bar signal generation (roadmap stage 1).

The worker calls ``run_daily`` after the KRX close. For every enabled
strategy config and symbol it looks only at the latest daily bar: if that bar
is today's and the strategy says BUY or SELL, a ``Signal`` row is stored once
(deduplicated) and pushed to the user's devices. Nothing is ordered here.

``verify_against_backtest`` is the stage-1 gate: it replays the same
day-by-day evaluation over a past period and compares it with the signals the
backtester sees, so we know live alerts match what was backtested.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import logger
from app.schemas.trading import RiskLimit, Signal, StrategyConfig
from app.services import audit
from app.services.notification_service import NotificationService
from app.services.technical_analysis_service import TechnicalAnalysisService
from app.technical_analysis import get_strategy
from app.technical_analysis.strategies import TechnicalStrategy

ACTIONABLE = ("BUY", "SELL")


@dataclass
class Evaluation:
    signal_date: date
    signal: str
    reason: str
    close: float
    indicators: dict


def market_today() -> date:
    return datetime.now(ZoneInfo(settings.MARKET_TIMEZONE)).date()


def window_days(strategy: TechnicalStrategy, parameters: dict) -> int:
    """Calendar days of history the live job fetches before the signal date."""
    return max(365, strategy.required_history(parameters) * 3)


def evaluate_frame(
    strategy: TechnicalStrategy,
    parameters: dict,
    prices: pd.DataFrame,
) -> Evaluation | None:
    """Apply a strategy and return the decision on the frame's last bar."""
    if prices.empty:
        return None
    analyzed, _ = strategy.apply(prices, parameters)
    last = analyzed.iloc[-1]
    if any(pd.isna(last[column]) for column in strategy.indicator_columns):
        return None
    return Evaluation(
        signal_date=analyzed.index[-1].date(),
        signal=str(last["signal"]),
        reason=str(last["reason"]),
        close=float(last["close"]),
        indicators={
            column: round(float(last[column]), 4)
            for column in strategy.indicator_columns
        },
    )


class SignalService:

    def __init__(
        self,
        technical_analysis_service: TechnicalAnalysisService,
        notification_service: NotificationService,
    ):
        self.technical = technical_analysis_service
        self.notifications = notification_service

    # ---- live -------------------------------------------------------------

    def evaluate(
        self,
        symbol: str,
        strategy_name: str,
        parameters: dict,
        as_of: date,
    ) -> Evaluation | None:
        strategy = get_strategy(strategy_name)
        start = as_of - timedelta(days=window_days(strategy, parameters))
        _, _, prices = self.technical.load_prices(symbol, start, as_of)
        prices = prices.loc[prices.index.date <= as_of]
        return evaluate_frame(strategy, parameters, prices)

    def run_daily(
        self, db: Session, as_of: date | None = None, notify: bool = True
    ) -> list[Signal]:
        """Store today's signals. With notify=False the caller sends the pushes
        (stage 2 turns signals into order proposals first)."""
        as_of = as_of or market_today()
        created: list[Signal] = []
        configs = db.scalars(
            select(StrategyConfig).where(
                StrategyConfig.enabled.is_(True),
                StrategyConfig.deleted_at.is_(None),
            )
        ).all()

        for config in configs:
            risk = db.scalar(select(RiskLimit).where(RiskLimit.user_id == config.user_id))
            if risk is not None and risk.kill_switch:
                logger.info("긴급 정지 중이라 전략 %d 신호 계산을 건너뜁니다.", config.id)
                continue
            for symbol in config.symbols:
                try:
                    evaluation = self.evaluate(
                        symbol, config.strategy, config.parameters, as_of
                    )
                except Exception:
                    logger.exception("신호 계산 실패 (전략 %d, %s)", config.id, symbol)
                    continue
                if evaluation is None or evaluation.signal_date != as_of:
                    # No bar for today: a holiday, or the data source is late.
                    logger.info("%s: %s 일봉이 없어 신호를 건너뜁니다.", symbol, as_of)
                    continue
                if evaluation.signal not in ACTIONABLE:
                    continue
                signal = self._store(db, config, symbol, evaluation)
                if signal is not None:
                    created.append(signal)

        if not notify:
            return created
        for signal in created:
            config = db.get(StrategyConfig, signal.strategy_config_id)
            self.notifications.send_signal(db, config.user_id, signal, config.name)
        return created

    def _store(
        self,
        db: Session,
        config: StrategyConfig,
        symbol: str,
        evaluation: Evaluation,
    ) -> Signal | None:
        key = f"{config.id}:{symbol}:{evaluation.signal_date.isoformat()}:{evaluation.signal}"
        if db.scalar(select(Signal.id).where(Signal.dedup_key == key)) is not None:
            return None
        signal = Signal(
            dedup_key=key,
            strategy_config_id=config.id,
            symbol=symbol,
            strategy=config.strategy,
            side=evaluation.signal,
            signal_date=evaluation.signal_date,
            close_price=evaluation.close,
            reason=evaluation.reason,
            indicators=evaluation.indicators,
        )
        db.add(signal)
        try:
            db.flush()
        except IntegrityError:
            # Another run stored it first; the unique key keeps it single.
            db.rollback()
            return None
        audit.record(db, "worker", "signal_created", key)
        db.commit()
        logger.info("신호 생성: %s", key)
        return signal

    # ---- gate check -------------------------------------------------------

    def verify_against_backtest(
        self,
        symbol: str,
        strategy_name: str,
        parameters: dict,
        start_date: date,
        end_date: date,
    ) -> dict:
        """Replay live evaluation day by day and compare with the backtest view."""
        strategy = get_strategy(strategy_name)
        parameters = strategy.resolve_parameters(parameters)
        days = window_days(strategy, parameters)
        fetch_start = start_date - timedelta(days=days)
        _, _, prices = self.technical.load_prices(
            symbol, fetch_start, end_date, strategy.required_history(parameters)
        )

        # What the backtester sees: one pass over the whole requested period,
        # with the same warm-up the backtest API uses.
        _, _, backtest_prices = self.technical.load_prices(
            symbol, start_date, end_date, strategy.required_history(parameters)
        )
        reference, _ = strategy.apply(backtest_prices, parameters)
        reference = reference.loc[
            (reference.index.date >= start_date) & (reference.index.date <= end_date)
        ]

        matched, mismatches = 0, []
        for timestamp, row in reference.iterrows():
            day = timestamp.date()
            window = prices.loc[
                (prices.index.date >= day - timedelta(days=days))
                & (prices.index.date <= day)
            ]
            live = evaluate_frame(strategy, parameters, window)
            live_signal = live.signal if live and live.signal_date == day else None
            expected = str(row["signal"])
            if live_signal == expected or (live_signal is None and expected == "HOLD"):
                matched += 1
            else:
                mismatches.append({
                    "date": day.isoformat(),
                    "backtest": expected,
                    "live": live_signal,
                })

        actionable = int(reference["signal"].isin(ACTIONABLE).sum())
        return {
            "symbol": symbol,
            "strategy": strategy.name.value,
            "parameters": parameters,
            "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
            "trading_days": len(reference),
            "backtest_signal_count": actionable,
            "matched_days": matched,
            "mismatches": mismatches,
            "passed": not mismatches,
        }
