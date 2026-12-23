from __future__ import annotations

from openai import OpenAI

from app.core.config import settings
from app.core.logger import logger

MODEL = "text-embedding-3-small"
# Must equal the size of news_embedding.embedding (see init_db).
DIMENSIONS = 1536


class EmbeddingClient:

    def __init__(self, api_key: str | None = None, client: OpenAI | None = None):
        self.api_key = settings.OPENAI_API_KEY if api_key is None else api_key
        self._client = client

    @property
    def configured(self) -> bool:
        return self._client is not None or bool(self.api_key)

    @property
    def client(self) -> OpenAI:
        # Built on first use: OpenAI() raises without a key, and a missing key
        # must not stop the API or the worker from starting.
        if self._client is None:
            self._client = OpenAI(api_key=self.api_key, timeout=30)
        return self._client

    def embed_chunks(self, chunks: list[str]) -> list[list[float]]:
        """One vector per chunk, in the same order."""
        if not chunks:
            return []
        response = self.client.embeddings.create(
            model=MODEL, input=chunks, dimensions=DIMENSIONS
        )
        logger.debug("임베딩 API: 청크 %d개 생성", len(response.data))
        return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]

    def embed_keyword(self, keyword: str) -> list[float]:
        return self.embed_chunks([keyword])[0]
