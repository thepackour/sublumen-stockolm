"""SEC EDGAR: reports and filings of companies listed in the US. No key needed.

The SEC asks automated clients to name a contact in the User-Agent and to stay
under 10 requests a second (sec.gov/os/accessing-edgar-data).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

import httpx

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
DATA_URL = "https://data.sec.gov"
TICKERS_MAX_AGE = 24 * 60 * 60
# A busy filer (a bank) puts a year of filings in several files.
MAX_FILING_FILES = 5


class SecNotConfigured(Exception):
    """SEC_CONTACT_EMAIL is not set."""


def filing_url(cik: int, accession: str) -> str:
    return (
        f"https://www.sec.gov/Archives/edgar/data/{cik}/"
        f"{accession.replace('-', '')}/{accession}-index.htm"
    )


class SecClient:

    def __init__(
            self, contact_email: str, http_client: httpx.Client | None = None,
            min_interval: float = 0.2,
            clock: Callable[[], float] = time.monotonic,
            sleep: Callable[[float], None] = time.sleep,
    ):
        self.contact_email = contact_email.strip()
        self.http = http_client or httpx.Client(timeout=20, follow_redirects=True)
        self._min_interval = min_interval
        self._clock, self._sleep = clock, sleep
        self._last_call: float | None = None
        self._lock = threading.Lock()  # one request at a time keeps the pace
        self._tickers: dict[str, int] = {}
        self._tickers_at = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.contact_email)

    def _get(self, url: str) -> Any | None:
        """The JSON, or None when the SEC does not have it (404)."""
        if not self.enabled:
            raise SecNotConfigured("SEC_CONTACT_EMAIL이 설정되지 않았습니다.")
        with self._lock:
            if self._last_call is not None:
                wait = self._min_interval - (self._clock() - self._last_call)
                if wait > 0:
                    self._sleep(wait)
            self._last_call = self._clock()
            response = self.http.get(
                url, headers={"User-Agent": f"stock-olm {self.contact_email}"}
            )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    def cik(self, symbol: str) -> int | None:
        """The SEC's company number. None for ETFs and unknown tickers."""
        if not self._tickers or self._clock() - self._tickers_at > TICKERS_MAX_AGE:
            rows = self._get(TICKERS_URL) or {}
            self._tickers = {row["ticker"].upper(): int(row["cik_str"]) for row in rows.values()}
            self._tickers_at = self._clock()
        return self._tickers.get(symbol.upper().replace(".", "-"))  # BRK.B is BRK-B here

    def company_facts(self, cik: int) -> dict | None:
        """Every number of every report, by accounting item."""
        return self._get(f"{DATA_URL}/api/xbrl/companyfacts/CIK{cik:010d}.json")

    def filings(self, cik: int, since: str) -> list[dict]:
        """Filings from ``since`` (YYYY-MM-DD) on, newest first."""
        data = self._get(f"{DATA_URL}/submissions/CIK{cik:010d}.json")
        if data is None:
            return []
        rows = _rows(data["filings"]["recent"])
        older = [f for f in data["filings"].get("files") or [] if f["filingTo"] >= since]
        if len(older) > MAX_FILING_FILES:
            raise ValueError("SEC 공시가 너무 많아 모두 확인하지 못했습니다.")
        for file in older:
            rows += _rows(self._get(f"{DATA_URL}/submissions/{file['name']}") or {})
        rows = [row for row in rows if row["filingDate"] >= since]
        return sorted(rows, key=lambda row: row["filingDate"], reverse=True)


def _rows(columns: dict[str, list]) -> list[dict]:
    """The SEC sends one list per column."""
    names = ("form", "filingDate", "items", "accessionNumber")
    values = [columns.get(name) or [] for name in names]
    return [dict(zip(names, row)) for row in zip(*values)]
