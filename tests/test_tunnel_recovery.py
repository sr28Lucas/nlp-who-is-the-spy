"""外網通道重連：啟動器看門狗、伺服器換網址更新 QR Code、玩家用暱稱接回座位。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models.schemas import ClientType, GamePhase

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_launcher():
    spec = importlib.util.spec_from_file_location(
        "start_demo_under_test", PROJECT_ROOT / "scripts" / "start_demo.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _FakeProc:
    def __init__(self, alive: bool = True) -> None:
        self.alive = alive

    def poll(self):
        return None if self.alive else 1

    def terminate(self) -> None:
        self.alive = False

    def wait(self, timeout=None) -> int:
        return 1

    def kill(self) -> None:
        self.alive = False


def _make_client(tmp_path: Path, **extra) -> TestClient:
    settings = Settings(
        database_path=str(tmp_path / "tunnel_test.db"),
        offline_mode=True,
        public_base_url="https://old.lhr.life",
        **extra,
    )
    return TestClient(create_app(settings=settings, enable_auto_warmup=False))


# ---------------------------------------------------------------------------
# 啟動器看門狗
# ---------------------------------------------------------------------------


def test_supervisor_restarts_dead_tunnel_and_notifies_new_url() -> None:
    launcher = _load_launcher()
    new_proc = _FakeProc()
    started: list[int] = []
    notified: list[str] = []

    def start_fn():
        started.append(1)
        return new_proc, "https://new.lhr.life"

    sup = launcher.TunnelSupervisor(
        start_fn,
        _FakeProc(alive=False),  # 通道程序已經結束
        "https://old.lhr.life",
        notify_fn=lambda url: notified.append(url) or True,
        health_fn=lambda url: True,
    )
    assert sup.check_once() is True
    assert started == [1]
    assert notified == ["https://new.lhr.life"]
    assert sup.url == "https://new.lhr.life"
    assert sup.proc is new_proc


def test_supervisor_tolerates_short_outage_then_reconnects() -> None:
    launcher = _load_launcher()
    health = {"ok": False}
    started: list[int] = []

    def start_fn():
        started.append(1)
        return _FakeProc(), "https://new.lhr.life"

    sup = launcher.TunnelSupervisor(
        start_fn,
        _FakeProc(alive=True),  # 程序還在，但外網打不通
        "https://old.lhr.life",
        notify_fn=lambda url: True,
        health_fn=lambda url: health["ok"],
        max_failures=3,
    )
    assert sup.check_once() is False
    assert sup.check_once() is False
    assert started == []  # 前兩次失敗先容忍
    assert sup.check_once() is True  # 第三次才重連
    assert started == [1]

    health["ok"] = True
    assert sup.check_once() is False
    assert sup.failures == 0


def test_supervisor_keeps_trying_when_reconnect_fails() -> None:
    launcher = _load_launcher()
    sup = launcher.TunnelSupervisor(
        lambda: (None, ""),
        _FakeProc(alive=False),
        "https://old.lhr.life",
        notify_fn=lambda url: True,
        health_fn=lambda url: True,
    )
    assert sup.check_once() is False
    assert sup.url == "https://old.lhr.life"  # 失敗時不改網址，下次再試


# ---------------------------------------------------------------------------
# 伺服器：啟動器換網址
# ---------------------------------------------------------------------------


def test_launcher_endpoint_is_disabled_without_token(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        resp = client.post(
            "/api/launcher/public-url",
            json={"public_base_url": "https://new.lhr.life"},
            headers={"X-Launcher-Token": "anything"},
        )
        assert resp.status_code == 404


def test_launcher_endpoint_updates_rooms_and_keeps_manual_override(tmp_path: Path) -> None:
    with _make_client(tmp_path, launcher_token="secret-token") as client:
        room_a = client.post("/api/rooms", json={}).json()
        room_b = client.post("/api/rooms", json={}).json()
        assert room_a["join_url"].startswith("https://old.lhr.life/")

        # 主持人在房間 B 手動指定了別的網址，換網址時不能被蓋掉
        manual = client.post(
            f"/api/rooms/{room_b['room_code']}/public-url",
            json={"public_base_url": "http://192.168.0.5:8000"},
            headers={"X-Host-Token": room_b["host_token"]},
        )
        assert manual.status_code == 200

        wrong = client.post(
            "/api/launcher/public-url",
            json={"public_base_url": "https://new.lhr.life"},
            headers={"X-Launcher-Token": "wrong"},
        )
        assert wrong.status_code == 403

        ok = client.post(
            "/api/launcher/public-url",
            json={"public_base_url": "https://new.lhr.life/"},
            headers={"X-Launcher-Token": "secret-token"},
        )
        assert ok.status_code == 200
        assert ok.json()["rooms_updated"] == 1

        qr_a = client.get(f"/api/rooms/{room_a['room_code']}/qr").json()
        qr_b = client.get(f"/api/rooms/{room_b['room_code']}/qr").json()
        assert qr_a["join_url"] == f"https://new.lhr.life/?room={room_a['room_code']}"
        assert qr_b["join_url"].startswith("http://192.168.0.5:8000/")

        # 換網址之後新開的房間也用新網址
        room_c = client.post("/api/rooms", json={}).json()
        assert room_c["join_url"].startswith("https://new.lhr.life/")


# ---------------------------------------------------------------------------
# 玩家用原本的暱稱接回座位
# ---------------------------------------------------------------------------


def test_disconnected_player_resumes_seat_by_nickname_mid_game(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        room = client.post("/api/rooms", json={}).json()
        code = room["room_code"]
        first = client.post(
            f"/api/rooms/{code}/join", json={"nickname": "小明", "role": "player"}
        ).json()
        engine = client.app.state.container.room_manager.get_room(code)

        # 模擬遊戲已開始、小明的手機因為舊網址失效而斷線
        engine.phase = GamePhase.SPEAKING
        engine.set_connection_status(ClientType.PLAYER, first["player_id"], False)

        again = client.post(f"/api/rooms/{code}/join", json={"nickname": "小明", "role": "player"})
        assert again.status_code == 200
        data = again.json()
        assert data["resumed"] is True
        assert data["player_id"] == first["player_id"]
        assert data["session_token"] == first["session_token"]

        # 別的暱稱在遊戲中仍然不能當玩家加入
        other = client.post(f"/api/rooms/{code}/join", json={"nickname": "路人", "role": "player"})
        assert other.status_code == 409


def test_connected_player_seat_cannot_be_taken_by_nickname(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        room = client.post("/api/rooms", json={}).json()
        code = room["room_code"]
        client.post(f"/api/rooms/{code}/join", json={"nickname": "小美", "role": "player"})
        engine = client.app.state.container.room_manager.get_room(code)
        engine.phase = GamePhase.SPEAKING  # 小美還在線上

        steal = client.post(f"/api/rooms/{code}/join", json={"nickname": "小美", "role": "player"})
        assert steal.status_code == 409
