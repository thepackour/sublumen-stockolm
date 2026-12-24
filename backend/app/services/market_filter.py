"""Market filter: no new buys while KOSPI is below its 200-day average."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Callable

from app.core.logger import logger

KOSPI = "KS11"
AVERAGE_DAYS = 200
FETCH = timedelta(days=400)  # enough calendar days for 200 trading days
MAX_AGE = timedelta(days=10)  # the source can lag a day, and holidays can last a week


class MarketFilter:

    def __init__(self, load_index: Callable):
        """``load_index(symbol, start, end)`` gives a frame with a Close column."""
        self.load_index = load_index

    def buy_block(self, day: date) -> str | None:
        """Why nothing new should be bought on ``day``, or None.

        Like an unchecked disclosure, an unreadable index means no buying.
        """
        try:
            index = self.load_index(KOSPI, (day - FETCH).isoformat(), day.isoformat())
            close = index["Close"].dropna().sort_index()
            if len(close) < AVERAGE_DAYS or day - close.index[-1].date() > MAX_AGE:
                raise ValueError("코스피 자료가 모자라거나 오래됐습니다.")
        except Exception:
            logger.exception("시장 필터: 코스피 조회 실패")
            return "코스피 흐름을 확인하지 못했어요"
        gap = (float(close.iloc[-1]) / float(close.iloc[-AVERAGE_DAYS:].mean()) - 1) * 100
        if gap >= 0:
            return None
        return f"코스피가 200일 평균보다 {abs(gap):.1f}% 낮아 새로 사는 것을 쉬고 있어요"
