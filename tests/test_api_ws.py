"""Phase 3 整合測試：FastAPI 頁面路由、REST API、Token 權限隔離與 WebSocket 雙向通訊。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app


def _make_test_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        database_path=str(tmp_path / "api_test.db"),
        offline_mode=True,
    )
    app = create_app(settings=settings, enable_auto_warmup=False)
    return TestClient(app)


def test_rest_api_pages_and_auth_isolation(tmp_path: Path) -> None:
    with _make_test_client(tmp_path) as client:
        # 1. 首頁、健康檢查、同風格隨機暱稱與詞庫／模型 API
        assert client.get("/").status_code == 200
        health_resp = client.get("/api/health")
        assert health_resp.status_code == 200
        assert "127.0.0.1" in health_resp.json()["local_url"]

        nick_resp = client.get("/api/nicknames/random")
        assert nick_resp.status_code == 200
        assert len(nick_resp.json()["nickname"]) >= 2

        words_resp = client.get("/api/words")
        assert words_resp.status_code == 200
        words_data = words_resp.json()
        assert len(words_data["words"]) == 30
        assert "ollama" in words_data["models"]
        assert "gemini" in words_data["models"]

        # 2. 建立房間
        create_resp = client.post("/api/rooms", json={})
        assert create_resp.status_code == 200
        room = create_resp.json()
        code = room["room_code"]
        host_token = room["host_token"]
        proj_token = room["projector_token"]
        assert len(code) == 4
        assert room["qr_base64"].startswith("data:image/png;base64,")

        # 3. 四端頁面皆可正常渲染
        for path in [
            f"/room/{code}/player",
            f"/room/{code}/spectator",
            f"/room/{code}/host",
            f"/room/{code}/projector",
        ]:
            assert client.get(path).status_code == 200

        # 4. 玩家與觀眾加入房間
        join_p = client.post(
            f"/api/rooms/{code}/join",
            json={"nickname": "同學甲", "role": "player"},
        )
        assert join_p.status_code == 200
        p_data = join_p.json()
        assert p_data["role"] == "player"

        join_s = client.post(
            f"/api/rooms/{code}/join",
            json={"nickname": "觀眾乙", "role": "spectator"},
        )
        assert join_s.status_code == 200
        s_data = join_s.json()
        assert s_data["role"] == "spectator"

        # 5. 賽後分析 API 權限保護（未揭曉前一般人 403，Host Token 可讀）
        assert client.get(f"/api/rooms/{code}/analysis").status_code == 403
        assert (
            client.get(
                f"/api/rooms/{code}/analysis",
                headers={"X-Host-Token": host_token},
            ).status_code
            == 200
        )

        # 6. WebSocket 權限驗證：偽造 host token 應被拒絕 (4003)
        # 伺服器會先 accept 再關閉，瀏覽器才讀得到代碼並停止重連
        with (
            client.websocket_connect(f"/ws/{code}?token=fake_token&client_type=host") as ws_bad,
            pytest.raises(WebSocketDisconnect) as exc_info,
        ):
            ws_bad.receive_json()
        assert exc_info.value.code == 4003

        # 6b. 房間不存在（例如伺服器重啟後的舊分頁）應收到 4004
        with (
            client.websocket_connect("/ws/ZZZZ?token=anything&client_type=player") as ws_gone,
            pytest.raises(WebSocketDisconnect) as exc_info,
        ):
            ws_gone.receive_json()
        assert exc_info.value.code == 4004

        # 7. 正常連線並驗證角色過濾快照 + 即時設定與 QR 更新
        with (
            client.websocket_connect(
                f"/ws/{code}?token={host_token}&client_type=host"
            ) as ws_host,
            client.websocket_connect(
                f"/ws/{code}?token={proj_token}&client_type=projector"
            ) as ws_proj,
            client.websocket_connect(
                f"/ws/{code}?token={p_data['session_token']}&client_type=player"
            ) as ws_player,
            client.websocket_connect(
                f"/ws/{code}?token={s_data['session_token']}&client_type=spectator"
            ) as ws_spec,
        ):
            host_msg = ws_host.receive_json()
            assert host_msg["type"] == "FULL_STATE_SYNC"
            assert any(pl["is_ai"] is True for pl in host_msg["payload"]["players"])

            proj_msg = ws_proj.receive_json()
            assert proj_msg["type"] == "FULL_STATE_SYNC"
            assert all("is_ai" not in pl for pl in proj_msg["payload"]["players"])

            player_msg = ws_player.receive_json()
            assert player_msg["type"] == "FULL_STATE_SYNC"
            assert all("is_ai" not in pl for pl in player_msg["payload"]["players"])

            spec_msg = ws_spec.receive_json()
            assert spec_msg["type"] == "FULL_STATE_SYNC"
            assert all("is_ai" not in pl for pl in spec_msg["payload"]["players"])

            # 測試主控台動態修改 Tunnel 網址與設定
            ws_host.send_json(
                {
                    "type": "HOST_UPDATE_CONFIG",
                    "payload": {
                        "public_base_url": "https://demo-live.trycloudflare.com",
                        "deception_level": 0.85,
                    },
                }
            )
            # 讀取直到收到 QR_UPDATED（略過其他連線觸發的快照）
            got_qr = False
            for _ in range(10):
                evt = ws_proj.receive_json()
                if evt["type"] == "QR_UPDATED":
                    assert (
                        evt["payload"]["join_url"]
                        == f"https://demo-live.trycloudflare.com/?room={code}"
                    )
                    got_qr = True
                    break
            assert got_qr is True

        # 8. 匯出完整對局資料 API 驗證
        export_resp = client.get(
            f"/api/rooms/{code}/export",
            headers={"X-Host-Token": host_token},
        )
        assert export_resp.status_code == 200
        assert export_resp.json()["room_code"] == code
        assert client.get("/api/history").status_code == 200
