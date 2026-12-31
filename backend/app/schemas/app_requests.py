"""Pydantic request bodies for the mobile app API."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.technical_analysis import StrategyName


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)
    otp: str | None = Field(default=None, max_length=10)


class DeviceRegisterRequest(BaseModel):
    expo_push_token: str = Field(min_length=10, max_length=255)
    platform: str | None = Field(default=None, max_length=20)
    name: str | None = Field(default=None, max_length=100)


def _clean_symbols(symbols: list[str]) -> list[str]:
    cleaned = []
    for symbol in symbols:
        value = symbol.strip().upper()
        if not value or len(value) > 20:
            raise ValueError("종목 코드는 1~20자여야 합니다.")
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


class StrategyConfigCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    strategy: StrategyName
    parameters: dict[str, float] = Field(default_factory=dict)
    symbols: list[str] = Field(min_length=1, max_length=50)
    enabled: bool = True

    _symbols = field_validator("symbols")(_clean_symbols)


class StrategyIdeaCreateRequest(BaseModel):
    """What the user wants in their own words, and the stocks to test on."""

    wish: str = Field(min_length=2, max_length=500)
    # Every stock adds to the test time on a small server.
    symbols: list[str] = Field(min_length=1, max_length=5)

    _symbols = field_validator("symbols")(_clean_symbols)
    _wish = field_validator("wish", mode="before")(
        lambda value: value.strip() if isinstance(value, str) else value
    )


class StrategyIdeaAdoptRequest(BaseModel):
    candidate: int = Field(ge=0, le=10)


class StrategyConfigUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    parameters: dict[str, float] | None = None
    symbols: list[str] | None = Field(default=None, min_length=1, max_length=50)
    enabled: bool | None = None

    @field_validator("symbols")
    @classmethod
    def clean(cls, value):
        return None if value is None else _clean_symbols(value)


class TradingSettingsUpdateRequest(BaseModel):
    kill_switch: bool | None = None
    # LIVE_AUTO (stage 4) cannot be chosen yet.
    automation_mode: Literal["SIGNAL_ONLY", "APPROVAL", "PAPER_AUTO"] | None = None
    # Risk limits; send null to go back to the server default.
    max_order_amount: float | None = Field(default=None, gt=0, le=1_000_000_000)
    max_positions: int | None = Field(default=None, ge=1, le=50)
    max_weight_per_symbol: float | None = Field(default=None, gt=0, le=1)
    max_daily_loss: float | None = Field(default=None, gt=0, le=1_000_000_000)
    whitelist: list[str] | None = Field(default=None, max_length=100)
    stop_loss_rate: float | None = Field(default=None, ge=0, le=0.5)  # 0: off
    stop_loss_auto: bool | None = None
    market_filter: bool | None = None

    _whitelist = field_validator("whitelist")(
        lambda value: None if value is None else _clean_symbols(value)
    )


class SignalVerifyRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)
    strategy: StrategyName
    parameters: dict[str, float] = Field(default_factory=dict)
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def validate_range(self):
        if self.start_date > self.end_date:
            raise ValueError("start_date는 end_date보다 늦을 수 없습니다.")
        if (self.end_date - self.start_date).days > 366 * 3:
            raise ValueError("검증 기간은 3년 이내로 지정해 주세요.")
        return self


class StockAnalysisRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)


class ChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=4000)


class AnalysisChatRequest(BaseModel):
    # The app keeps the conversation and sends it whole; the last one is the question.
    messages: list[ChatMessage] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def _ends_with_question(self):
        if self.messages[-1].role != "user":
            raise ValueError("마지막 메시지는 질문이어야 합니다.")
        return self
