"""Jinja2 HTML 頁面路由（入口頁、玩家端、觀眾端、主控台、投影大螢幕）。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.api.deps import AppContainer, ContainerDep

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["pages"])


def _base_context(request: Request, container: AppContainer, **extra: object) -> dict[str, object]:
    return {
        "request": request,
        "offline_mode": container.settings.offline_mode,
        **extra,
    }


@router.get("/", response_class=HTMLResponse)
async def index_page(
    request: Request,
    container: ContainerDep,
    room: str = Query(default=""),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "index.html",
        _base_context(request, container, prefill_room=room.strip().upper()),
    )


@router.get("/room/{room_code}/player", response_class=HTMLResponse)
async def player_page(
    request: Request,
    room_code: str,
    container: ContainerDep,
) -> HTMLResponse:
    code = room_code.strip().upper()
    if container.room_manager.get_room(code) is None:
        raise HTTPException(status_code=404, detail="房間不存在或已關閉")
    return templates.TemplateResponse(
        request,
        "player.html",
        _base_context(request, container, room_code=code),
    )


@router.get("/room/{room_code}/spectator", response_class=HTMLResponse)
async def spectator_page(
    request: Request,
    room_code: str,
    container: ContainerDep,
) -> HTMLResponse:
    code = room_code.strip().upper()
    if container.room_manager.get_room(code) is None:
        raise HTTPException(status_code=404, detail="房間不存在或已關閉")
    return templates.TemplateResponse(
        request,
        "spectator.html",
        _base_context(request, container, room_code=code),
    )


@router.get("/room/{room_code}/host", response_class=HTMLResponse)
async def host_page(
    request: Request,
    room_code: str,
    container: ContainerDep,
    token: str = Query(default=""),
) -> HTMLResponse:
    code = room_code.strip().upper()
    if container.room_manager.get_room(code) is None:
        raise HTTPException(status_code=404, detail="房間不存在或已關閉")
    return templates.TemplateResponse(
        request,
        "host.html",
        _base_context(request, container, room_code=code, initial_token=token),
    )


@router.get("/room/{room_code}/projector", response_class=HTMLResponse)
async def projector_page(
    request: Request,
    room_code: str,
    container: ContainerDep,
    token: str = Query(default=""),
) -> HTMLResponse:
    code = room_code.strip().upper()
    if container.room_manager.get_room(code) is None:
        raise HTTPException(status_code=404, detail="房間不存在或已關閉")
    return templates.TemplateResponse(
        request,
        "projector.html",
        _base_context(request, container, room_code=code, initial_token=token),
    )
