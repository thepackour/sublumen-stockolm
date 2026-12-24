from pydantic.dataclasses import dataclass


@dataclass
class StockInfo:
    symbol: str
    name: str
    market: str
    sector: str | None
    industry: str | None
    is_domestic: bool
    currency: str | None
    english_name: str | None = None  # searchable too, when `name` is Korean
