"""FastAPI 單體應用程式入口（同時提供網頁、REST API 與 WebSocket 即時推播）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.deps import build_container
from app.api.routes_pages import router as pages_router
from app.api.routes_rest import router as rest_router
from app.api.routes_ws import router as ws_router
from app.config import Settings

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = build_container(settings)
        await container.db.connect()
        app.state.container = container
        try:
            yield
        finally:
            for code in list(container.room_manager.rooms.keys()):
                container.room_manager.close_room(code)
            await container.db.close()

    app = FastAPI(
        title="誰是臥底 × AI 玩家互動遊戲",
        version="0.1.0",
        lifespan=lifespan,
    )
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.include_router(pages_router)
    app.include_router(rest_router)
    app.include_router(ws_router)
    return app


app = create_app()
