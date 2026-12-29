"""Post titles from jongto.net (종토넷), a Korean stock community.

robots.txt (checked 2026-12-29) allows this per-stock list and disallows the
all-stocks list (/api/articles), so only this one is used. Keep it light: one
small request per stock a day (a second one if the first failed), no post bodies,
no authors. If the site refuses the request, fail; do not work around it.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import requests

PAGE_SIZE = 50


@dataclass(frozen=True)
class Post:
    code: str
    title: str

    @property
    def url(self) -> str:
        return f"https://jongto.net/jongto/{self.code}"


def find_posts(data) -> list[dict]:
    """The response holds the page counters and one list of posts."""
    if not isinstance(data, dict):
        raise ValueError("종토넷 응답 형식이 달라졌습니다.")
    for value in data.values():
        if isinstance(value, list):
            return value
    raise ValueError("종토넷 응답에 글 목록이 없습니다.")


class JongtoClient:

    def __init__(self, http_client=requests, min_interval: float = 2.0, sleep=time.sleep):
        self.http_client = http_client
        self.min_interval = min_interval
        self.sleep = sleep
        self._called = False

    def recent_posts(self, symbol: str) -> list[Post]:
        """Newest posts about a stock in the last 24 hours."""
        if self._called:
            self.sleep(self.min_interval)
        self._called = True
        response = self.http_client.get(
            "https://jongto.net/api/stock-articles",
            params={
                "stockId": symbol, "type": "domestic", "page": 1, "pageSize": PAGE_SIZE,
                "order": "newest", "timeRange": "24h",
            },
            headers={"User-Agent": "stockolm/1.0", "Accept": "application/json"},
            timeout=10,
        )
        response.raise_for_status()
        return [
            Post(str(item["code"]), " ".join(str(item["title"]).split())[:200])
            for item in find_posts(response.json())
            if item.get("code") and item.get("title")
        ]
