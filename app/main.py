"""FastAPI 單體應用程式入口（同時提供網頁、REST API 與 WebSocket 即時推播）。"""

from __future__ import annotations

import asyncio
import logging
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
from app.core.room_manager import detect_lan_ip

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(settings: Settings | None = None, *, enable_auto_warmup: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = build_container(settings)
        await container.db.connect()
        app.state.container = container

        port = container.settings.app_port
        lan_ip = detect_lan_ip()
        print("\n" + "=" * 60)
        print("誰是臥底 × AI 伺服器已啟動！")
        print(f"  本機瀏覽器請開啟：http://127.0.0.1:{port}")
        print(f"  同區網手機請開啟：http://{lan_ip}:{port}")
        print("  （注意：Windows 瀏覽器不可直接連 0.0.0.0，請改用 127.0.0.1）")
        print("=" * 60 + "\n", flush=True)

        warmup_task: asyncio.Task | None = None
        if (
            enable_auto_warmup
            and container.settings.ollama_auto_warmup
            and container.settings.effective_llm_provider == "ollama"
        ):
            warmup_task = asyncio.create_task(container.llm_router.warmup_ollama())

        try:
            yield
        finally:
            if warmup_task is not None and not warmup_task.done():
                warmup_task.cancel()
            for code in list(container.room_manager.rooms.keys()):
                container.room_manager.close_room(code)
            if hasattr(container.llm_router, "aclose"):
                await container.llm_router.aclose()
            await container.db.close()

    app = FastAPI(
        title="誰是臥底 × AI 玩家互動遊戲",
        version="0.1.0",
        lifespan=lifespan,
    )
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def revalidate_scripts(request, call_next):
        # JS 模組彼此 import：瀏覽器若沿用舊的 ws-client.js、卻拿到新的 player.js，
        # 整頁會因為找不到新的 export 而壞掉。要求每次都用 ETag 向伺服器確認（沒變只回 304）。
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/static/") and path.endswith((".js", ".html")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.include_router(pages_router)
    app.include_router(rest_router)
    app.include_router(ws_router)
    return app


app = create_app()
