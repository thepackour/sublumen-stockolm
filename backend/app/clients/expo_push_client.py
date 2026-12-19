from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx

from app.core.config import settings
from app.core.logger import logger

_TOKEN_PATTERN = re.compile(r"^(ExponentPushToken|ExpoPushToken)\[[^\]]+\]$")
_BATCH_SIZE = 100  # Expo accepts up to 100 messages per request.


def is_expo_push_token(token: str) -> bool:
    return bool(_TOKEN_PATTERN.match(token or ""))


@dataclass
class PushMessage:
    to: str
    title: str
    body: str
    data: dict = field(default_factory=dict)
    sound: str | None = "default"
    priority: str = "high"
    channel_id: str | None = None

    def payload(self) -> dict:
        payload = {
            "to": self.to,
            "title": self.title,
            "body": self.body,
            "data": self.data,
            "priority": self.priority,
        }
        if self.sound:
            payload["sound"] = self.sound
        if self.channel_id:
            payload["channelId"] = self.channel_id
        return payload


@dataclass
class PushResult:
    sent: int = 0
    failed: int = 0
    # Tokens Expo says are no longer registered; the caller deactivates them.
    invalid_tokens: list[str] = field(default_factory=list)


class ExpoPushClient:
    """Sends notifications through the Expo Push Service.

    https://docs.expo.dev/push-notifications/sending-notifications/
    """

    def __init__(self, http_client: httpx.Client | None = None):
        self.http = http_client or httpx.Client(timeout=15)

    def send(self, messages: list[PushMessage]) -> PushResult:
        result = PushResult()
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if settings.EXPO_ACCESS_TOKEN:
            headers["Authorization"] = f"Bearer {settings.EXPO_ACCESS_TOKEN}"

        for start in range(0, len(messages), _BATCH_SIZE):
            batch = messages[start:start + _BATCH_SIZE]
            try:
                response = self.http.post(
                    settings.EXPO_PUSH_URL,
                    json=[message.payload() for message in batch],
                    headers=headers,
                )
                response.raise_for_status()
                tickets = response.json().get("data", [])
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Expo 푸시 전송 실패 (%d건): %s", len(batch), exc)
                result.failed += len(batch)
                continue

            for message, ticket in zip(batch, tickets):
                if ticket.get("status") == "ok":
                    result.sent += 1
                    continue
                result.failed += 1
                error = (ticket.get("details") or {}).get("error")
                if error == "DeviceNotRegistered":
                    result.invalid_tokens.append(message.to)
                logger.warning("Expo 푸시 거부: %s (%s)", ticket.get("message"), error)
        return result
