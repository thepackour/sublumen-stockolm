from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.schemas import Base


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
        for column in (
            "auto_halted_at TIMESTAMP WITH TIME ZONE",
            "auto_halt_reason TEXT",
        ):
            connection.execute(text(f"ALTER TABLE risk_limits ADD COLUMN IF NOT EXISTS {column}"))
