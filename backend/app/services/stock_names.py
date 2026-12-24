"""Names for stock codes, from what the database already knows."""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.schemas.corp_info import CorpInfo
from app.schemas.trading import PopularStock


def stock_names(db: Session, symbols: Iterable[str]) -> dict[str, str]:
    """From DART's company list, or better, as the exchange writes them."""
    symbols = set(symbols)
    names = {}
    for code, name in (
        (CorpInfo.stock_code, CorpInfo.corp_name), (PopularStock.symbol, PopularStock.name)
    ):
        names.update((row[0], row[1]) for row in db.execute(
            select(code, name).where(code.in_(symbols))
        ))
    return names


def stock_label(db: Session, symbol: str) -> str:
    """"삼성전자(005930)", or the code alone when the name is not known."""
    name = stock_names(db, [symbol]).get(symbol)
    return f"{name}({symbol})" if name else symbol
