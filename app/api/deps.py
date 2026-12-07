"""FastAPI 共用應用程式容器（管理 DB、RoomManager、ConnectionManager、AIPlayerAgent）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from app.ai.agent import AIPlayerAgent
from app.ai.llm_provider import LLMRouter
from app.config import Settings, get_settings
from app.core.room_manager import RoomManager
from app.core.ws_manager import ConnectionManager
from app.models.database import Database


@dataclass
class AppContainer:
    settings: Settings
    db: Database
    ws_manager: ConnectionManager
    room_manager: RoomManager
    llm_router: LLMRouter
    ai_agent: AIPlayerAgent


def build_container(settings: Settings | None = None) -> AppContainer:
    cfg = settings or get_settings()
    db = Database(cfg.resolved_database_path)
    ws_manager = ConnectionManager()
    room_manager = RoomManager(settings=cfg, ws_manager=ws_manager, db=db)
    llm_router = LLMRouter(settings=cfg)
    ai_agent = AIPlayerAgent(llm_router=llm_router, settings=cfg)
    return AppContainer(
        settings=cfg,
        db=db,
        ws_manager=ws_manager,
        room_manager=room_manager,
        llm_router=llm_router,
        ai_agent=ai_agent,
    )


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


ContainerDep = Annotated[AppContainer, Depends(get_container)]
