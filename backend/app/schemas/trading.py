"""Tables for signals, orders and the app.

Stage 2 (approve-in-app on the KIS paper account) writes orders, fills,
positions and the account snapshot. Only the worker talks to the broker.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.schemas.database import Base, TimestampMixin, utc_now


class StrategyConfig(Base, TimestampMixin):
    """A strategy the worker evaluates every trading day for a list of symbols."""

    __tablename__ = "strategy_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    strategy: Mapped[str] = mapped_column(String(50), nullable=False)
    parameters: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    symbols: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class StrategyIdea(Base, TimestampMixin):
    """Strategies the AI made from a wish, with their test results.

    ``result`` holds the candidates the app shows. Nothing trades on this table:
    a chosen candidate is copied into ``strategy_configs``.
    """

    __tablename__ = "strategy_ideas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    wish: Mapped[str] = mapped_column(Text, nullable=False)
    symbols: Mapped[list] = mapped_column(JSON, nullable=False)
    # RUNNING -> DONE | FAILED
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class Signal(Base, TimestampMixin):
    __tablename__ = "signals"
    __table_args__ = (UniqueConstraint("dedup_key", name="uq_signals_dedup_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # "<strategy_config_id>:<symbol>:<signal_date>:<side>" - one signal per bar.
    dedup_key: Mapped[str] = mapped_column(String(200), nullable=False)
    strategy_config_id: Mapped[int] = mapped_column(
        ForeignKey("strategy_configs.id"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    strategy: Mapped[str] = mapped_column(String(50), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY / SELL
    signal_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    close_price: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    indicators: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # NEW -> NOTIFIED (stage 1); APPROVED / REJECTED / EXPIRED (stage 2).
    # REVIEWED: the hub read it as one of its inputs.
    status: Mapped[str] = mapped_column(String(20), default="NEW", nullable=False)
    notified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Order(Base, TimestampMixin):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_orders_idempotency_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    signal_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("signals.id"), nullable=True
    )
    account_type: Mapped[str] = mapped_column(String(10), nullable=False)  # PAPER / LIVE
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    order_type: Mapped[str] = mapped_column(String(10), nullable=False)  # MARKET / LIMIT
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # PROPOSED -> APPROVED -> SUBMITTING -> SUBMITTED -> FILLED | PARTIAL | UNFILLED
    # PROPOSED -> REJECTED | EXPIRED;  any step before SUBMITTING -> VETOED
    # SUBMITTING -> FAILED (broker refused) | UNKNOWN (no answer; check by hand)
    status: Mapped[str] = mapped_column(String(20), default="PROPOSED", nullable=False)
    broker_order_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Columns below were added in stage 2 (init_db adds them to old tables).
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    estimated_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Plain-language note on why and how much, shown on the approval card.
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    veto_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    risk_checks: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    filled_quantity: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    average_fill_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Set when the hub decided this order; signal_id is then empty.
    hub_decision_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("hub_decisions.id"), nullable=True
    )
    # Stage 3: approved by the rules (PAPER_AUTO), not by the user.
    is_auto: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    @property
    def is_stop_loss(self) -> bool:
        return self.idempotency_key.startswith("stop:")


class Fill(Base, TimestampMixin):
    __tablename__ = "fills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    fee: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Position(Base, TimestampMixin):
    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("account_type", "symbol", name="uq_positions_account_symbol"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_type: Mapped[str] = mapped_column(String(10), nullable=False)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    average_price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # As the broker reported them at the last sync; null until then.
    name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    current_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    profit_loss: Mapped[Optional[float]] = mapped_column(Float, nullable=True)


class AccountSnapshot(Base):
    """Latest balance the worker read from the broker, one row per account."""

    __tablename__ = "account_snapshots"

    account_type: Mapped[str] = mapped_column(String(10), primary_key=True)
    cash: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # 예수금
    # D+2 예수금: cash after unsettled trades; used for buying power.
    settled_cash: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    stock_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    profit_loss: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # Change of total assets against the previous trading day (자산증감액).
    asset_change: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AccountDaily(Base):
    """Last balance read on each day, so the weekly report can show the change."""

    __tablename__ = "account_daily"

    account_type: Mapped[str] = mapped_column(String(10), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    total_value: Mapped[float] = mapped_column(Float, nullable=False)
    cash: Mapped[float] = mapped_column(Float, nullable=False)
    stock_value: Mapped[float] = mapped_column(Float, nullable=False)


class Reconciliation(Base):
    """Morning check of the broker's holdings against the app's own fills.

    ``positions`` is rewritten from the broker all day, so it cannot show a
    mismatch. Expected holdings are instead the last agreed holdings plus
    every fill recorded since (``last_fill_id``).
    """

    __tablename__ = "reconciliations"
    __table_args__ = (
        UniqueConstraint("account_type", "day", name="uq_reconciliations_account_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_type: Mapped[str] = mapped_column(String(10), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Broker holdings at the check: symbol -> quantity.
    holdings: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # [{"symbol", "expected", "actual"}], empty when ok.
    differences: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    last_fill_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # The user accepted the broker's numbers as the new starting point.
    accepted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WeeklyReport(Base, TimestampMixin):
    """Rule-based weekly trading report (no LLM), one per user and week."""

    __tablename__ = "weekly_reports"
    __table_args__ = (
        UniqueConstraint("user_id", "week_start", name="uq_weekly_reports_user_week"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    week_end: Mapped[date] = mapped_column(Date, nullable=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)


class BrokerToken(Base):
    """KIS access token (valid 24h). Kept so a worker restart reuses it."""

    __tablename__ = "broker_tokens"

    env: Mapped[str] = mapped_column(String(10), primary_key=True)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrokerStatus(Base):
    """Result of the worker's last broker call, so the app can show why it fails.

    No row means the worker has no KIS keys at all (backend/kis.env missing).
    """

    __tablename__ = "broker_status"

    env: Mapped[str] = mapped_column(String(10), primary_key=True)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RiskLimit(Base, TimestampMixin):
    """One row per user: kill switch, automation stage and risk limits."""

    __tablename__ = "risk_limits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), unique=True, nullable=False
    )
    # Emergency stop. When true, no signal is sent and (later) no order is placed.
    kill_switch: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Roadmap stage the account runs at: SIGNAL_ONLY (1), APPROVAL (2),
    # PAPER_AUTO (3), LIVE_AUTO (4).
    automation_mode: Mapped[str] = mapped_column(
        String(20), default="SIGNAL_ONLY", nullable=False
    )
    max_order_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    max_daily_loss: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    max_positions: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_weight_per_symbol: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    whitelist: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # Set when the morning check found a mismatch: no automatic order is made
    # or sent until the user resumes it in the app. Approvals still work.
    auto_halted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    auto_halt_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Sell a holding this far below its buy price (0.1 = 10%). None: the server
    # default, 0: off.
    stop_loss_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Stop-loss sells go out without approval, also in APPROVAL mode.
    stop_loss_auto: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    # No new buys while KOSPI is below its 200-day average.
    market_filter: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )


class Device(Base, TimestampMixin):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    expo_push_token: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    platform: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    actor: Mapped[str] = mapped_column(String(50), nullable=False)  # user:<id> / worker
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    target: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    beat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentRun(Base):
    """One run of a pipeline stage ("agent"), shown on the public dashboard."""

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    # RUNNING -> DONE | FAILED
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Short public text such as "신호 2건". Never amounts or parameters.
    detail: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)


class AgentReport(Base):
    """An analysis agent's opinion on one stock, in the shared report format.

    A new row is written only when the opinion changes; ``checked_at`` moves on
    every run. Old rows stay, so past opinions can be compared with prices.
    The hub reads them; the risk manager, which sizes orders, does not.
    """

    __tablename__ = "agent_reports"
    __table_args__ = (Index("ix_agent_reports_agent_symbol", "agent", "symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent: Mapped[str] = mapped_column(String(30), nullable=False)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    verdict: Mapped[str] = mapped_column(String(10), nullable=False)  # POSITIVE / NEUTRAL / NEGATIVE
    confidence: Mapped[float] = mapped_column(Float, nullable=False)  # 0-1
    # Up to three [{"text", "url"}], most important first.
    reasons: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    # What the opinion is based on, e.g. "2026년 3분기 보고서".
    basis: Mapped[str] = mapped_column(String(100), nullable=False)
    data: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class PopularStock(Base, TimestampMixin):
    """A stock picked for being popular on one day; see ``popular_stocks``."""

    __tablename__ = "popular_stocks"
    __table_args__ = (
        UniqueConstraint("pick_date", "symbol", name="uq_popular_stocks_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pick_date: Mapped[date] = mapped_column(Date, nullable=False)
    basis_date: Mapped[date] = mapped_column(Date, nullable=False)  # day of the trading values
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    sources: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # amount, views


class HubDecision(Base, TimestampMixin):
    """The hub's decision on one stock for one day, with everything it read."""

    __tablename__ = "hub_decisions"
    __table_args__ = (
        UniqueConstraint("user_id", "symbol", "decision_date", name="uq_hub_decisions_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    decision_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY / SELL / HOLD
    # AI | RULE (code left only HOLD) | DISAGREED (answers differed) | ERROR
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # 0-1
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # [{"agent", "text"}]
    close_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # {"items": all the hub was given, "answers": each vote,
    #  "popular": decided on only because the stock is popular,
    #  "held": the stock was in the account}
    data: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    model: Mapped[str] = mapped_column(String(60), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(10), nullable=False)
    # Why a BUY or SELL led to no order, e.g. the daily limit of new buys.
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The order or alert for this decision was made; a second run skips it.
    handled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AnalysisSummary(Base, TimestampMixin):
    """Daily plain-language summary written by the explainer agent.

    The public dashboard shows it a day later, so it never mentions the account.
    weights: share of each analysis among that day's main reasons, e.g.
    {"technical": 0.6, "news": 0.25, "sentiment": 0.15}.
    """

    __tablename__ = "analysis_summaries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    summary_date: Mapped[date] = mapped_column(Date, nullable=False, unique=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    weights: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class StockAnalysis(Base, TimestampMixin):
    """One deep analysis of a stock, written by the analysis agent on request.

    result holds the four cards and the detailed text the app shows. A DONE
    row is reused instead of running again until ``valid_until``.
    """

    __tablename__ = "stock_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # RUNNING -> DONE | FAILED
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
