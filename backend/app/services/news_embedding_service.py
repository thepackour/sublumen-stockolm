from app.clients.openai_embedding import EmbeddingClient
from app.core.logger import logger
from app.schemas import News
from app.schemas.news_embedding import NewsEmbedding
from app.util.news_chunker import NewsChunker


class NewsEmbeddingService:

    def __init__(
            self,
            embedding_client: EmbeddingClient,
    ):
        self.embedding_client = embedding_client
        self.news_chunker = NewsChunker()

    def embed_news(self, news: News) -> list[NewsEmbedding]:
        """[] without an API key: the news is kept and embedded later."""
        if not self.embedding_client.configured:
            logger.warning("OPENAI_API_KEY가 없어 뉴스 임베딩을 건너뜁니다.")
            return []
        text = f"""\
        제목: {news.title}
        {news.content}"""

        chunks = self.news_chunker.split(text)
        embeddings = self.embedding_client.embed_chunks(chunks)
        return [
            NewsEmbedding(
                news_id=news.id,
                chunk_index=i,
                chunk_text=chunks[i],
                embedding=embeddings[i],
                published_at=news.published_at,
            )
            for i in range(len(embeddings))
        ]
