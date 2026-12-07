"""WebSocket 連線池管理與角色權限隔離廣播器。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Protocol

from app.models.schemas import ClientType, WSEvent


class WebSocketLike(Protocol):
    """抽象 WebSocket 介面，便於單元測試使用 Fake WebSocket 注入。"""

    async def send_json(self, data: Any) -> None: ...


@dataclass
class ClientConnection:
    websocket: WebSocketLike
    client_type: ClientType
    client_id: str


class ConnectionManager:
    """管理所有房間的 WebSocket 連線，支援單播與依角色過濾的狀態同步。"""

    def __init__(self) -> None:
        self._rooms: dict[str, list[ClientConnection]] = {}

    def connect(
        self,
        room_code: str,
        websocket: WebSocketLike,
        client_type: ClientType,
        client_id: str,
    ) -> None:
        conns = self._rooms.setdefault(room_code, [])
        # 同一個 client_id 重連時取代舊連線物件（僅限 player / spectator）
        if client_type in (ClientType.PLAYER, ClientType.SPECTATOR):
            conns[:] = [
                c
                for c in conns
                if not (c.client_type == client_type and c.client_id == client_id)
            ]
        conns.append(
            ClientConnection(
                websocket=websocket,
                client_type=client_type,
                client_id=client_id,
            )
        )

    def disconnect(self, room_code: str, websocket: WebSocketLike) -> ClientConnection | None:
        conns = self._rooms.get(room_code)
        if not conns:
            return None
        removed: ClientConnection | None = None
        remaining: list[ClientConnection] = []
        for c in conns:
            if c.websocket is websocket:
                removed = c
            else:
                remaining.append(c)
        if remaining:
            self._rooms[room_code] = remaining
        else:
            self._rooms.pop(room_code, None)
        return removed

    def get_connections(self, room_code: str) -> list[ClientConnection]:
        return list(self._rooms.get(room_code, []))

    async def close_client(
        self,
        room_code: str,
        client_type: ClientType,
        client_id: str,
        *,
        code: int = 4003,
        reason: str = "",
    ) -> None:
        """主動移除並關閉指定客戶端的 WebSocket 連線（例如被主持人移出房間）。"""
        targets = [
            conn
            for conn in self.get_connections(room_code)
            if conn.client_type == client_type and conn.client_id == client_id
        ]
        for conn in targets:
            self.disconnect(room_code, conn.websocket)
            if hasattr(conn.websocket, "close"):
                with suppress(Exception):
                    await conn.websocket.close(code=code, reason=reason)

    async def send_to_client(self, room_code: str, client_id: str, event: WSEvent) -> None:
        payload = event.model_dump(mode="json")
        dead: list[WebSocketLike] = []
        for conn in self.get_connections(room_code):
            if conn.client_id != client_id:
                continue
            try:
                await conn.websocket.send_json(payload)
            except Exception:  # noqa: BLE001
                dead.append(conn.websocket)
        for ws in dead:
            self.disconnect(room_code, ws)

    async def broadcast(
        self,
        room_code: str,
        event: WSEvent,
        only_client_types: set[ClientType] | None = None,
        exclude_client_types: set[ClientType] | None = None,
    ) -> None:
        payload = event.model_dump(mode="json")
        dead: list[WebSocketLike] = []
        for conn in self.get_connections(room_code):
            if only_client_types and conn.client_type not in only_client_types:
                continue
            if exclude_client_types and conn.client_type in exclude_client_types:
                continue
            try:
                await conn.websocket.send_json(payload)
            except Exception:  # noqa: BLE001
                dead.append(conn.websocket)
        for ws in dead:
            self.disconnect(room_code, ws)

    async def broadcast_state_snapshots(
        self,
        room_code: str,
        snapshot_builder: Callable[[ClientType, str], dict[str, Any]],
    ) -> None:
        """為每位連線者個別產生依角色過濾後的 FULL_STATE_SYNC 快照。"""
        dead: list[WebSocketLike] = []
        for conn in self.get_connections(room_code):
            snapshot = snapshot_builder(conn.client_type, conn.client_id)
            event = WSEvent(type="FULL_STATE_SYNC", payload=snapshot)
            try:
                await conn.websocket.send_json(event.model_dump(mode="json"))
            except Exception:  # noqa: BLE001
                dead.append(conn.websocket)
        for ws in dead:
            self.disconnect(room_code, ws)
