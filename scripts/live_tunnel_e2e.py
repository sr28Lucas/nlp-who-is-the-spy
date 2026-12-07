"""針對「正在運行中的真實伺服器＋Cloudflare/ngrok 反代」進行 5 端真實 WebSocket 全流程實測。

用法：
    uv run python scripts/live_tunnel_e2e.py \
      --local-url http://127.0.0.1:8000 \
      --public-url https://xxxx.trycloudflare.com
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from typing import Any

import httpx
import websockets


def _to_ws_url(http_url: str, path: str) -> str:
    base = http_url.rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + path
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + path
    return base + path


async def _recv_until(ws: Any, predicate: Any, timeout: float = 90.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"等待 WebSocket 事件超時 ({timeout}s)")
        raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        msg = json.loads(raw)
        if predicate(msg):
            return msg


async def run_live_e2e(local_url: str, public_url: str, lan_url: str | None) -> int:
    local_url = local_url.rstrip("/")
    public_url = public_url.rstrip("/")
    lan_url = (lan_url or local_url).rstrip("/")

    async with httpx.AsyncClient(timeout=30.0) as http:
        # 1. 檢查本機 /api/health 與 Cloudflare 公開 HTTPS 可達性
        print(f"[1/7] 檢查本機健康狀態 ({local_url}/api/health) ...")
        h_local = (await http.get(f"{local_url}/api/health")).json()
        print(f"  本機 OK | warmup={h_local['warmup']} | lan_url={h_local['lan_url']}")

        print(f"[2/7] 驗證 Cloudflare 公開反代 HTTPS 可達性 ({public_url}/api/health) ...")
        t0 = time.monotonic()
        r_pub = await http.get(f"{public_url}/api/health")
        r_pub.raise_for_status()
        print(f"  Cloudflare HTTPS OK！回應碼 {r_pub.status_code}，耗時 {round((time.monotonic() - t0) * 1000)}ms")

        # 驗證入口頁 HTML 也能從 Cloudflare 正常取得（無警告跳轉頁）
        r_idx = await http.get(f"{public_url}/")
        assert r_idx.status_code == 200 and "誰是臥底" in r_idx.text
        print("  Cloudflare 入口頁 HTML 正常載入（無警告攔截頁！）")

        # 確保 Ollama 已預熱
        if h_local["warmup"].get("status") != "ready":
            print("  等待 Ollama 暖機完成...")
            w_res = (await http.post(f"{local_url}/api/llm/warmup", json={})).json()
            print(f"  暖機結果：{w_res}")

        # 2. 主持人建房並檢查 QR URL 是否自動帶入 Cloudflare 網址
        print("[3/7] 主持人建立 4 人局（2 真人 + 2 AI，保證 AI 含臥底，詞組：牛奶 vs 豆漿）...")
        room = (
            await http.post(
                f"{local_url}/api/rooms",
                json={
                    "config": {
                        "total_players": 4,
                        "ai_count": 2,
                        "undercover_count": 1,
                        "camp_mode": "guarantee_ai_undercover",
                        "deception_level": 0.75,
                        "word_pair_id": "w01",
                        "enable_guess_word": False,
                        "speak_timeout_sec": 60,
                    }
                },
            )
        ).json()
        code = room["room_code"]
        host_token = room["host_token"]
        proj_token = room["projector_token"]
        print(f"  房間碼：{code} | QR 加入網址：{room['join_url']}")
        assert room["join_url"].startswith(public_url), f"QR 網址未自動帶入反代網址：{room['join_url']}"

        # 3. 玩家 1（本機）、玩家 2（經由 Cloudflare HTTPS！）、觀眾（經由區網）加入房間
        n1 = (await http.get(f"{local_url}/api/nicknames/random?room={code}")).json()["nickname"]
        p1 = (
            await http.post(
                f"{local_url}/api/rooms/{code}/join",
                json={"nickname": n1, "role": "player"},
            )
        ).json()

        n2 = (await http.get(f"{public_url}/api/nicknames/random?room={code}")).json()["nickname"]
        p2 = (
            await http.post(
                f"{public_url}/api/rooms/{code}/join",
                json={"nickname": n2, "role": "player"},
            )
        ).json()

        spec = (
            await http.post(
                f"{lan_url}/api/rooms/{code}/join",
                json={"nickname": "課堂觀眾", "role": "player", "auto_fallback_spectator": True},
            )
        ).json()
        assert spec["role"] == "spectator"
        print(f"  加入完成：玩家1={p1['nickname']} (本機) | 玩家2={p2['nickname']} (Cloudflare HTTPS) | 觀眾={spec['nickname']} (滿房自動轉觀眾)")

        # 4. 建立 5 條真實並發 WebSocket（包含一條經 Cloudflare WSS！）
        print("[4/7] 建立 5 端真實 WebSocket（含 Cloudflare WSS）...")
        ws_host_url = _to_ws_url(local_url, f"/ws/{code}?token={host_token}&client_type=host")
        ws_proj_url = _to_ws_url(local_url, f"/ws/{code}?token={proj_token}&client_type=projector")
        ws_p1_url = _to_ws_url(local_url, f"/ws/{code}?token={p1['session_token']}&client_type=player")
        ws_p2_url = _to_ws_url(public_url, f"/ws/{code}?token={p2['session_token']}&client_type=player")
        ws_spec_url = _to_ws_url(lan_url, f"/ws/{code}?token={spec['session_token']}&client_type=spectator")

        async with (
            websockets.connect(ws_host_url) as ws_host,
            websockets.connect(ws_proj_url) as ws_proj,
            websockets.connect(ws_p1_url) as ws_p1,
            websockets.connect(ws_p2_url) as ws_p2,
            websockets.connect(ws_spec_url) as ws_spec,
        ):
            print("  5 端 WebSocket（含 Cloudflare WSS）全部連線成功！")
            await _recv_until(ws_host, lambda m: m.get("type") == "FULL_STATE_SYNC")
            await _recv_until(ws_proj, lambda m: m.get("type") == "FULL_STATE_SYNC")
            await _recv_until(ws_p1, lambda m: m.get("type") == "FULL_STATE_SYNC")
            await _recv_until(ws_p2, lambda m: m.get("type") == "FULL_STATE_SYNC")
            await _recv_until(ws_spec, lambda m: m.get("type") == "FULL_STATE_SYNC")

            # 5. 主持人開始遊戲 -> 等待發牌 3s 自動切入 SPEAKING -> 完整跑完第 1 輪發言（2 真人 + 2 真實 qwen3.5:9b AI）
            print("[5/7] 主持人開始遊戲，進入真實計時器＋真實 qwen3.5:9b AI 混合對局...")
            t_game = time.monotonic()
            await ws_host.send(json.dumps({"type": "HOST_ACTION", "payload": {"action": "START"}}))

            host_snap = await _recv_until(
                ws_host,
                lambda m: m.get("type") == "FULL_STATE_SYNC"
                and m["payload"]["phase"] == "SPEAKING",
                timeout=15.0,
            )
            players_info = host_snap["payload"]["players"]
            ai_ids = [p["id"] for p in players_info if p["is_ai"]]
            spy_id = next(p["id"] for p in players_info if p["role"] == "undercover")
            print(f"  已自動由 ASSIGNING 進 SPEAKING！AI={ai_ids}｜臥底={spy_id}")

            # 驗證玩家透過 Cloudflare WSS 收到私密詞彙且未洩漏 is_ai
            p2_snap = await _recv_until(
                ws_p2,
                lambda m: m.get("type") == "FULL_STATE_SYNC"
                and m["payload"]["phase"] == "SPEAKING",
            )
            assert p2_snap["payload"]["me"]["my_word"] in ("牛奶", "豆漿")
            assert all("is_ai" not in pl for pl in p2_snap["payload"]["players"])

            # 觀眾在對局中送出第 1 輪即時猜 AI
            await ws_spec.send(
                json.dumps(
                    {
                        "type": "SUBMIT_AI_GUESS",
                        "payload": {"suspected_ai_ids": ai_ids, "round_num": 1, "is_final": False},
                    }
                )
            )

            human_ws = {p1["player_id"]: ws_p1, p2["player_id"]: ws_p2}
            human_lines = {
                p1["player_id"]: "早上吃蛋餅常配這杯",
                p2["player_id"]: "冰的熱的便利商店都有賣",
            }
            tested_forbidden = False

            cur_snap = host_snap
            while cur_snap["payload"]["phase"] == "SPEAKING":
                sp_id = cur_snap["payload"]["current_speaker_id"]
                if sp_id in human_ws:
                    if not tested_forbidden:
                        # 測一次違規詞攔截不會消耗回合
                        my_w = next(p["word"] for p in players_info if p["id"] == sp_id)
                        await human_ws[sp_id].send(
                            json.dumps({"type": "SUBMIT_SPEECH", "payload": {"content": f"這就是{my_w}"}})
                        )
                        rej = await _recv_until(human_ws[sp_id], lambda m: m.get("type") == "SPEECH_REJECTED")
                        print(f"  [防呆驗證] 真人說出自己詞彙被攔截：{rej['payload']['reason']}")
                        tested_forbidden = True

                    await human_ws[sp_id].send(
                        json.dumps({"type": "SUBMIT_SPEECH", "payload": {"content": human_lines[sp_id]}})
                    )
                    print(f"  [真人發言] {sp_id}: {human_lines[sp_id]}")
                    cur_snap = await _recv_until(
                        ws_host,
                        lambda m, prev=sp_id: m.get("type") == "FULL_STATE_SYNC"
                        and (
                            m["payload"]["phase"] != "SPEAKING"
                            or m["payload"]["current_speaker_id"] != prev
                        ),
                        timeout=30.0,
                    )
                elif sp_id is None:
                    # 最後一位已發言完畢，等 3 秒閱讀緩衝自動切換至 VOTING
                    cur_snap = await _recv_until(
                        ws_host,
                        lambda m: m.get("type") == "FULL_STATE_SYNC"
                        and m["payload"]["phase"] == "VOTING",
                        timeout=15.0,
                    )
                else:
                    # 輪到真實 Ollama AI 發言！
                    t_ai = time.monotonic()
                    cur_snap = await _recv_until(
                        ws_host,
                        lambda m, prev=sp_id: m.get("type") == "FULL_STATE_SYNC"
                        and (
                            m["payload"]["phase"] != "SPEAKING"
                            or m["payload"]["current_speaker_id"] != prev
                        ),
                        timeout=70.0,
                    )
                    ai_sp = next(
                        (s for s in reversed(cur_snap["payload"]["speeches"]) if s["player_id"] == sp_id),
                        None,
                    )
                    print(
                        f"  [AI 發言] {sp_id} (耗時 {round(time.monotonic() - t_ai, 1)}s): "
                        f"{ai_sp['content'] if ai_sp else '(無)'}"
                    )

            assert cur_snap["payload"]["phase"] == "VOTING"
            print("[6/7] 進入投票階段：兩位真人投票揪出 AI 臥底，等待 AI 同步投票完成...")
            await ws_p1.send(json.dumps({"type": "SUBMIT_VOTE", "payload": {"target_id": spy_id}}))
            await ws_p2.send(json.dumps({"type": "SUBMIT_VOTE", "payload": {"target_id": spy_id}}))

            # 等待自動結算 ROUND_RESULT (4s) -> POST_GAME_GUESS_AI
            post_snap = await _recv_until(
                ws_host,
                lambda m: m.get("type") == "FULL_STATE_SYNC"
                and m["payload"]["phase"] == "POST_GAME_GUESS_AI",
                timeout=45.0,
            )
            print(f"  勝負確定：{post_snap['payload']['winner']}，已自動進入全班猜 AI 階段！")

            # 6. 玩家 1 猜全對、玩家 2 猜對 1 位、觀眾猜錯 -> 驗證玩家 vs 觀眾分開統計
            await ws_p1.send(
                json.dumps({"type": "SUBMIT_AI_GUESS", "payload": {"suspected_ai_ids": ai_ids, "is_final": True}})
            )
            await ws_p2.send(
                json.dumps(
                    {
                        "type": "SUBMIT_AI_GUESS",
                        "payload": {"suspected_ai_ids": [ai_ids[0], p1["player_id"]], "is_final": True},
                    }
                )
            )
            await ws_spec.send(
                json.dumps(
                    {
                        "type": "SUBMIT_AI_GUESS",
                        "payload": {"suspected_ai_ids": [p1["player_id"], p2["player_id"]], "is_final": True},
                    }
                )
            )
            await _recv_until(
                ws_host,
                lambda m: m.get("type") == "FULL_STATE_SYNC"
                and m["payload"]["final_ai_guess_count"] == 3,
                timeout=15.0,
            )

            # 7. 主持人揭曉答案，檢查投影幕收到完整 REVEAL_DATA 與自動歸檔
            print("[7/7] 主持人點擊揭曉答案，等待賽後復盤分析與歸檔...")
            await ws_host.send(json.dumps({"type": "HOST_ACTION", "payload": {"action": "REVEAL"}}))
            reveal_evt = await _recv_until(ws_proj, lambda m: m.get("type") == "REVEAL_DATA", timeout=60.0)
            rev = reveal_evt["payload"]

            turing = rev["turing_stats"]
            print(f"\n=== 完整對局實測結果（總耗時 {round(time.monotonic() - t_game, 1)}s）===")
            print(f"  歸檔 ID：{rev.get('archive_id')}")
            print(f"  圖靈統計（全部）：全對率 {turing['perfect_match_rate']}% ({turing['total_voters']}人)")
            print(
                f"  圖靈統計（場上玩家）：全對率 {turing['players_only']['perfect_match_rate']}% "
                f"({turing['players_only']['total_voters']}人)"
            )
            print(
                f"  圖靈統計（場外觀眾）：全對率 {turing['spectators_only']['perfect_match_rate']}% "
                f"({turing['spectators_only']['total_voters']}人)"
            )
            print(f"  AI 思考鏈筆數：{len(rev['ai_traces'])}｜說謊探測分數筆數：{len(rev['lie_scores'])}")
            for tr in rev["ai_traces"]:
                print(
                    f"    [AI 內心] {tr['player_id']} (strategy={tr['decision']['strategy']}, "
                    f"susp={tr['decision']['self_suspicion_score']}): {tr['decision']['thinking_summary']}"
                )
            if rev.get("post_game_summary"):
                print(f"  [賽後總評] {rev['post_game_summary'].get('overview')}")

            # 驗證 /export 與 /history API
            exp_r = await http.get(f"{local_url}/api/rooms/{code}/export?token={host_token}")
            assert exp_r.status_code == 200
            hist_r = await http.get(f"{local_url}/api/history")
            assert hist_r.status_code == 200
            assert any(a["archive_id"] == rev["archive_id"] for a in hist_r.json()["archives"])
            print("[PASS] 本機 + Cloudflare HTTPS/WSS + 區網 + Ollama qwen3.5:9b 五端全流程實測全數通過！")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="針對運行中伺服器與反代進行 5 端全流程實測")
    parser.add_argument("--local-url", default="http://127.0.0.1:8000")
    parser.add_argument("--public-url", required=True)
    parser.add_argument("--lan-url", default=None)
    args = parser.parse_args()
    sys.exit(asyncio.run(run_live_e2e(args.local_url, args.public_url, args.lan_url)))


if __name__ == "__main__":
    main()
