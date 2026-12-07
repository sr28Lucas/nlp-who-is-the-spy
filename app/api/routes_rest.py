"""REST API 端點：建房、加入、詞庫／模型清單、對外網址重繪 QR 與賽後分析查詢。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.ai.llm_provider import AVAILABLE_MODELS
from app.api.deps import ContainerDep
from app.core.game_engine import GameEngineError
from app.models.schemas import ClientType, GamePhase, RoomConfig

router = APIRouter(prefix="/api", tags=["api"])


class CreateRoomRequest(BaseModel):
    config: RoomConfig | None = None
    public_base_url: str | None = None


class JoinRoomRequest(BaseModel):
    nickname: str = Field(min_length=1, max_length=16)
    role: Literal["player", "spectator"] = "player"
    auto_fallback_spectator: bool = False


class UpdatePublicUrlRequest(BaseModel):
    public_base_url: str = Field(min_length=1)


@router.get("/words")
async def list_words_and_models(
    container: ContainerDep,
) -> dict[str, Any]:
    return {
        "words": [w.model_dump(mode="json") for w in container.room_manager.word_bank],
        "models": AVAILABLE_MODELS,
        "defaults": {
            "offline_mode": container.settings.offline_mode,
            "llm_provider": container.settings.effective_llm_provider,
            "llm_model": (
                container.settings.gemini_model
                if container.settings.effective_llm_provider == "gemini"
                else container.settings.ollama_model
            ),
            "analyzer_provider": container.settings.effective_analyzer_provider,
            "analyzer_model": (
                container.settings.gemini_analyzer_model
                if container.settings.effective_analyzer_provider == "gemini"
                else container.settings.ollama_analyzer_model
            ),
        },
    }


@router.post("/rooms")
async def create_room(
    payload: CreateRoomRequest,
    request: Request,
    container: ContainerDep,
) -> dict[str, Any]:
    # 若 .env 未指定 PUBLIC_BASE_URL 且前端沒填，但主持人是從隧道網域開啟，優先沿用該網域
    inferred_base = payload.public_base_url
    if not inferred_base and not container.settings.public_base_url.strip():
        req_base = str(request.base_url).rstrip("/")
        if "localhost" not in req_base and "127.0.0.1" not in req_base:
            inferred_base = req_base

    engine, join_url, qr_base64 = await container.room_manager.create_room(
        config=payload.config,
        public_base_url=inferred_base,
    )
    container.ai_agent.attach_to_engine(engine)

    return {
        "room_code": engine.room_code,
        "host_token": engine.host_token,
        "projector_token": engine.projector_token,
        "join_url": join_url,
        "qr_base64": qr_base64,
        "host_url": f"/room/{engine.room_code}/host?token={engine.host_token}",
        "projector_url": f"/room/{engine.room_code}/projector?token={engine.projector_token}",
    }


@router.get("/rooms/{room_code}/info")
async def get_room_public_info(
    room_code: str,
    container: ContainerDep,
) -> dict[str, Any]:
    engine = container.room_manager.get_room(room_code)
    if engine is None:
        raise HTTPException(status_code=404, detail="找不到此房間，請確認 4 碼房間碼是否正確")

    return {
        "room_code": engine.room_code,
        "phase": engine.phase.value,
        "total_players": engine.config.total_players,
        "human_count": len(engine.human_players),
        "max_human_slots": engine.max_human_slots,
        "player_slots_full": len(engine.human_players) >= engine.max_human_slots,
        "spectator_count": len(engine.spectators),
        "join_url": container.room_manager.build_join_url(engine.room_code),
    }


@router.post("/rooms/{room_code}/join")
async def join_room(
    room_code: str,
    payload: JoinRoomRequest,
    container: ContainerDep,
) -> dict[str, Any]:
    engine = container.room_manager.get_room(room_code)
    if engine is None:
        raise HTTPException(status_code=404, detail="找不到此房間，請確認房間碼")

    desired_role = payload.role
    if desired_role == "player" and (
        engine.phase != GamePhase.LOBBY or len(engine.human_players) >= engine.max_human_slots
    ):
        if payload.auto_fallback_spectator:
            desired_role = "spectator"
        else:
            reason = (
                "遊戲已經開始，請改以觀眾身分加入"
                if engine.phase != GamePhase.LOBBY
                else "玩家名額已滿，請改以觀眾身分加入"
            )
            raise HTTPException(status_code=409, detail=reason)

    try:
        if desired_role == "player":
            player = await engine.add_human_player(payload.nickname)
            return {
                "room_code": engine.room_code,
                "role": "player",
                "player_id": player.id,
                "nickname": player.nickname,
                "session_token": player.session_token,
                "redirect_url": f"/room/{engine.room_code}/player",
            }
        spec = await engine.add_spectator(payload.nickname)
        return {
            "room_code": engine.room_code,
            "role": "spectator",
            "player_id": spec.id,
            "nickname": spec.nickname,
            "session_token": spec.session_token,
            "redirect_url": f"/room/{engine.room_code}/spectator",
        }
    except GameEngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/rooms/{room_code}/public-url")
async def update_room_public_url(
    room_code: str,
    payload: UpdatePublicUrlRequest,
    container: ContainerDep,
    x_host_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    auth_token = x_host_token or token or ""
    if container.room_manager.verify_token(room_code, ClientType.HOST, auth_token) != "host":
        raise HTTPException(status_code=403, detail="需要有效的主持人權限 Token")
    try:
        join_url, qr_base64 = container.room_manager.update_room_public_url(
            room_code, payload.public_base_url
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="找不到此房間") from exc
    return {"room_code": room_code.upper(), "join_url": join_url, "qr_base64": qr_base64}


@router.get("/rooms/{room_code}/qr")
async def get_room_qr(
    room_code: str,
    container: ContainerDep,
) -> dict[str, Any]:
    engine = container.room_manager.get_room(room_code)
    if engine is None:
        raise HTTPException(status_code=404, detail="找不到此房間")
    join_url = container.room_manager.build_join_url(engine.room_code)
    from app.core.room_manager import generate_qr_base64

    return {
        "room_code": engine.room_code,
        "join_url": join_url,
        "qr_base64": generate_qr_base64(join_url),
    }


@router.get("/rooms/{room_code}/analysis")
async def get_room_analysis(
    room_code: str,
    container: ContainerDep,
    x_host_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    engine = container.room_manager.get_room(room_code)
    if engine is None:
        raise HTTPException(status_code=404, detail="找不到此房間")

    auth_token = x_host_token or token or ""
    is_host = container.room_manager.verify_token(room_code, ClientType.HOST, auth_token) == "host"
    if engine.phase != GamePhase.ANALYSIS_REVEAL and not is_host:
        raise HTTPException(status_code=403, detail="賽局尚未揭曉，無法檢視敏感分析資料")

    return engine.build_reveal_payload()
