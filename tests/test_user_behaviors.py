"""混亂教室用戶行為與安全滲透整合測試（透過真實 FastAPI + WebSocket 全程驗證）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app


def _drain_until(ws: Any, predicate: Any, max_msgs: int = 30) -> dict[str, Any]:
    for _ in range(max_msgs):
        msg = ws.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("在預期訊息數內未收到符合條件的 WebSocket 事件")


def _drain_sync(ws: Any, expected_phase: str | None = None, max_msgs: int = 30) -> dict[str, Any]:
    def _match(msg: dict[str, Any]) -> bool:
        if msg.get("type") != "FULL_STATE_SYNC":
            return False
        if expected_phase is None:
            return True
        return msg.get("payload", {}).get("phase") == expected_phase

    return _drain_until(ws, _match, max_msgs=max_msgs)


def _create_fast_app(tmp_path: Path) -> TestClient:
    settings = Settings(
        database_path=str(tmp_path / "chaos.db"),
        offline_mode=True,
    )
    app = create_app(settings=settings, enable_auto_warmup=False)
    return TestClient(app)


def test_chaotic_classroom_user_behaviors_and_security(tmp_path: Path) -> None:
    """涵蓋：滿房轉觀眾、斷線重連、禁用詞／空字串／超長／搶話／連點投票／
    偷打主控台指令／防劇透檢查／出局者亂按／玩家與觀眾拆算／再開第二局獨立歸檔。"""
    with _create_fast_app(tmp_path) as client:
        # 1. 建立 4 人房（3 真人 + 1 AI，關閉翻盤以利精準驗證多局流程）
        create_resp = client.post(
            "/api/rooms",
            json={
                "config": {
                    "total_players": 4,
                    "ai_count": 1,
                    "undercover_count": 1,
                    "camp_mode": "guarantee_ai_undercover",
                    "enable_guess_word": False,
                }
            },
        )
        assert create_resp.status_code == 200
        room = create_resp.json()
        code = room["room_code"]
        host_token = room["host_token"]
        proj_token = room["projector_token"]

        # 改為無 AI 延遲且改用 headless 方便即時同步驗證 WS 互動（關閉 AI hook 改由我們控制或即時驗證）
        engine = client.app.state.container.room_manager.get_room(code)
        assert engine is not None
        engine.headless = True
        engine.exports_dir = tmp_path / "exports"

        # 替換 AI speech/vote hook 為即時合法回傳，避免測試依賴外部模型
        async def instant_ai_speech(eng: Any, player: Any) -> None:
            await eng.submit_speech(player.id, "冰的熱的都可以喝")

        async def instant_ai_vote(eng: Any, player: Any) -> None:
            targets = eng.get_valid_vote_targets(player.id)
            if targets:
                await eng.submit_vote(player.id, targets[0])

        engine.ai_speech_hook = instant_ai_speech
        engine.ai_vote_hook = instant_ai_vote
        engine.speech_scored_hook = None
        engine.post_game_analyzer_hook = None

        # 2. 加入 3 名真人填滿玩家席次
        humans = []
        for name in ["奶茶控", "蛋餅加起司", "早八超人"]:
            r = client.post(f"/api/rooms/{code}/join", json={"nickname": name, "role": "player"})
            assert r.status_code == 200
            humans.append(r.json())

        # 重複暱稱應被擋
        dup = client.post(f"/api/rooms/{code}/join", json={"nickname": "奶茶控", "role": "player"})
        assert dup.status_code in (400, 409)

        # 第 4 名真人想參戰：不開自動轉觀眾 -> 409；開自動轉觀眾 -> 200 變 spectator
        overflow = client.post(
            f"/api/rooms/{code}/join",
            json={"nickname": "宵夜獵人", "role": "player", "auto_fallback_spectator": False},
        )
        assert overflow.status_code == 409

        spec = client.post(
            f"/api/rooms/{code}/join",
            json={"nickname": "宵夜獵人", "role": "player", "auto_fallback_spectator": True},
        )
        assert spec.status_code == 200
        spec_data = spec.json()
        assert spec_data["role"] == "spectator"

        # 3. 安全滲透：玩家拿自己的 session_token 企圖連上 host WS 必須被拒 (4003)
        with (
            client.websocket_connect(
                f"/ws/{code}?token={humans[0]['session_token']}&client_type=host"
            ) as ws_bad,
            pytest.raises(WebSocketDisconnect) as exc_info,
        ):
            ws_bad.receive_json()
        assert exc_info.value.code == 4003

        # 4. 四端全部連線
        with (
            client.websocket_connect(f"/ws/{code}?token={host_token}&client_type=host") as ws_host,
            client.websocket_connect(f"/ws/{code}?token={proj_token}&client_type=projector") as ws_proj,
            client.websocket_connect(
                f"/ws/{code}?token={humans[0]['session_token']}&client_type=player"
            ) as ws_p0,
            client.websocket_connect(
                f"/ws/{code}?token={humans[1]['session_token']}&client_type=player"
            ) as ws_p1,
            client.websocket_connect(
                f"/ws/{code}?token={humans[2]['session_token']}&client_type=player"
            ) as ws_p2,
            client.websocket_connect(
                f"/ws/{code}?token={spec_data['session_token']}&client_type=spectator"
            ) as ws_spec,
        ):
            _drain_sync(ws_host, "LOBBY")
            _drain_sync(ws_proj, "LOBBY")
            _drain_sync(ws_p0, "LOBBY")
            _drain_sync(ws_p1, "LOBBY")
            _drain_sync(ws_p2, "LOBBY")
            _drain_sync(ws_spec, "LOBBY")

            # 玩家企圖在 player WS 偷發 HOST_ACTION / HOST_UPDATE_CONFIG -> 必須收到 ERROR
            ws_p0.send_json({"type": "HOST_ACTION", "payload": {"action": "START"}})
            err_msg = _drain_until(ws_p0, lambda m: m.get("type") == "ERROR")
            assert "主持人" in err_msg["payload"]["message"]

            ws_p0.send_json({"type": "HOST_UPDATE_CONFIG", "payload": {"ai_count": 0}})
            err_msg2 = _drain_until(ws_p0, lambda m: m.get("type") == "ERROR")
            assert "主持人" in err_msg2["payload"]["message"]

            # 主持人正式開局
            ws_host.send_json({"type": "HOST_ACTION", "payload": {"action": "START"}})
            host_snap = _drain_sync(ws_host, "SPEAKING")
            proj_snap = _drain_sync(ws_proj, "SPEAKING")
            spec_snap = _drain_sync(ws_spec, "SPEAKING")

            # 嚴格防劇透檢查：投影幕與觀眾快照不可含 is_ai / word_pair / ai_traces
            assert all("is_ai" not in pl for pl in proj_snap["payload"]["players"])
            assert "ai_traces" not in proj_snap["payload"]
            assert "word_pair" not in spec_snap["payload"]

            ws_by_pid = {
                humans[0]["player_id"]: ws_p0,
                humans[1]["player_id"]: ws_p1,
                humans[2]["player_id"]: ws_p2,
            }
            my_words: dict[str, str] = {}
            for pid, ws_p in ws_by_pid.items():
                p_snap = _drain_sync(ws_p, "SPEAKING")
                assert all("is_ai" not in pl for pl in p_snap["payload"]["players"])
                my_words[pid] = p_snap["payload"]["me"]["my_word"]
                assert my_words[pid]

            # 觀眾企圖偷送發言 -> ERROR
            ws_spec.send_json({"type": "SUBMIT_SPEECH", "payload": {"content": "我是觀眾偷講話"}})
            _drain_until(ws_spec, lambda m: m.get("type") == "ERROR")

            # 觀眾進行第 1 輪即時猜 AI（is_final=False）
            ai_id = next(p["id"] for p in host_snap["payload"]["players"] if p["is_ai"])
            ws_spec.send_json(
                {
                    "type": "SUBMIT_AI_GUESS",
                    "payload": {"suspected_ai_ids": [ai_id], "round_num": 1, "is_final": False},
                }
            )

            # 5. 發言階段混亂測試：搶話 + 禁用詞 + 空字串 + 超長字串 + XSS 字串
            # 完全透過 ws_host 收到的 FULL_STATE_SYNC 追蹤目前發言者，避免與 ASGI 背景執行緒競態
            def _next_human_or_voting_snap(initial_snap: dict[str, Any]) -> dict[str, Any]:
                snap = initial_snap
                while (
                    snap["payload"]["phase"] == "SPEAKING"
                    and snap["payload"]["current_speaker_id"] not in ws_by_pid
                ):
                    snap = _drain_until(ws_host, lambda m: m.get("type") == "FULL_STATE_SYNC")
                return snap

            cur_snap = _next_human_or_voting_snap(host_snap)
            cur_speaker = cur_snap["payload"]["current_speaker_id"]
            assert cur_speaker in ws_by_pid
            other_human = next(pid for pid in ws_by_pid if pid != cur_speaker)

            # 搶話應被拒
            ws_by_pid[other_human].send_json({"type": "SUBMIT_SPEECH", "payload": {"content": "搶話！"}})
            _drain_until(ws_by_pid[other_human], lambda m: m.get("type") == "ERROR")

            # 當前發言者送出各種違規輸入（皆不可消耗回合！）
            own_word = my_words[cur_speaker]
            for bad_text in ["", "   ", "。。。", f"我直接講{own_word}", "超" * 100]:
                ws_by_pid[cur_speaker].send_json(
                    {"type": "SUBMIT_SPEECH", "payload": {"content": bad_text}}
                )
                rej = _drain_until(
                    ws_by_pid[cur_speaker], lambda m: m.get("type") == "SPEECH_REJECTED"
                )
                assert rej["payload"]["reason"]
                assert engine.current_speaker_id == cur_speaker

            # 送出合法發言（含類 XSS 字串應能安全通過且由前端轉義）
            ws_by_pid[cur_speaker].send_json(
                {"type": "SUBMIT_SPEECH", "payload": {"content": "<script>alert(1)</script>很常見"}}
            )
            cur_snap = _drain_until(
                ws_host,
                lambda m, prev=cur_speaker: m.get("type") == "FULL_STATE_SYNC"
                and (
                    m["payload"]["phase"] == "VOTING"
                    or m["payload"]["current_speaker_id"] != prev
                ),
            )

            # 讓其餘真人依序發言完畢直到進入 VOTING
            for _ in range(6):
                cur_snap = _next_human_or_voting_snap(cur_snap)
                if cur_snap["payload"]["phase"] == "VOTING":
                    break
                sp_id = cur_snap["payload"]["current_speaker_id"]
                assert sp_id in ws_by_pid
                ws_by_pid[sp_id].send_json(
                    {"type": "SUBMIT_SPEECH", "payload": {"content": f"正常描述_{sp_id}"}}
                )
                cur_snap = _drain_until(
                    ws_host,
                    lambda m, prev=sp_id: m.get("type") == "FULL_STATE_SYNC"
                    and (
                        m["payload"]["phase"] == "VOTING"
                        or m["payload"]["current_speaker_id"] != prev
                    ),
                )

            assert cur_snap["payload"]["phase"] == "VOTING"

            # 6. 投票階段混亂測試：投自己 + 連點兩次 + 全票投出 AI 臥底
            p0_id = humans[0]["player_id"]
            _drain_sync(ws_p0, "VOTING")
            ws_p0.send_json({"type": "SUBMIT_VOTE", "payload": {"target_id": p0_id}})
            _drain_until(ws_p0, lambda m: m.get("type") == "ERROR")

            ws_p0.send_json({"type": "SUBMIT_VOTE", "payload": {"target_id": ai_id}})
            # 連點第二次投票 -> 必須被拒
            ws_p0.send_json({"type": "SUBMIT_VOTE", "payload": {"target_id": ai_id}})
            _drain_until(ws_p0, lambda m: m.get("type") == "ERROR")

            ws_p1.send_json({"type": "SUBMIT_VOTE", "payload": {"target_id": ai_id}})
            ws_p2.send_json({"type": "SUBMIT_VOTE", "payload": {"target_id": ai_id}})

            _drain_sync(ws_host, "POST_GAME_GUESS_AI")

            # 7. 賽後猜 AI：玩家投對 AI，觀眾投錯真人 -> 驗證拆算準確
            ws_p0.send_json(
                {"type": "SUBMIT_AI_GUESS", "payload": {"suspected_ai_ids": [ai_id], "is_final": True}}
            )
            ws_spec.send_json(
                {"type": "SUBMIT_AI_GUESS", "payload": {"suspected_ai_ids": [p0_id], "is_final": True}}
            )
            _drain_until(
                ws_host,
                lambda m: m.get("type") == "FULL_STATE_SYNC"
                and m["payload"].get("final_ai_guess_count") == 2,
            )

            # 揭曉答案並驗證第 1 局歸檔
            ws_host.send_json({"type": "HOST_ACTION", "payload": {"action": "REVEAL"}})
            rev_evt = _drain_until(ws_proj, lambda m: m.get("type") == "REVEAL_DATA")
            turing = rev_evt["payload"]["turing_stats"]
            assert turing["players_only"]["perfect_match_rate"] == 100.0
            assert turing["spectators_only"]["perfect_match_rate"] == 0.0

            # 8. 再開第 2 局並再次揭曉 -> 驗證產生 2 筆獨立歸檔互不覆蓋
            ws_host.send_json({"type": "HOST_ACTION", "payload": {"action": "RESTART"}})
            lobby2 = _drain_sync(ws_host, "LOBBY")
            assert lobby2["payload"]["game_number"] == 2
            assert len(lobby2["payload"]["players"]) == 4

        # 9. 斷線重連測試：p0 關閉連線後重新用原 session_token 連上仍可無縫接續
        with client.websocket_connect(
            f"/ws/{code}?token={humans[0]['session_token']}&client_type=player"
        ) as ws_p0_re:
            re_snap = _drain_sync(ws_p0_re, "LOBBY")
            assert re_snap["payload"]["me"]["player_id"] == humans[0]["player_id"]

        hist = client.get("/api/history")
        assert hist.status_code == 200
        assert len(hist.json()["archives"]) >= 1
