"""REST API 端點：建房、加入、詞庫／模型清單、對外網址重繪 QR 與賽後分析查詢。"""

from __future__ import annotations

import ipaddress
import json
import secrets
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.ai.llm_provider import AVAILABLE_MODELS, OllamaProvider
from app.api.deps import AppContainer, ContainerDep
from app.core.game_engine import SHARED_NICKNAME_POOL, GameEngineError
from app.core.room_manager import detect_lan_ip, generate_qr_base64
from app.models.schemas import ClientType, GamePhase, RoomConfig, WSEvent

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


class WarmupRequest(BaseModel):
    model: str | None = None


def _is_non_local_ip(raw_ip: str) -> bool:
    candidate = raw_ip.split(",")[0].strip()
    if not candidate:
        return False
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1 : candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return True
    return not (addr.is_loopback or addr.is_private or addr.is_link_local)


def _require_local_or_host(
    request: Request,
    container: AppContainer,
    room_code: str | None = None,
    token: str | None = None,
) -> None:
    """本機／區網直接放行；若經公開反向代理進入，則必須提供任一活躍房間之 Host Token。"""
    forwarded_values = (
        request.headers.get("cf-connecting-ip"),
        request.headers.get("x-forwarded-for"),
        request.headers.get("x-real-ip"),
    )
    is_public_proxied = any(val and _is_non_local_ip(val) for val in forwarded_values)
    if not is_public_proxied:
        return

    auth_token = (
        token
        or request.headers.get("x-host-token")
        or request.query_params.get("token")
        or ""
    )
    if not auth_token:
        raise HTTPException(
            status_code=403,
            detail="透過公開網路存取此管理端點需要有效的主持人權限 Token",
        )

    if room_code:
        if container.room_manager.verify_token(room_code, ClientType.HOST, auth_token) == "host":
            return
    else:
        for code in container.room_manager.rooms:
            if container.room_manager.verify_token(code, ClientType.HOST, auth_token) == "host":
                return

    raise HTTPException(
        status_code=403,
        detail="透過公開網路存取此管理端點需要有效的主持人權限 Token",
    )


async def _get_ollama_health(container: AppContainer) -> dict[str, Any]:
    if hasattr(container.llm_router, "get_ollama_health"):
        return await container.llm_router.get_ollama_health()
    ollama_provider = OllamaProvider(
        base_url=container.settings.ollama_base_url,
        default_model=container.settings.ollama_model,
        num_ctx=container.settings.ollama_num_ctx,
        keep_alive=container.settings.ollama_keep_alive,
    )
    return await ollama_provider.check_health()


@router.get("/health")
async def health_check(container: ContainerDep) -> dict[str, Any]:
    """系統健康檢查與模型暖機狀態（亦可供自動化測試腳本呼叫）。"""
    ollama_info = await _get_ollama_health(container)
    port = container.settings.app_port
    lan_ip = detect_lan_ip()
    return {
        "status": "ok",
        "local_url": f"http://127.0.0.1:{port}",
        "lan_url": f"http://{lan_ip}:{port}",
        "active_rooms": len(container.room_manager.rooms),
        "offline_mode": container.settings.offline_mode,
        "effective_llm_provider": container.settings.effective_llm_provider,
        "ollama": ollama_info,
        "warmup": container.llm_router.warmup_status,
    }


@router.post("/llm/warmup")
async def warmup_llm(
    payload: WarmupRequest,
    request: Request,
    container: ContainerDep,
    x_host_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    """主動預熱 Ollama 本地模型至 VRAM，避免開局首輪超時。"""
    _require_local_or_host(request, container, token=x_host_token or token)
    return await container.llm_router.warmup_ollama(model_override=payload.model)


@router.get("/nicknames/random")
async def get_random_nickname(
    container: ContainerDep,
    room: str = Query(default=""),
) -> dict[str, Any]:
    """從與 AI 相同風格的台灣大學生暱稱池中抽取預設暱稱（盡量避開房內已用暱稱）。"""
    used: set[str] = set()
    if room.strip():
        engine = container.room_manager.get_room(room.strip())
        if engine is not None:
            used = {p.nickname for p in engine.players.values()} | {
                s.nickname for s in engine.spectators.values()
            }
    candidates = [n for n in SHARED_NICKNAME_POOL if n not in used] or list(SHARED_NICKNAME_POOL)
    chosen = secrets.choice(candidates)
    return {"nickname": chosen, "pool_size": len(SHARED_NICKNAME_POOL)}


@router.get("/history")
async def list_game_history(
    request: Request,
    container: ContainerDep,
    limit: int = Query(default=30, ge=1, le=200),
    x_host_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    """列出已歸檔的歷史對局紀錄（供事後分析與報告匯出）。"""
    _require_local_or_host(request, container, token=x_host_token or token)
    archives = await container.db.list_game_archives(limit=limit)
    return {"archives": archives}


@router.get("/history/{archive_id}")
async def get_game_history_detail(
    archive_id: str,
    request: Request,
    container: ContainerDep,
    x_host_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    _require_local_or_host(request, container, token=x_host_token or token)
    archive = await container.db.get_game_archive(archive_id)
    if archive is None:
        raise HTTPException(status_code=404, detail="找不到此歷史對局紀錄")
    return archive


@router.get("/words")
async def list_words_and_models(
    container: ContainerDep,
) -> dict[str, Any]:
    # 動態查詢本機 Ollama 已安裝模型，避免選單列出未下載的模型導致呼叫失敗
    health = await _get_ollama_health(container)
    installed_ollama = [m for m in health.get("models", []) if m]
    if installed_ollama:
        ollama_options = [
            {
                "id": name,
                "label": f"Ollama · {name}"
                + ("（本地預設）" if name == container.settings.ollama_model else "（本機已裝）"),
            }
            for name in installed_ollama
        ]
    else:
        ollama_options = [
            {
                "id": container.settings.ollama_model,
                "label": f"Ollama · {container.settings.ollama_model}（本地預設）",
            }
        ]

    models_payload = {
        "ollama": ollama_options,
        "gemini": AVAILABLE_MODELS["gemini"],
    }
    return {
        "words": [w.model_dump(mode="json") for w in container.room_manager.word_bank],
        "models": models_payload,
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
    # 若 .env 未指定 PUBLIC_BASE_URL 且前端沒填，但主持人是從外部網域開啟，優先沿用該網域（排除 0.0.0.0）
    inferred_base = payload.public_base_url
    if not inferred_base and not container.settings.public_base_url.strip():
        req_base = str(request.base_url).rstrip("/")
        if (
            "localhost" not in req_base
            and "127.0.0.1" not in req_base
            and "0.0.0.0" not in req_base
        ):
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
    if desired_role == "player":
        resumed = await engine.resume_disconnected_human(payload.nickname)
        if resumed is not None:
            return {
                "room_code": engine.room_code,
                "role": "player",
                "player_id": resumed.id,
                "nickname": resumed.nickname,
                "session_token": resumed.session_token,
                "redirect_url": f"/room/{engine.room_code}/player",
                "resumed": True,
            }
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


@router.post("/launcher/public-url")
async def launcher_replace_public_url(
    payload: UpdatePublicUrlRequest,
    container: ContainerDep,
    x_launcher_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """只給一鍵啟動器用：外網通道重連後換新網址，並即時更新主控台與投影幕的 QR Code。"""
    expected = container.settings.launcher_token
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    if not x_launcher_token or not secrets.compare_digest(x_launcher_token, expected):
        raise HTTPException(status_code=403, detail="啟動器 Token 不正確")
    updated = container.room_manager.replace_global_public_url(payload.public_base_url)
    for code, join_url, qr_b64 in updated:
        await container.ws_manager.broadcast(
            code,
            WSEvent(type="QR_UPDATED", payload={"join_url": join_url, "qr_base64": qr_b64}),
            only_client_types={ClientType.HOST, ClientType.PROJECTOR},
        )
    return {"public_base_url": container.settings.public_base_url, "rooms_updated": len(updated)}


@router.get("/rooms/{room_code}/qr")
async def get_room_qr(
    room_code: str,
    container: ContainerDep,
) -> dict[str, Any]:
    engine = container.room_manager.get_room(room_code)
    if engine is None:
        raise HTTPException(status_code=404, detail="找不到此房間")
    join_url = container.room_manager.build_join_url(engine.room_code)
    return {
        "room_code": engine.room_code,
        "join_url": join_url,
        "qr_base64": generate_qr_base64(join_url),
    }


@router.get("/rooms/{room_code}/export")
async def export_room_data(
    room_code: str,
    container: ContainerDep,
    x_host_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> Response:
    """一鍵下載本局完整 JSON 原始資料（含發言、投票、AI 思考鏈、雙模式探測分、圖靈統計）。"""
    engine = container.room_manager.get_room(room_code)
    if engine is None:
        raise HTTPException(status_code=404, detail="找不到此房間")
    auth_token = x_host_token or token or ""
    is_host = container.room_manager.verify_token(room_code, ClientType.HOST, auth_token) == "host"
    if engine.phase != GamePhase.ANALYSIS_REVEAL and not is_host:
        raise HTTPException(status_code=403, detail="需要主持人權限或待賽後揭曉後方可匯出")

    payload = engine.build_reveal_payload()
    filename = f"{payload.get('archive_id') or engine.room_code}.json"
    content = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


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
