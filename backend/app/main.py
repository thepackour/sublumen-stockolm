from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.container import container

from app.api.v1.stock import router as stock_router
from app.api.v1.technical_analysis import router as technical_analysis_router
from app.api.v1.chat import router as chat_router
from app.api.v1.auth import router as auth_router
from app.api.v1.devices import router as devices_router
from app.api.v1.strategy_configs import router as strategy_configs_router
from app.api.v1.strategy_ideas import router as strategy_ideas_router
from app.api.v1.signals import router as signals_router
from app.api.v1.trading import router as trading_router
from app.api.v1.hub import router as hub_router
from app.api.v1.orders import router as orders_router
from app.api.v1.reports import router as reports_router
from app.api.v1.analyses import router as analyses_router
from app.api.v1.public import page_router as public_page_router
from app.api.v1.public import router as public_router
from app.core.config import settings
from app.core.database import SessionLocal, init_db
from app.services.auth_service import ensure_admin_user

from app.core.handlers import register_exception_handlers


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Scheduled jobs run in the separate worker process (app/worker.py).
    init_db()
    with SessionLocal() as db:
        ensure_admin_user(db)
    container.initialize()
    try:
        yield
    finally:
        container.shutdown()

app = FastAPI(title="Sublumen Stockolm API", lifespan=lifespan)

register_exception_handlers(app)

if settings.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


app.include_router(stock_router)
app.include_router(technical_analysis_router)
app.include_router(chat_router)
app.include_router(auth_router)
app.include_router(devices_router)
app.include_router(strategy_configs_router)
app.include_router(strategy_ideas_router)
app.include_router(signals_router)
app.include_router(trading_router)
app.include_router(orders_router)
app.include_router(hub_router)
app.include_router(reports_router)
app.include_router(analyses_router)
app.include_router(public_router)
app.include_router(public_page_router)
