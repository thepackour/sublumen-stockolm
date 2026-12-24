"""The US account check must only read, and must go on after a refusal."""
import os
from datetime import date

os.environ.setdefault("GEMINI_API_KEY", "test-key")

import httpx

from app.clients.kis_client import KisClient
from app.scripts.try_us_account import broker_checks, run_checks


def test_checks_only_read_and_survive_a_refusal(capsys):
    calls = []

    def server(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/tokenP":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        calls.append(request)
        if request.url.path.endswith("/inquire-psamount"):
            return httpx.Response(200, json={"rt_cd": "1", "msg_cd": "X1", "msg1": "거절"})
        # KIS mixes objects, lists and empty lists.
        return httpx.Response(200, json={
            "rt_cd": "0", "output": {"last": "201.5"}, "output1": [], "output2": [], "output3": {},
        })

    kis = KisClient(
        "key", "secret", "50123456-01", "https://openapivts.koreainvestment.com:29443",
        http_client=httpx.Client(transport=httpx.MockTransport(server)),
        min_interval=0, sleep=lambda seconds: None,
    )
    failed = run_checks(broker_checks(kis, date(2026, 12, 24)))

    printed = capsys.readouterr().out
    assert failed == 3  # the refused buying power, once per exchange
    assert "last=201.5" in printed and "거절" in printed
    assert "50123456" not in printed
    assert {request.method for request in calls} == {"GET"}
    # Account queries use paper ids (V...), quotes have one id for both.
    assert all(
        request.headers["tr_id"].startswith("V")
        for request in calls if "/trading/" in request.url.path
    )
