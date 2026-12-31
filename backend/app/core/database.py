from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.logger import logger
from app.schemas import Base
from app.schemas.news_embedding import NewsEmbedding


def get_database_url() -> str:
    return settings.DATABASE_URL


def create_db_engine(database_url: Optional[str] = None):
    url = database_url or get_database_url()

    if url.startswith("sqlite"):
        return create_engine(url)
    return create_engine(
        url,
        pool_pre_ping=True,
    )


engine = create_db_engine()

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False
)


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _match_embedding_dimensions(connection):
    """Resize news_embedding.embedding when the model's vector size changed.

    Vectors of another model cannot be converted or compared, so old rows are
    dropped. The news stays, and the worker embeds it again.
    """
    wanted = NewsEmbedding.__table__.c.embedding.type.dim
    # pgvector keeps the number of dimensions in atttypmod.
    current = connection.scalar(text(
        "SELECT atttypmod FROM pg_attribute "
        "WHERE attrelid = to_regclass('news_embedding') AND attname = 'embedding'"
    ))
    if current == wanted:
        return
    deleted = connection.execute(text("DELETE FROM news_embedding")).rowcount
    connection.execute(text(
        f"ALTER TABLE news_embedding ALTER COLUMN embedding TYPE vector({wanted})"
    ))
    logger.info("뉴스 임베딩 차원 변경: %s -> %s, 이전 임베딩 %d개 삭제", current, wanted, deleted)


def init_db():
    if engine.dialect.name != "postgresql":
        Base.metadata.create_all(bind=engine)
        return

    # backend and worker start together and both run this, so hold an
    # advisory lock while creating the schema.
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(724501)"))
        # news_embedding uses pgvector's VECTOR type, which a fresh database
        # does not have until the extension is created.
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(bind=connection)
        _match_embedding_dimensions(connection)

        # ``create_all`` creates missing tables but does not alter tables that
        # already exist.  These columns replaced the former stock relation, so
        # add them for databases created by older versions of the application.
        for column in (
            "stock_ticker VARCHAR(100)",
            "stock_name VARCHAR(100)",
            "flag INTEGER NOT NULL DEFAULT 0",
        ):
            connection.execute(text(f"ALTER TABLE news ADD COLUMN IF NOT EXISTS {column}"))

        # Stage 2 columns on the orders table, which stage 0 created empty.
        for column in (
            "user_id INTEGER REFERENCES users(id)",
            "estimated_price DOUBLE PRECISION",
            "reason TEXT",
            "veto_reason TEXT",
            "risk_checks JSON",
            "expires_at TIMESTAMP WITH TIME ZONE",
            "approved_at TIMESTAMP WITH TIME ZONE",
            "submitted_at TIMESTAMP WITH TIME ZONE",
            "filled_quantity INTEGER",
            "average_fill_price DOUBLE PRECISION",
        ):
            connection.execute(text(f"ALTER TABLE orders ADD COLUMN IF NOT EXISTS {column}"))

        # Stage 3 columns.
        connection.execute(text(
            "ALTER TABLE orders ADD COLUMN IF NOT EXISTS is_auto BOOLEAN NOT NULL DEFAULT false"
        ))
        connection.execute(text(
            "ALTER TABLE orders ADD COLUMN IF NOT EXISTS "
            "hub_decision_id INTEGER REFERENCES hub_decisions(id)"
        ))
        for column in (
            "auto_halted_at TIMESTAMP WITH TIME ZONE",
            "auto_halt_reason TEXT",
            "stop_loss_rate DOUBLE PRECISION",
            "stop_loss_auto BOOLEAN NOT NULL DEFAULT false",
            "market_filter BOOLEAN NOT NULL DEFAULT false",
        ):
            connection.execute(text(f"ALTER TABLE risk_limits ADD COLUMN IF NOT EXISTS {column}"))

        # Shown per holding in the app; filled by the next balance sync.
        for column in (
            "name VARCHAR(100)",
            "current_price DOUBLE PRECISION",
            "profit_loss DOUBLE PRECISION",
        ):
            connection.execute(text(f"ALTER TABLE positions ADD COLUMN IF NOT EXISTS {column}"))
