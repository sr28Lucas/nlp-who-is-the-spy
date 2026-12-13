"""多房間管理、QR Code 生成、Token 驗證與詞庫載入器。"""

from __future__ import annotations

import base64
import io
import json
import secrets
import socket
from pathlib import Path

import qrcode

from app.config import Settings, get_settings
from app.core.game_engine import GameEngine
from app.core.ws_manager import ConnectionManager
from app.models.database import Database
from app.models.schemas import ClientType, RoomConfig, WordPair

# 排除容易混淆的字元 (0, O, 1, I)
ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def detect_lan_ip() -> str:
    """嘗試偵測本機區網 IP（離線熱點備援時使用），失敗則退回 127.0.0.1。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        return ip or "127.0.0.1"
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def generate_qr_base64(url: str) -> str:
    """使用純本地 qrcode[pil] 生成 Base64 Data URL PNG，完全無需外網。"""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def load_word_bank(words_path: Path) -> list[WordPair]:
    if not words_path.exists():
        return []
    raw = json.loads(words_path.read_text(encoding="utf-8"))
    return [WordPair.model_validate(item) for item in raw]


class RoomManager:
    """集中管理所有活躍房間、詞庫與身份 Token 驗證。"""

    def __init__(
        self,
        settings: Settings | None = None,
        ws_manager: ConnectionManager | None = None,
        db: Database | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.ws_manager = ws_manager or ConnectionManager()
        self.db = db
        self.word_bank: list[WordPair] = load_word_bank(self.settings.resolved_words_path)
        self.rooms: dict[str, GameEngine] = {}
        self.room_public_urls: dict[str, str] = {}

    def resolve_public_base_url(self, override_url: str | None = None) -> str:
        if override_url and override_url.strip():
            return override_url.strip().rstrip("/")
        if self.settings.public_base_url.strip():
            return self.settings.public_base_url.strip().rstrip("/")
        lan_ip = detect_lan_ip()
        return f"http://{lan_ip}:{self.settings.app_port}"

    def _generate_room_code(self) -> str:
        for _ in range(100):
            code = "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(4))
            if code not in self.rooms:
                return code
        raise RuntimeError("無法產生不重複的房間碼")

    def build_join_url(self, room_code: str, base_url: str | None = None) -> str:
        resolved_base = self.resolve_public_base_url(
            base_url or self.room_public_urls.get(room_code)
        )
        return f"{resolved_base}/?room={room_code}"

    async def create_room(
        self,
        config: RoomConfig | None = None,
        public_base_url: str | None = None,
        *,
        headless: bool = False,
    ) -> tuple[GameEngine, str, str]:
        """建立新房間，回傳 (engine, join_url, qr_base64)。"""
        room_code = self._generate_room_code()
        host_token = secrets.token_urlsafe(24)
        projector_token = secrets.token_urlsafe(24)

        effective_config = config or RoomConfig(
            speak_timeout_sec=self.settings.default_speak_timeout_sec,
            vote_timeout_sec=self.settings.default_vote_timeout_sec,
            tie_speak_timeout_sec=self.settings.default_tie_speak_timeout_sec,
            guess_word_timeout_sec=self.settings.default_guess_word_timeout_sec,
            max_rounds=self.settings.default_max_rounds,
        )

        engine = GameEngine(
            room_code=room_code,
            host_token=host_token,
            projector_token=projector_token,
            config=effective_config,
            word_bank=self.word_bank,
            ws_manager=self.ws_manager,
            db=self.db,
            settings=self.settings,
            headless=headless,
        )
        self.rooms[room_code] = engine
        if public_base_url:
            self.room_public_urls[room_code] = public_base_url.strip().rstrip("/")

        if self.db:
            await self.db.save_room(
                room_code=room_code,
                host_token=host_token,
                projector_token=projector_token,
                config=effective_config,
            )

        join_url = self.build_join_url(room_code)
        qr_base64 = generate_qr_base64(join_url)
        return engine, join_url, qr_base64

    def update_room_public_url(self, room_code: str, public_base_url: str) -> tuple[str, str]:
        """供主控台在啟動 Cloudflare Tunnel 後即時更新 QR Code 網址。"""
        code = room_code.strip().upper()
        if code not in self.rooms:
            raise KeyError(f"找不到房間 {code}")
        self.room_public_urls[code] = public_base_url.strip().rstrip("/")
        join_url = self.build_join_url(code)
        return join_url, generate_qr_base64(join_url)

    def replace_global_public_url(self, new_base_url: str) -> list[tuple[str, str, str]]:
        """外網通道重連、網址改變時使用：換掉全域公開網址，並更新仍在用舊網址的房間。

        主持人在主控台手動指定的其他網址不會被覆蓋。
        回傳每個被更新房間的 (房間碼, 加入網址, QR Code)。
        """
        old = self.settings.public_base_url.strip().rstrip("/")
        new = new_base_url.strip().rstrip("/")
        self.settings.public_base_url = new
        updated: list[tuple[str, str, str]] = []
        for code in list(self.rooms):
            override = self.room_public_urls.get(code)
            if override is not None and override != old:
                continue
            join_url, qr = self.update_room_public_url(code, new)
            updated.append((code, join_url, qr))
        return updated

    def get_room(self, room_code: str) -> GameEngine | None:
        return self.rooms.get(room_code.strip().upper())

    def close_room(self, room_code: str) -> None:
        code = room_code.strip().upper()
        engine = self.rooms.pop(code, None)
        self.room_public_urls.pop(code, None)
        if engine is not None:
            engine.cleanup()

    def verify_token(
        self, room_code: str, client_type: ClientType, token: str
    ) -> str | None:
        """驗證連線 Token，回傳對應 client_id；無效則回傳 None。"""
        engine = self.get_room(room_code)
        if engine is None or not token:
            return None

        if client_type == ClientType.HOST:
            return "host" if secrets.compare_digest(token, engine.host_token) else None

        if client_type == ClientType.PROJECTOR:
            if secrets.compare_digest(token, engine.projector_token) or secrets.compare_digest(
                token, engine.host_token
            ):
                return "projector"
            return None

        if client_type == ClientType.PLAYER:
            for p in engine.players.values():
                if not p.is_ai and p.session_token and secrets.compare_digest(token, p.session_token):
                    return p.id
            return None

        if client_type == ClientType.SPECTATOR:
            for s in engine.spectators.values():
                if s.session_token and secrets.compare_digest(token, s.session_token):
                    return s.id
            return None

        return None
