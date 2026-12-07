"""長線多輪對局（8 人 5 輪＋雙臥底＋平票＋翻盤）與全方位非預期輸入壓力測試。"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai.analyzer import AIHighlight, PostGameAnalyzer, PostGameReport
from app.ai.llm_provider import BaseLLMProvider
from app.config import Settings
from app.core.game_engine import GameEngine, GameEngineError
from app.core.validator import replace_player_ids_with_nicknames, validate_human_speech
from app.main import create_app
from app.models.database import Database
from app.models.schemas import (
    CampMode,
    ClientType,
    GamePhase,
    PlayerRole,
    RoomConfig,
    WinnerSide,
    WordPair,
)

PAIR = WordPair(
    id="w01",
    category="飲品",
    civilian="牛奶",
    undercover="豆漿",
    civilian_synonyms=["鮮奶", "牛乳"],
    undercover_synonyms=["豆奶"],
)


class LeakyIdMockProvider(BaseLLMProvider):
    """模擬模型不小心在賽評中輸出 p_1 / P_4，驗證後處理能 100% 替換為真實暱稱。"""

    provider_name = "mock"

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[Any],
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> Any:
        assert "nickname" in user_prompt
        return PostGameReport(
            overview="關鍵在於 p_1 帶節奏，而 P_4 露出了馬腳！",
            mvp_nickname="p_1",
            mvp_reason="p_1 發言最自然",
            ai_highlights=[AIHighlight(player_id="p_1", nickname="p_1", summary="P_1 成功騙過 p_4")],
        )

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> str:
        return "ok"


# =============================================================================
# 1. 重複發言、零寬字元、簡體重複與內部 ID 淨化測試
# =============================================================================


def test_duplicate_speech_and_weird_inputs_validation() -> None:
    existing = ["早餐店常看到", "冰的熱的都可以喝"]

    # 各種重複變體（原句、加標點空白、簡體字）一律擋下
    assert validate_human_speech("早餐店常看到", "牛奶", existing_speeches=existing)[0] is False
    assert validate_human_speech("  早餐店！常看到。 ", "牛奶", existing_speeches=existing)[0] is False
    assert validate_human_speech("冰的热的都可以喝", "牛奶", existing_speeches=existing)[0] is False

    # 零寬字元、純標點、純空白一律擋下
    assert validate_human_speech("\u200b\u200c\ufeff", "牛奶", existing_speeches=existing)[0] is False
    assert validate_human_speech("！！！？？？...", "牛奶", existing_speeches=existing)[0] is False

    # SQL injection / HTML / Emoji 只要合規且不重複不應崩潰
    assert validate_human_speech("'; DROP TABLE speeches; --", "牛奶", existing_speeches=existing)[0] is True
    assert validate_human_speech("超讚🔥配吐司", "牛奶", existing_speeches=existing)[0] is True

    # 內部 ID 替換為真實暱稱
    cleaned = replace_player_ids_with_nicknames(
        "我覺得 p_1 跟 P_4 都很可疑，p_99 保留原樣",
        {"p_1": "奶茶控", "p_4": "蛋餅加起司"},
    )
    assert cleaned == "我覺得 奶茶控 跟 蛋餅加起司 都很可疑，p_99 保留原樣"


# =============================================================================
# 2. 長線 8 人 5 輪雙臥底完整對局（含雙平票、第 1 臥底出局不觸發翻盤、出局者亂按、第 5 輪翻盤）
# =============================================================================


async def test_long_8_player_5_round_double_spy_game(tmp_path: Path) -> None:
    db = Database(tmp_path / "long_game.db")
    await db.connect()
    try:
        config = RoomConfig(
            total_players=8,
            ai_count=2,
            undercover_count=2,
            camp_mode=CampMode.GUARANTEE_AI_UNDERCOVER,
            enable_guess_word=True,
            max_rounds=5,
        )
        engine = GameEngine(
            room_code="LONG",
            host_token="h",
            projector_token="p",
            config=config,
            word_bank=[PAIR],
            db=db,
            headless=True,
            rng=random.Random(2026),
        )
        engine.exports_dir = tmp_path / "exports"
        await engine._persist_room()

        for name in ["玩家1", "玩家2", "玩家3", "玩家4", "玩家5", "玩家6"]:
            await engine.add_human_player(name)
        spec = await engine.add_spectator("長期觀眾")

        await engine.start_game(PAIR)
        spies = [p for p in engine.ordered_players if p.role == PlayerRole.UNDERCOVER]
        civs = [p for p in engine.ordered_players if p.role == PlayerRole.CIVILIAN]
        assert len(spies) == 2
        assert len(civs) == 6

        seq = 0

        async def speak_round(tag: str) -> None:
            nonlocal seq
            while engine.phase in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
                sid = engine.current_speaker_id
                assert sid is not None
                seq += 1
                ok, err = await engine.submit_speech(sid, f"{tag}_第{engine.round_num}輪_{seq}")
                assert ok, err

        # --- 第 1 輪：雙次平票（無人出局）+ 觀眾即時標記 ---
        await speak_round("R1")
        assert engine.phase == GamePhase.VOTING
        await engine.submit_ai_guess(spec.id, ClientType.SPECTATOR, [spies[0].id], is_final=False)
        # 投出精確 4:4 平票 (civs[0] vs civs[1])
        others = [p for p in engine.alive_players if p.id not in (civs[0].id, civs[1].id)]
        await engine.submit_vote(civs[0].id, civs[1].id)
        await engine.submit_vote(civs[1].id, civs[0].id)
        for i, p in enumerate(others):
            await engine.submit_vote(p.id, civs[0].id if i < 3 else civs[1].id)
        assert engine.phase == GamePhase.TIE_BREAKING
        await speak_round("R1PK")
        assert engine.phase == GamePhase.VOTING
        assert engine.is_tie_break_vote is True
        # 再投一次精確 4:4 平票 -> 防死鎖，無人出局進第 2 輪！
        await engine.submit_vote(civs[0].id, civs[1].id)
        await engine.submit_vote(civs[1].id, civs[0].id)
        for i, p in enumerate(others):
            await engine.submit_vote(p.id, civs[0].id if i < 3 else civs[1].id)
        assert engine.round_num == 2
        assert len(engine.alive_players) == 8

        # --- 第 2 輪：全票誤投平民 civs[0]（剩 5 平 vs 2 臥）---
        await speak_round("R2")
        for p in engine.alive_players:
            target = civs[0].id if p.id != civs[0].id else civs[1].id
            await engine.submit_vote(p.id, target)
        assert engine.round_num == 3
        assert civs[0].is_alive is False

        # 出局者企圖在發言階段亂講話應拋錯
        with pytest.raises(GameEngineError):
            await engine.submit_speech(civs[0].id, "死人講話測試")

        # --- 第 3 輪：投出第 1 名臥底 spies[0]（還剩 1 臥底，絕不可提前進翻盤！）---
        await speak_round("R3")
        # 驗證出局者企圖投票被攔截
        with pytest.raises(GameEngineError):
            await engine.submit_vote(civs[0].id, spies[0].id)
        for p in engine.alive_players:
            target = spies[0].id if p.id != spies[0].id else civs[1].id
            await engine.submit_vote(p.id, target)
        assert engine.round_num == 4
        assert engine.phase == GamePhase.SPEAKING  # 還有 1 臥底存活，繼續第 4 輪！

        # --- 第 4 輪：誤投平民 civs[1]（剩 4 平 vs 1 臥）---
        await speak_round("R4")
        for p in engine.alive_players:
            target = civs[1].id if p.id != civs[1].id else civs[2].id
            await engine.submit_vote(p.id, target)
        assert engine.round_num == 5
        assert engine.phase == GamePhase.SPEAKING

        # --- 第 5 輪：投出最後一名臥底 spies[1] -> 觸發 GUESS_WORD 翻盤！---
        await speak_round("R5")
        for p in engine.alive_players:
            target = spies[1].id if p.id != spies[1].id else civs[2].id
            await engine.submit_vote(p.id, target)
        assert engine.phase == GamePhase.GUESS_WORD
        assert engine.guessing_player_id == spies[1].id

        # 非最後出局臥底企圖亂送猜詞 -> 拒收
        with pytest.raises(GameEngineError):
            await engine.submit_guess_word(civs[2].id, "牛奶")

        # 最後臥底猜同義詞「鮮奶」 -> 翻盤逆轉臥底勝！
        gw = await engine.submit_guess_word(spies[1].id, "鮮奶")
        assert gw.is_match is True
        assert engine.winner == WinnerSide.UNDERCOVER_WIN
        assert engine.phase == GamePhase.POST_GAME_GUESS_AI

        # 各種異常猜 AI payload（重複 ID、含自己、不存在 ID、超過 AI 數上限）皆自動清洗不報錯
        ai_ids = [p.id for p in engine.ai_players]
        rec = await engine.submit_ai_guess(
            civs[2].id,
            ClientType.PLAYER,
            [ai_ids[0], ai_ids[0], civs[2].id, "p_999", ai_ids[1], civs[3].id],
            is_final=True,
        )
        assert rec.guessed_ids == ai_ids
        assert rec.correct_count == 2

        # 驗證賽後分析器會把任何殘留的 p_1 / P_4 替換為真實暱稱
        analyzer = PostGameAnalyzer(provider=LeakyIdMockProvider())
        report = await analyzer.analyze(engine)
        assert "p_1" not in report["overview"]
        assert "P_4" not in report["overview"]
        assert "p_1" not in report["mvp_nickname"]
        assert engine.players["p_1"].nickname in report["overview"]
    finally:
        await db.close()


# =============================================================================
# 3. 畸形 WebSocket 訊息、非 JSON 文字與錯誤設定防護測試
# =============================================================================


def test_malformed_ws_payloads_and_invalid_configs_never_crash(tmp_path: Path) -> None:
    settings = Settings(database_path=str(tmp_path / "malformed.db"), offline_mode=True)
    app = create_app(settings=settings, enable_auto_warmup=False)

    with TestClient(app) as client:
        room = client.post("/api/rooms", json={}).json()
        code = room["room_code"]
        host_token = room["host_token"]

        # 空暱稱與超長暱稱應回 422
        assert client.post(f"/api/rooms/{code}/join", json={"nickname": ""}).status_code == 422
        assert client.post(f"/api/rooms/{code}/join", json={"nickname": "超" * 20}).status_code == 422
        # 全空白暱稱應回 400
        assert client.post(f"/api/rooms/{code}/join", json={"nickname": "   "}).status_code == 400

        with client.websocket_connect(f"/ws/{code}?token={host_token}&client_type=host") as ws:
            ws.receive_json()  # 初次單播 FULL_STATE_SYNC
            ws.receive_json()  # 廣播 FULL_STATE_SYNC

            # 1. 畸形非 JSON 文字 -> 必須回 ERROR 且不斷線
            ws.send_text("this is not valid json {{{")
            err1 = ws.receive_json()
            assert err1["type"] == "ERROR"

            # 2. JSON 陣列而非物件 -> 回 ERROR 且不斷線
            ws.send_text("[1, 2, 3]")
            err2 = ws.receive_json()
            assert err2["type"] == "ERROR"

            # 3. payload 不是 dict、未知事件類型 -> 回 ERROR 且不斷線
            ws.send_json({"type": "UNKNOWN_HACK", "payload": "bad"})
            err3 = ws.receive_json()
            assert err3["type"] == "ERROR"

            # 4. 非法房間設定（4 人局設 3 臥底）-> 回 ERROR 且不破壞原設定
            ws.send_json(
                {
                    "type": "HOST_UPDATE_CONFIG",
                    "payload": {"total_players": 4, "undercover_count": 3},
                }
            )
            err4 = ws.receive_json()
            assert err4["type"] == "ERROR"

            # 5. 確認連線仍活著可正常 PING/PONG
            ws.send_json({"type": "PING"})
            assert ws.receive_json()["type"] == "PONG"
