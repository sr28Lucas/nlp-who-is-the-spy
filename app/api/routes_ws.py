"""WebSocket 即時雙向通訊路由（支援角色認證、自動快照同步與主控台救場指令）。"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.api.deps import AppContainer
from app.core.game_engine import GameEngine, GameEngineError
from app.models.schemas import ClientType, GamePhase, HostActionType, RoomConfig, WSEvent

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ws"])


async def _send_error(websocket: WebSocket, message: str) -> None:
    await websocket.send_json(
        WSEvent(type="ERROR", payload={"message": message}).model_dump(mode="json")
    )


async def _handle_host_action(
    engine: GameEngine,
    payload: dict[str, Any],
) -> None:
    raw_action = str(payload.get("action") or "").upper()
    try:
        action = HostActionType(raw_action)
    except ValueError as exc:
        raise GameEngineError(f"不支援的主控台指令：{raw_action}") from exc

    if action == HostActionType.START:
        await engine.start_game()
    elif action == HostActionType.KICK_PLAYER:
        target_id = str(payload.get("target_id") or "")
        await engine.kick_player(target_id)
    elif action == HostActionType.SKIP_SPEAKER:
        await engine.skip_current_speaker()
    elif action == HostActionType.RETRY_AI:
        await engine.retry_current_ai_speech()
    elif action == HostActionType.FORCE_VOTE:
        await engine.tally_votes()
    elif action == HostActionType.ADVANCE_PHASE:
        await engine.proceed_after_round_result()
    elif action == HostActionType.FAIL_GUESS_WORD:
        await engine.fail_guess_word()
    elif action == HostActionType.START_GUESS_AI:
        await engine.start_post_game_guess_ai()
    elif action == HostActionType.REVEAL:
        await engine.reveal_analysis()
    elif action == HostActionType.RESTART:
        await engine.restart_to_lobby()


@router.websocket("/ws/{room_code}")
async def websocket_endpoint(
    websocket: WebSocket,
    room_code: str,
    token: str = Query(default=""),
    client_type: str = Query(default="player"),
) -> None:
    container: AppContainer = websocket.app.state.container
    code = room_code.strip().upper()

    # 先 accept 再用自訂代碼關閉：握手前就關的話瀏覽器只會看到 HTTP 403（close code 1006），
    # 前端分不出「房間不存在」和「暫時斷線」，會一直重連。
    async def reject(close_code: int, reason: str) -> None:
        await websocket.accept()
        await websocket.close(code=close_code, reason=reason)

    try:
        parsed_type = ClientType(client_type.lower())
    except ValueError:
        await reject(4000, "連線參數錯誤")
        return

    engine = container.room_manager.get_room(code)
    if engine is None:
        await reject(4004, "這個房間已經不存在，請回首頁重新加入")
        return

    client_id = container.room_manager.verify_token(code, parsed_type, token)
    if client_id is None:
        await reject(4003, "身分驗證失敗，請回首頁重新加入")
        return

    await websocket.accept()
    container.ws_manager.connect(code, websocket, parsed_type, client_id)
    engine.set_connection_status(parsed_type, client_id, True)

    # 連線／重連立即下發依角色過濾後的 FULL_STATE_SYNC 快照
    snapshot = engine.build_state_snapshot(parsed_type, client_id)
    await websocket.send_json(
        WSEvent(type="FULL_STATE_SYNC", payload=snapshot).model_dump(mode="json")
    )
    # 通知房間內其他端更新連線狀態
    await container.ws_manager.broadcast_state_snapshots(code, engine.build_state_snapshot)

    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                raw_msg = json.loads(raw_text)
            except json.JSONDecodeError:
                await _send_error(websocket, "無效的 JSON 格式")
                continue
            if not isinstance(raw_msg, dict):
                await _send_error(websocket, "無效的訊息格式")
                continue

            msg_type = str(raw_msg.get("type") or "").upper()
            payload = raw_msg.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}

            try:
                if msg_type == "PING":
                    await websocket.send_json({"type": "PONG", "payload": {}})

                elif msg_type == "TYPING":
                    if (
                        parsed_type == ClientType.PLAYER
                        and engine.phase in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING)
                        and engine.current_speaker_id == client_id
                    ):
                        speaker = engine.players.get(client_id)
                        if speaker is not None:
                            await container.ws_manager.broadcast(
                                code,
                                WSEvent(
                                    type="PLAYER_TYPING",
                                    payload={
                                        "player_id": client_id,
                                        "nickname": speaker.nickname,
                                    },
                                ),
                            )

                elif msg_type == "SET_AVATAR":
                    if parsed_type != ClientType.PLAYER:
                        raise GameEngineError("僅玩家可以選角色")
                    avatar = payload.get("avatar")
                    await engine.set_avatar_preference(
                        client_id, str(avatar) if avatar else None
                    )

                elif msg_type == "SUBMIT_SPEECH":
                    if parsed_type != ClientType.PLAYER:
                        raise GameEngineError("僅玩家可以送出發言")
                    content = str(payload.get("content") or "")
                    await engine.submit_speech(client_id, content)

                elif msg_type == "SUBMIT_VOTE":
                    if parsed_type != ClientType.PLAYER:
                        raise GameEngineError("僅玩家可以投票")
                    target_id = str(payload.get("target_id") or "")
                    await engine.submit_vote(client_id, target_id)

                elif msg_type == "SUBMIT_GUESS_WORD":
                    if parsed_type != ClientType.PLAYER:
                        raise GameEngineError("僅玩家可以送出翻盤猜詞")
                    guess = str(payload.get("guess") or "")
                    await engine.submit_guess_word(client_id, guess)

                elif msg_type == "SUBMIT_AI_GUESS":
                    if parsed_type not in (ClientType.PLAYER, ClientType.SPECTATOR):
                        raise GameEngineError("僅玩家或觀眾可以投票猜 AI")
                    raw_ids = payload.get("suspected_ai_ids") or []
                    suspected_ids = [str(x) for x in raw_ids] if isinstance(raw_ids, list) else []
                    is_final = bool(payload.get("is_final", True))
                    await engine.submit_ai_guess(
                        client_id, parsed_type, suspected_ids, is_final=is_final
                    )

                elif msg_type == "HOST_UPDATE_CONFIG":
                    if parsed_type != ClientType.HOST:
                        raise GameEngineError("僅主持人可以修改設定")
                    public_url = payload.pop("public_base_url", None)
                    if isinstance(public_url, str) and public_url.strip():
                        join_url, qr_b64 = container.room_manager.update_room_public_url(
                            code, public_url.strip()
                        )
                        await container.ws_manager.broadcast(
                            code,
                            WSEvent(
                                type="QR_UPDATED",
                                payload={"join_url": join_url, "qr_base64": qr_b64},
                            ),
                            only_client_types={ClientType.HOST, ClientType.PROJECTOR},
                        )
                    if payload:
                        merged = engine.config.model_dump()
                        merged.update(payload)
                        new_cfg = RoomConfig.model_validate(merged)
                        await engine.update_config(new_cfg)

                elif msg_type == "HOST_ACTION":
                    if parsed_type != ClientType.HOST:
                        raise GameEngineError("僅主持人可以執行主控台指令")
                    await _handle_host_action(engine, payload)

                else:
                    await _send_error(websocket, f"未知的事件類型：{msg_type}")

            except (GameEngineError, ValidationError) as exc:
                await _send_error(websocket, str(exc))
            except Exception as exc:
                logger.exception("WebSocket 處理訊息失敗")
                await _send_error(websocket, f"系統處理失敗：{exc}")

    except WebSocketDisconnect:
        pass
    finally:
        removed = container.ws_manager.disconnect(code, websocket)
        if removed is not None:
            engine.set_connection_status(parsed_type, client_id, False)
            await container.ws_manager.broadcast_state_snapshots(code, engine.build_state_snapshot)
