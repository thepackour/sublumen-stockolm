"""KRX trading days (weekends, public holidays, the 12/31 year-end closing).

Ad hoc closings announced after the package was released are missing here, so
the order service also handles the broker's "not a business day" answer.
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

from app.core.logger import logger


@lru_cache(maxsize=8)
def _sessions(year: int) -> frozenset[date] | None:
    """Trading days of one year, or None when the calendar cannot say."""
    try:
        import exchange_calendars  # slow import, only needed by the worker

        calendar = exchange_calendars.get_calendar(
            "XKRX", start=f"{year}-01-01", end=f"{year}-12-31"
        )
        return frozenset(session.date() for session in calendar.sessions)
    except Exception:
        logger.exception("%d년 휴장일 달력을 읽지 못해 주말만 제외합니다.", year)
        return None


def is_trading_day(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    sessions = _sessions(day.year)
    return True if sessions is None else day in sessions


def next_trading_day(day: date) -> date:
    day += timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day
