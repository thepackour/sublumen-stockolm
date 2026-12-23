"""Every listed Korean stock with the day's trading value (거래대금).

KRX itself has today's numbers right after the close. When it does not answer,
the daily copies that FinanceDataReader keeps on GitHub are used instead; those
may be a day old, so the date always comes with the rows.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import requests

from app.core.logger import logger

KRX_URL = "https://data.krx.co.kr/comm/bldAttendant"
COPY_URL = (
    "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache"
    "/refs/heads/master/data/listing/krx/{day}.csv"
)
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://data.krx.co.kr/contents/MDC/MDI/outerLoader/index.cmd",
}
TIMEOUT_SECONDS = 20
MAX_COPY_AGE_DAYS = 7


@dataclass(frozen=True)
class ListedStock:
    symbol: str
    name: str
    market: str  # KOSPI / KOSDAQ / KOSDAQ GLOBAL / KONEX
    department: str  # 소속부, e.g. "관리종목(소속부없음)"; "" for KOSPI
    open: float  # 0 on a day without trading
    amount: float  # trading value in won


def _number(value) -> float:
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return 0.0


class KrxClient:

    def __init__(self, http_client=requests):
        self.http = http_client

    def listed_stocks(self, day: date) -> tuple[date, list[ListedStock]]:
        """The stocks on ``day``, or on the latest earlier day that is available."""
        try:
            return self._from_krx()
        except Exception as exc:
            logger.warning("KRX 전종목 시세를 읽지 못해 GitHub 사본을 씁니다: %s", exc)
        for age in range(MAX_COPY_AGE_DAYS + 1):
            copied = day - timedelta(days=age)
            stocks = self._from_copy(copied)
            if stocks:
                return copied, stocks
        raise RuntimeError("거래대금 순위를 가져올 수 없습니다.")

    def _from_krx(self) -> tuple[date, list[ListedStock]]:
        response = self.http.get(
            f"{KRX_URL}/executeForResourceBundle.cmd",
            params={"baseName": "krx.mdc.i18n.component", "key": "B128.bld"},
            headers=HEADERS, timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        latest = response.json()["result"]["output"][0]["max_work_dt"]
        response = self.http.post(
            f"{KRX_URL}/getJsonData.cmd",
            data={
                "bld": "dbms/MDC/STAT/standard/MDCSTAT01501", "mktId": "ALL", "trdDd": latest,
                "share": "1", "money": "1", "csvxls_isNo": "false",
            },
            headers=HEADERS, timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        stocks = [
            ListedStock(
                row["ISU_SRT_CD"], row["ISU_ABBRV"], row["MKT_NM"], row.get("SECT_TP_NM") or "",
                _number(row["TDD_OPNPRC"]), _number(row["ACC_TRDVAL"]),
            )
            for row in response.json()["OutBlock_1"]
        ]
        if not any(stock.amount for stock in stocks):
            raise ValueError("거래대금이 아직 없습니다.")
        return datetime.strptime(latest, "%Y%m%d").date(), stocks

    def _from_copy(self, day: date) -> list[ListedStock]:
        response = self.http.get(COPY_URL.format(day=day.isoformat()), timeout=TIMEOUT_SECONDS)
        if response.status_code == 404:  # a holiday, or not copied yet
            return []
        response.raise_for_status()
        return [
            ListedStock(
                row["Code"], row["Name"], row["Market"], row["Dept"] or "",
                _number(row["Open"]), _number(row["Amount"]),
            )
            for row in csv.DictReader(response.content.decode("utf-8-sig").splitlines())
        ]
