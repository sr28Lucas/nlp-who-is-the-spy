"""Phase 1 單元測試：狀態機、平票防死鎖、勝負判定、違規詞、權限隔離與 SQLite 持久化。"""

from __future__ import annotations

import random
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.core.game_engine import GameEngine, GameEngineError
from app.core.room_manager import RoomManager
from app.core.validator import (
    exact_or_synonym_match,
    filter_ai_candidates,
    validate_human_speech,
)
from app.core.ws_manager import ConnectionManager
from app.models.database import Database
from app.models.schemas import (
    AVATAR_IDS,
    AIGuessRecord,
    AISpeechDecision,
    AITraceRecord,
    CampMode,
    ClientType,
    GamePhase,
    LieScoreResult,
    PlayerRole,
    RoomConfig,
    WinnerSide,
    WordPair,
)

SAMPLE_PAIR = WordPair(
    id="w01",
    category="飲品",
    civilian="牛奶",
    undercover="豆漿",
    civilian_synonyms=["鮮奶", "純牛奶"],
    undercover_synonyms=["豆奶"],
)


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, data: Any) -> None:
        self.sent.append(data)


async def _setup_4_player_game(
    *,
    ai_count: int = 1,
    enable_guess_word: bool = False,
    max_rounds: int = 5,
    camp_mode: CampMode = CampMode.GUARANTEE_AI_UNDERCOVER,
    db: Database | None = None,
    ws_manager: ConnectionManager | None = None,
    fuzzy_word_matcher: Any = None,
) -> GameEngine:
    config = RoomConfig(
        total_players=4,
        ai_count=ai_count,
        undercover_count=1,
        camp_mode=camp_mode,
        enable_guess_word=enable_guess_word,
        max_rounds=max_rounds,
    )
    engine = GameEngine(
        room_code="TEST",
        host_token="host_secret",
        projector_token="proj_secret",
        config=config,
        word_bank=[SAMPLE_PAIR],
        ws_manager=ws_manager,
        db=db,
        headless=True,
        rng=random.Random(42),
        fuzzy_word_matcher=fuzzy_word_matcher,
    )
    for i in range(4 - ai_count):
        await engine.add_human_player(f"真人{i + 1}")
    await engine.start_game(SAMPLE_PAIR)
    return engine


async def _speak_all_in_current_phase(engine: GameEngine, prefix: str = "好喝的飲品") -> None:
    step = 0
    while engine.phase in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
        speaker_id = engine.current_speaker_id
        assert speaker_id is not None
        step += 1
        ok, err = await engine.submit_speech(
            speaker_id, f"{prefix}_r{engine.round_num}_{step}_{speaker_id}"
        )
        assert ok, f"發言不應失敗：{err}"


# =============================================================================
# 1. 違規詞檢查與正規化測試
# =============================================================================


def test_validator_blocks_own_word_only() -> None:
    # 包含自己詞彙（含空白、標點與簡體變體）應被攔截
    assert validate_human_speech("早餐常喝牛奶", "牛奶")[0] is False
    assert validate_human_speech("冰的 牛！奶 很好喝", "牛奶")[0] is False
    assert validate_human_speech("我很喜歡豆浆", "豆漿")[0] is False

    # 單字重疊應放行（防誤殺）
    assert validate_human_speech("豆子磨出來的", "豆漿")[0] is True

    # 防側信道洩漏：真人提到對方詞彙不應被攔截
    assert validate_human_speech("我覺得有點像豆漿", "牛奶")[0] is True


def test_filter_ai_candidates_fallback_and_bounds() -> None:
    # chosen_index 含自己詞彙時，自動退回下一個合法候選句
    chosen = filter_ai_candidates(
        candidates=["喝牛奶長大", "冰的熱的都可以喝", "豆漿也很像"],
        chosen_index=0,
        own_word="牛奶",
        suspected_other_word="豆漿",
    )
    assert chosen == "冰的熱的都可以喝"

    # chosen_index 越界時不崩潰，仍會挑選合法句子
    chosen_oob = filter_ai_candidates(
        candidates=["早餐店買得到"],
        chosen_index=99,
        own_word="牛奶",
    )
    assert chosen_oob == "早餐店買得到"

    # 簡體與大陸用語淨化 + 自動避開自己先前重複講過的句子
    chosen_tc = filter_ai_candidates(
        candidates=["我平常都愛加配料", "我都爱加冰块和加小料"],
        chosen_index=0,
        own_word="牛奶",
        previous_own_speeches=["我平常都愛加配料"],
    )
    assert chosen_tc == "我都愛加冰塊和加配料"

    # 全數違規或過長回傳 None
    assert (
        filter_ai_candidates(
            candidates=["這是牛奶", "這是一句超級無敵霹靂長到超過限制的描述句子呢哈哈哈哈哈"],
            chosen_index=0,
            own_word="牛奶",
            max_length=20,
        )
        is None
    )


def test_exact_or_synonym_match() -> None:
    assert exact_or_synonym_match("牛奶", "牛奶", ["鮮奶"]) is True
    assert exact_or_synonym_match("鮮奶！", "牛奶", ["鮮奶"]) is True
    assert exact_or_synonym_match("鲜奶", "牛奶", ["鮮奶"]) is True
    assert exact_or_synonym_match("豆漿", "牛奶", ["鮮奶"]) is False


# =============================================================================
# 2. 陣營配置與 RoomConfig 驗證測試
# =============================================================================


def test_room_config_validation() -> None:
    with pytest.raises(ValueError):
        RoomConfig(total_players=4, ai_count=5, undercover_count=1)
    with pytest.raises(ValueError):
        RoomConfig(total_players=4, ai_count=1, undercover_count=2)
    with pytest.raises(ValueError):
        RoomConfig(
            total_players=4,
            ai_count=0,
            undercover_count=1,
            camp_mode=CampMode.GUARANTEE_AI_UNDERCOVER,
        )


async def test_guarantee_ai_undercover_mode() -> None:
    for seed in range(10):
        config = RoomConfig(
            total_players=6,
            ai_count=2,
            undercover_count=1,
            camp_mode=CampMode.GUARANTEE_AI_UNDERCOVER,
        )
        engine = GameEngine(
            room_code=f"R{seed}",
            host_token="h",
            projector_token="p",
            config=config,
            headless=True,
            rng=random.Random(seed),
        )
        for i in range(4):
            await engine.add_human_player(f"同學{i}")
        await engine.start_game(SAMPLE_PAIR)

        spies = [p for p in engine.players.values() if p.role == PlayerRole.UNDERCOVER]
        assert len(spies) == 1
        assert spies[0].is_ai is True


# =============================================================================
# 3. 完整 FSM 流程、違規重送、賽後猜 AI、揭曉與再開一局
# =============================================================================


async def test_full_game_civilian_win_and_restart() -> None:
    ws = ConnectionManager()
    engine = await _setup_4_player_game(
        ai_count=1, enable_guess_word=False, ws_manager=ws
    )
    assert engine.phase == GamePhase.SPEAKING
    assert engine.round_num == 1

    # 非當前發言者不可發言
    other_id = next(pid for pid in engine.players if pid != engine.current_speaker_id)
    with pytest.raises(GameEngineError):
        await engine.submit_speech(other_id, "搶話測試")

    # 若當前發言者為真人，測試違規詞不會消耗回合
    first_id = engine.current_speaker_id
    assert first_id is not None
    if not engine.players[first_id].is_ai:
        own_word = engine.players[first_id].word or ""
        ok, err = await engine.submit_speech(first_id, f"我直接說{own_word}")
        assert ok is False
        assert err is not None
        assert engine.current_speaker_id == first_id

    await _speak_all_in_current_phase(engine)
    assert engine.phase == GamePhase.VOTING

    # 找出臥底並全票投出
    spy = next(p for p in engine.players.values() if p.role == PlayerRole.UNDERCOVER)
    civilians = [p for p in engine.players.values() if p.role == PlayerRole.CIVILIAN]

    # 不可投給自己
    with pytest.raises(GameEngineError):
        await engine.submit_vote(spy.id, spy.id)

    for civ in civilians:
        await engine.submit_vote(civ.id, spy.id)
    # 臥底隨便投一位平民
    await engine.submit_vote(spy.id, civilians[0].id)

    assert engine.winner == WinnerSide.CIVILIAN_WIN
    assert engine.phase == GamePhase.POST_GAME_GUESS_AI

    # 加入觀眾並進行全班猜 AI
    spec = await engine.add_spectator("觀眾A")
    ai_id = engine.ai_players[0].id
    await engine.submit_ai_guess(civilians[0].id, ClientType.PLAYER, [ai_id], is_final=True)
    await engine.submit_ai_guess(spec.id, ClientType.SPECTATOR, [civilians[0].id], is_final=True)

    reveal = await engine.reveal_analysis()
    assert engine.phase == GamePhase.ANALYSIS_REVEAL
    assert reveal["turing_stats"]["total_voters"] == 2
    assert reveal["turing_stats"]["perfect_match_count"] == 1
    assert reveal["turing_stats"]["perfect_match_rate"] == 50.0

    # 猜 AI 排行榜：全中的玩家 10 + 10 分排第一，猜錯的觀眾 0 分
    board = reveal["turing_stats"]["leaderboard"]
    assert [r["guesser_id"] for r in board] == [civilians[0].id, spec.id]
    assert (board[0]["score"], board[0]["perfect"], board[0]["rank"]) == (20, True, 1)
    assert (board[1]["score"], board[1]["final_correct"], board[1]["rank"]) == (0, 0, 2)

    # 觀眾對局中每輪標中 AI 會加分，並記下最早標中的回合
    engine.ai_guesses.append(
        AIGuessRecord(
            guesser_id=spec.id,
            guesser_nickname=spec.nickname,
            guesser_type="spectator",
            round_num=1,
            is_final=False,
            guessed_ids=[ai_id],
            correct_count=1,
        )
    )
    spec_row = next(r for r in engine.compute_guess_leaderboard() if r["guesser_id"] == spec.id)
    assert (spec_row["score"], spec_row["round_points"], spec_row["first_hit_round"]) == (2, 2, 1)

    # 再開一局應保留真人玩家與觀眾並回到 LOBBY
    await engine.restart_to_lobby()
    assert engine.phase == GamePhase.LOBBY
    assert len(engine.human_players) == 3
    assert len(engine.spectators) == 1
    assert engine.winner is None


# =============================================================================
# 4. 平票 PK 與二次平票防死鎖測試
# =============================================================================


async def test_tie_breaking_and_second_tie_no_elimination() -> None:
    engine = await _setup_4_player_game(ai_count=0, camp_mode=CampMode.RANDOM)
    await _speak_all_in_current_phase(engine)
    assert engine.phase == GamePhase.VOTING

    p1, p2, p3, p4 = engine.ordered_players
    # 製造 2:2 平票 (p1 與 p2 各 2 票)
    await engine.submit_vote(p1.id, p2.id)
    await engine.submit_vote(p2.id, p1.id)
    await engine.submit_vote(p3.id, p1.id)
    await engine.submit_vote(p4.id, p2.id)

    assert engine.phase == GamePhase.TIE_BREAKING
    assert set(engine.tie_candidates) == {p1.id, p2.id}

    # 僅平票候選人進行 PK 發言
    await _speak_all_in_current_phase(engine, prefix="PK辯解")
    assert engine.phase == GamePhase.VOTING
    assert engine.is_tie_break_vote is True

    # 平票重投時禁止投給非候選人
    with pytest.raises(GameEngineError):
        await engine.submit_vote(p3.id, p4.id)

    # 再次投出 2:2 平票 -> 防死鎖：本輪無人出局並直接進入第 2 輪
    await engine.submit_vote(p1.id, p2.id)
    await engine.submit_vote(p2.id, p1.id)
    await engine.submit_vote(p3.id, p1.id)
    await engine.submit_vote(p4.id, p2.id)

    assert engine.phase == GamePhase.SPEAKING
    assert engine.round_num == 2
    assert len(engine.alive_players) == 4
    assert engine.last_round_result is not None
    assert engine.last_round_result.eliminated_player_id is None


# =============================================================================
# 5. 勝負條件與臥底猜詞翻盤測試
# =============================================================================


async def test_undercover_win_by_number_advantage() -> None:
    engine = await _setup_4_player_game(ai_count=1, enable_guess_word=False)
    spy = next(p for p in engine.players.values() if p.role == PlayerRole.UNDERCOVER)
    civilians = [p for p in engine.players.values() if p.role == PlayerRole.CIVILIAN]

    # 第 1 輪誤投平民 0 -> 剩 2 平民 vs 1 臥底，繼續第 2 輪
    await _speak_all_in_current_phase(engine)
    for p in engine.alive_players:
        target = civilians[0].id if p.id != civilians[0].id else civilians[1].id
        await engine.submit_vote(p.id, target)
    assert engine.phase == GamePhase.SPEAKING
    assert engine.round_num == 2

    # 第 2 輪誤投平民 1 -> 剩 1 平民 vs 1 臥底 -> 臥底勝利！
    await _speak_all_in_current_phase(engine)
    for p in engine.alive_players:
        target = civilians[1].id if p.id != civilians[1].id else spy.id
        await engine.submit_vote(p.id, target)
    assert engine.winner == WinnerSide.UNDERCOVER_WIN
    assert engine.phase == GamePhase.POST_GAME_GUESS_AI


async def test_undercover_win_by_max_rounds() -> None:
    engine = await _setup_4_player_game(
        ai_count=0, camp_mode=CampMode.RANDOM, max_rounds=2
    )
    p1, p2, p3, p4 = engine.ordered_players

    for _ in range(2):
        await _speak_all_in_current_phase(engine)
        # 第一次平票
        await engine.submit_vote(p1.id, p2.id)
        await engine.submit_vote(p2.id, p1.id)
        await engine.submit_vote(p3.id, p1.id)
        await engine.submit_vote(p4.id, p2.id)
        # PK 發言
        await _speak_all_in_current_phase(engine, prefix="PK")
        # 第二次仍平票（無人出局）
        await engine.submit_vote(p1.id, p2.id)
        await engine.submit_vote(p2.id, p1.id)
        await engine.submit_vote(p3.id, p1.id)
        await engine.submit_vote(p4.id, p2.id)

    assert engine.winner == WinnerSide.UNDERCOVER_WIN
    assert engine.phase == GamePhase.POST_GAME_GUESS_AI


async def test_guess_word_flip_win_with_fuzzy_matcher() -> None:
    async def mock_fuzzy_matcher(guess: str, target: str) -> tuple[bool, str]:
        return (guess == "乳製品牛奶" and target == "牛奶", "語意等同牛奶")

    engine = await _setup_4_player_game(
        ai_count=1,
        enable_guess_word=True,
        fuzzy_word_matcher=mock_fuzzy_matcher,
    )
    await _speak_all_in_current_phase(engine)

    spy = next(p for p in engine.players.values() if p.role == PlayerRole.UNDERCOVER)
    civilians = [p for p in engine.players.values() if p.role == PlayerRole.CIVILIAN]
    for civ in civilians:
        await engine.submit_vote(civ.id, spy.id)
    await engine.submit_vote(spy.id, civilians[0].id)

    assert engine.phase == GamePhase.GUESS_WORD
    assert engine.guessing_player_id == spy.id

    res = await engine.submit_guess_word(spy.id, "乳製品牛奶")
    assert res.is_match is True
    assert engine.winner == WinnerSide.UNDERCOVER_WIN
    assert engine.phase == GamePhase.POST_GAME_GUESS_AI


async def test_guess_word_fail_gives_civilian_win() -> None:
    engine = await _setup_4_player_game(ai_count=1, enable_guess_word=True)
    await _speak_all_in_current_phase(engine)

    spy = next(p for p in engine.players.values() if p.role == PlayerRole.UNDERCOVER)
    civilians = [p for p in engine.players.values() if p.role == PlayerRole.CIVILIAN]
    for civ in civilians:
        await engine.submit_vote(civ.id, spy.id)
    await engine.submit_vote(spy.id, civilians[0].id)

    assert engine.phase == GamePhase.GUESS_WORD
    res = await engine.fail_guess_word()
    assert res.is_match is False
    assert engine.winner == WinnerSide.CIVILIAN_WIN


# =============================================================================
# 6. 主控台救場、權限隔離、Token 驗證與 SQLite 持久化測試
# =============================================================================


async def test_privacy_filtering_and_host_rescue(tmp_path: Path) -> None:
    db = Database(tmp_path / "test_game.db")
    await db.connect()
    ws = ConnectionManager()

    try:
        settings = Settings(database_path=str(tmp_path / "test_game.db"))
        manager = RoomManager(settings=settings, ws_manager=ws, db=db)
        config = RoomConfig(
            total_players=4,
            ai_count=1,
            undercover_count=1,
            camp_mode=CampMode.GUARANTEE_AI_UNDERCOVER,
            enable_guess_word=False,
        )
        engine, join_url, qr_base64 = await manager.create_room(
            config=config,
            public_base_url="https://demo.trycloudflare.com",
            headless=True,
        )
        assert join_url == f"https://demo.trycloudflare.com/?room={engine.room_code}"
        assert qr_base64.startswith("data:image/png;base64,")

        p1 = await engine.add_human_player("小明")
        p2 = await engine.add_human_player("小美")
        p3 = await engine.add_human_player("阿強")
        p_kick = await engine.add_spectator("觀眾小王")

        # 驗證 Token 權限隔離
        assert manager.verify_token(engine.room_code, ClientType.HOST, engine.host_token) == "host"
        assert manager.verify_token(engine.room_code, ClientType.HOST, "wrong") is None
        assert (
            manager.verify_token(engine.room_code, ClientType.PROJECTOR, engine.projector_token)
            == "projector"
        )
        assert (
            manager.verify_token(engine.room_code, ClientType.PLAYER, p1.session_token) == p1.id
        )
        assert (
            manager.verify_token(engine.room_code, ClientType.SPECTATOR, p_kick.session_token)
            == p_kick.id
        )

        # 連接 Fake WebSockets
        ws_player = FakeWebSocket()
        ws_spec = FakeWebSocket()
        ws_proj = FakeWebSocket()
        ws_host = FakeWebSocket()
        ws.connect(engine.room_code, ws_player, ClientType.PLAYER, p1.id)
        ws.connect(engine.room_code, ws_spec, ClientType.SPECTATOR, p_kick.id)
        ws.connect(engine.room_code, ws_proj, ClientType.PROJECTOR, "projector")
        ws.connect(engine.room_code, ws_host, ClientType.HOST, "host")

        await engine.start_game(SAMPLE_PAIR)

        # 驗證快照嚴格隱藏敏感欄位
        player_snap = engine.build_state_snapshot(ClientType.PLAYER, p1.id)
        assert all("is_ai" not in pl for pl in player_snap["players"])
        assert all("role" not in pl for pl in player_snap["players"])
        assert all("word" not in pl for pl in player_snap["players"])
        assert player_snap["me"]["my_word"] == p1.word

        spec_snap = engine.build_state_snapshot(ClientType.SPECTATOR, p_kick.id)
        assert all("is_ai" not in pl for pl in spec_snap["players"])
        assert "word_pair" not in spec_snap

        proj_snap = engine.build_state_snapshot(ClientType.PROJECTOR, "projector")
        assert all("is_ai" not in pl for pl in proj_snap["players"])
        assert "ai_traces" not in proj_snap

        host_snap = engine.build_state_snapshot(ClientType.HOST, "host")
        assert any(pl["is_ai"] is True for pl in host_snap["players"])
        assert host_snap["word_pair"]["civilian"] == "牛奶"

        # 觀眾在對局中即時猜 AI（is_final=False）
        ai_player = engine.ai_players[0]
        await engine.submit_ai_guess(
            p_kick.id, ClientType.SPECTATOR, [ai_player.id], is_final=False
        )

        # 主控台救場：跳過目前發言者
        await engine.skip_current_speaker()
        assert engine.speeches[-1].is_timeout is True

        # 寫入一筆 AI 思考軌跡與說謊探測分數，驗證 SQLite 完整落盤
        decision = AISpeechDecision(
            observed_clues="大家說白色飲品",
            self_suspicion_score=0.8,
            suspected_civilian_word="牛奶",
            suspected_undercover_ids=[],
            strategy="active_deception",
            deception_intent=0.9,
            thinking_summary="大家說動物身上來的，我可能拿到豆漿，只好假裝是牛奶",
            candidates=["牛身上來的", "冰的熱的都能喝"],
            chosen_index=0,
        )
        await engine.record_ai_trace(
            AITraceRecord(
                round_num=1,
                player_id=ai_player.id,
                speech_id=engine.speeches[-1].id,
                decision=decision,
                final_speech="牛身上來的",
            )
        )
        await engine.record_lie_score(
            round_num=1,
            player_id=ai_player.id,
            speech_id=engine.speeches[-1].id,
            result=LieScoreResult(
                score=88.5,
                level="HIGH",
                mode="cot_audit",
                contradiction_score=95.0,
                drift_score=60.0,
                cot_gap_score=90.0,
                explanation="詞彙為豆漿卻描述牛身上來的，且思考鏈明確顯示刻意偽裝。",
            ),
        )

        bundle = await db.get_room_bundle(engine.room_code)
        assert bundle is not None
        assert bundle["room"]["room_code"] == engine.room_code
        assert len(bundle["players"]) == 4
        assert len(bundle["speeches"]) >= 1
        assert len(bundle["ai_traces"]) == 1
        assert len(bundle["lie_scores"]) == 1
        assert len(bundle["ai_guesses"]) == 1
        assert bundle["ai_guesses"][0]["round_num"] == 1
        assert bundle["ai_guesses"][0]["is_final"] == 0

        # 測試動態更新 Tunnel URL 重繪 QR Code
        new_url, new_qr = manager.update_room_public_url(
            engine.room_code, "https://new-tunnel.trycloudflare.com"
        )
        assert new_url == f"https://new-tunnel.trycloudflare.com/?room={engine.room_code}"
        assert new_qr.startswith("data:image/png;base64,")

        # 測試 Lobby 踢人
        await engine.restart_to_lobby()
        await engine.kick_player(p3.id)
        assert p3.id not in engine.players
        assert p2.id in engine.players
    finally:
        await db.close()


# =============================================================================
# 7. 真實計時器回歸測試：超時自動推進、二次平票不卡死、玩家/觀眾拆算與永久歸檔
# =============================================================================


async def test_real_timer_timeout_and_second_tie_never_hang(tmp_path: Path) -> None:
    """驗證非 headless 模式下，真實 asyncio 計時器不會因自取消而卡死。"""
    import asyncio

    db = Database(tmp_path / "timer_test.db")
    await db.connect()

    async def slow_hanging_ai(eng: GameEngine, player: Any) -> None:
        # 模擬 AI 冷啟動或卡頓很久（超過發言超時）
        await asyncio.sleep(10.0)

    try:
        config = RoomConfig(
            total_players=4,
            ai_count=1,
            undercover_count=1,
            camp_mode=CampMode.GUARANTEE_AI_UNDERCOVER,
            speak_timeout_sec=5,  # 會由下方覆寫縮短加速測試
            vote_timeout_sec=5,
            tie_speak_timeout_sec=5,
            enable_guess_word=False,
        )
        engine = GameEngine(
            room_code="TIME",
            host_token="h",
            projector_token="p",
            config=config,
            word_bank=[SAMPLE_PAIR],
            db=db,
            headless=False,
            rng=random.Random(9),
            ai_speech_hook=slow_hanging_ai,
        )
        # 縮短所有真實計時器至極短時間以驗證真實 async callback 執行鏈
        engine.assigning_delay_sec = 0.05
        engine.reading_buffer_sec = 0.05
        engine.round_result_delay_sec = 0.05
        engine.config.speak_timeout_sec = 1  # 會在下方手動以 0.15s 測試
        engine.exports_dir = tmp_path / "exports"
        await engine._persist_room()

        await engine.add_human_player("玩家甲")
        await engine.add_human_player("玩家乙")
        await engine.add_human_player("玩家丙")
        spec = await engine.add_spectator("觀眾丁")

        await engine.start_game(SAMPLE_PAIR)
        assert engine.phase == GamePhase.ASSIGNING

        # 1. 等待 ASSIGNING 計時器自動推進至 SPEAKING
        await asyncio.sleep(0.15)
        assert engine.phase == GamePhase.SPEAKING

        # 2. 驗證發言超時回呼能順利推進（不會自取消卡死！）
        first_speaker = engine.current_speaker_id
        assert first_speaker is not None
        engine._schedule_timer(0.05, engine._on_speak_timeout, expected_speaker=first_speaker)
        await asyncio.sleep(0.15)
        assert engine.current_speaker_id != first_speaker
        assert engine.speeches[-1].is_timeout is True

        # 其餘人快速發言完畢，等 reading_buffer 自動進 VOTING
        sp_seq = 0
        while engine.phase == GamePhase.SPEAKING and engine.current_speaker_id is not None:
            sp_seq += 1
            ok, err = await engine.submit_speech(
                engine.current_speaker_id, f"喝起來順口_{sp_seq}"
            )
            assert ok, err
        await asyncio.sleep(0.15)
        assert engine.phase == GamePhase.VOTING

        # 3. 製造第 1 次平票 -> PK -> 第 2 次平票 -> ROUND_RESULT 計時器自動進入第 2 輪！
        p1, p2, p3, p4 = engine.ordered_players
        await engine.submit_vote(p1.id, p2.id)
        await engine.submit_vote(p2.id, p1.id)
        await engine.submit_vote(p3.id, p1.id)
        await engine.submit_vote(p4.id, p2.id)
        assert engine.phase == GamePhase.TIE_BREAKING

        while engine.phase == GamePhase.TIE_BREAKING and engine.current_speaker_id is not None:
            sp_seq += 1
            ok, err = await engine.submit_speech(
                engine.current_speaker_id, f"PK補充說明_{sp_seq}"
            )
            assert ok, err
        await asyncio.sleep(0.15)
        assert engine.phase == GamePhase.VOTING
        assert engine.is_tie_break_vote is True

        await engine.submit_vote(p1.id, p2.id)
        await engine.submit_vote(p2.id, p1.id)
        await engine.submit_vote(p3.id, p1.id)
        await engine.submit_vote(p4.id, p2.id)
        assert engine.phase == GamePhase.ROUND_RESULT

        # 關鍵驗證：ROUND_RESULT 過場計時器必須自動進入第 2 輪 SPEAKING，不可卡住！
        await asyncio.sleep(0.15)
        assert engine.phase == GamePhase.SPEAKING
        assert engine.round_num == 2

        # 4. 驗證玩家 vs 觀眾分開統計與永久歸檔
        await engine.start_post_game_guess_ai()
        ai_id = engine.ai_players[0].id
        human_0 = engine.human_players[0]
        await engine.submit_ai_guess(human_0.id, ClientType.PLAYER, [ai_id], is_final=True)
        await engine.submit_ai_guess(spec.id, ClientType.SPECTATOR, [human_0.id], is_final=True)

        reveal = await engine.reveal_analysis()
        turing = reveal["turing_stats"]
        assert turing["players_only"]["total_voters"] == 1
        assert turing["players_only"]["perfect_match_rate"] == 100.0
        assert turing["spectators_only"]["total_voters"] == 1
        assert turing["spectators_only"]["perfect_match_rate"] == 0.0

        # 確認已自動落盤至 SQLite game_archives 與 JSON 匯出檔
        archives = await db.list_game_archives()
        assert len(archives) == 1
        assert engine.last_export_path is not None
        assert Path(engine.last_export_path).exists()
        engine.cleanup()
    finally:
        await db.close()


async def test_avatar_preference_and_assignment() -> None:
    """選角色：大廳只有本人看得到偏好；開局後每人都有角色，6 人以內不重複。"""
    engine = GameEngine(
        room_code="AVTR",
        host_token="h",
        projector_token="p",
        config=RoomConfig(total_players=6, ai_count=3, undercover_count=1),
        headless=True,
        rng=random.Random(3),
    )
    a = await engine.add_human_player("阿明")
    b = await engine.add_human_player("小美")
    c = await engine.add_human_player("小華")

    await engine.set_avatar_preference(a.id, "fox")
    await engine.set_avatar_preference(b.id, "fox")  # 撞角色：開局隨機決定誰拿到
    with pytest.raises(GameEngineError):
        await engine.set_avatar_preference(a.id, "dragon")
    ai_id = engine.ai_players[0].id
    with pytest.raises(GameEngineError):
        await engine.set_avatar_preference(ai_id, "pig")

    # 大廳：本人看得到自己的偏好，別人的不公開（玩家、投影幕都一樣）
    snap = engine.build_state_snapshot(ClientType.PLAYER, a.id)
    assert snap["me"]["avatar_pref"] == "fox"
    assert [p["avatar"] for p in snap["players"]] == ["fox", None, None]
    proj = engine.build_state_snapshot(ClientType.PROJECTOR, "projector")
    assert all(p["avatar"] is None for p in proj["players"])

    await engine.start_game(WordPair(id="w01", civilian="牛奶", undercover="豆漿"))
    avatars = {p.id: p.avatar for p in engine.players.values()}
    assert set(avatars.values()) <= set(AVATAR_IDS)
    assert len(set(avatars.values())) == 6  # 6 人 6 種，不重複
    assert [avatars[a.id], avatars[b.id]].count("fox") == 1  # 兩人搶同一隻，只有一人拿到
    assert avatars[c.id] is not None  # 沒選的人也會分到
    game_snap = engine.build_state_snapshot(ClientType.PLAYER, a.id)
    assert {p["id"]: p["avatar"] for p in game_snap["players"]} == avatars

    with pytest.raises(GameEngineError):
        await engine.set_avatar_preference(a.id, "pig")  # 開局後不能換


async def test_avatar_assignment_allows_repeats_above_six_players() -> None:
    engine = GameEngine(
        room_code="AVT8",
        host_token="h",
        projector_token="p",
        config=RoomConfig(total_players=8, ai_count=6, undercover_count=2),
        headless=True,
        rng=random.Random(4),
    )
    await engine.add_human_player("阿明")
    await engine.add_human_player("小美")
    await engine.start_game(WordPair(id="w01", civilian="牛奶", undercover="豆漿"))
    counts = Counter(p.avatar for p in engine.players.values())
    assert set(counts) <= set(AVATAR_IDS)
    assert max(counts.values()) <= 2  # 8 人：每個角色最多 2 位
