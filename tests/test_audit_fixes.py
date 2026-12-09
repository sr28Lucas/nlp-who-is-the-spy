"""審查報告修復項目回歸測試：DB 複合主鍵遷移、防劇透大廳、語意驗證、反雪崩、測謊公式與賽評。"""

from __future__ import annotations

import asyncio
import random
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai.agent import AIPlayerAgent
from app.ai.analyzer import AIHighlight, PostGameAnalyzer, PostGameReport
from app.ai.lie_detector import (
    CoTGapJudgeOutput,
    SpeechOnlyDetector,
    SpeechOnlyJudgeOutput,
    ThinkingAuditDetector,
)
from app.ai.llm_provider import BaseLLMProvider, LLMProviderError, _inline_json_schema_refs
from app.config import Settings, detect_cli_port
from app.core.game_engine import GameEngine, GameEngineError
from app.core.validator import (
    char_bigram_jaccard,
    filter_ai_candidates,
    replace_player_ids_with_nicknames,
    to_traditional_chinese,
    validate_human_speech,
)
from app.main import create_app
from app.models.database import Database
from app.models.schemas import (
    AISpeechDecision,
    CampMode,
    ClientType,
    GamePhase,
    LieScoreResult,
    PlayerInternal,
    RoomConfig,
    SpeechEvalContext,
    SpeechRecord,
    WordPair,
)
from scripts.batch_sim import (
    DryRunMockProvider,
    SampleEvalPoint,
    compute_binary_metrics,
    run_batch_simulation,
)


class _CustomMockProvider(BaseLLMProvider):
    provider_name = "mock"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[Any],
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> Any:
        self.calls.append(
            {
                "kind": "structured",
                "schema": schema.__name__,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
            }
        )
        return self._handler(schema, system_prompt, user_prompt, len(self.calls))

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> str:
        self.calls.append({"kind": "text", "user_prompt": user_prompt})
        return "平常很常看到"


# =============================================================================
# 1. Validator: 繁簡轉換防誤傷、中文緊鄰 p_X 替換、同義詞與近義複讀
# =============================================================================


def test_validator_traditional_chinese_and_chinese_adjacent_ids() -> None:
    # 不可誤傷正確繁體字
    assert to_traditional_chinese("前面的人說裡面有卡路里，畫面很有趣") == (
        "前面的人說裡面有卡路里，畫面很有趣"
    )
    # 正確轉換詞組與簡體字
    assert to_traditional_chinese("泡面配视频软件在晚高峰很常见") == (
        "泡麵配影片軟體在下班尖峰很常見"
    )

    # 中文無空白緊鄰 p_X 仍能正確替換
    cleaned = replace_player_ids_with_nicknames(
        "我覺得p_4很可疑，剛剛P_1跟p_10都在裝傻",
        {"p_1": "阿傑", "p_4": "冬瓜茶", "p_10": "小魚"},
    )
    assert cleaned == "我覺得冬瓜茶很可疑，剛剛阿傑跟小魚都在裝傻"


def test_validator_synonyms_and_near_duplicate_jaccard() -> None:
    # 己方同義詞應被攔截，但對方詞彙不應被攔截（防側信道洩漏）
    ok_syn, err_syn = validate_human_speech(
        "下午常買一杯珍奶喝", "珍珠奶茶", own_synonyms=["珍奶", "波霸奶茶"]
    )
    assert ok_syn is False
    assert err_syn is not None

    ok_other, _ = validate_human_speech(
        "有人說像拿鐵咖啡", "珍珠奶茶", own_synonyms=["珍奶", "波霸奶茶"]
    )
    assert ok_other is True

    # 字元 2-gram Jaccard 攔截一字微調複讀（8 字改 1 字為 5/9 ≈ 0.556 >= 0.50）
    assert char_bigram_jaccard("真的很少人會買啊", "真的超少人會買啊") >= 0.50
    chosen = filter_ai_candidates(
        candidates=["喝珍奶很爽", "真的超少人會買啊", "冰冰甜甜的飲料"],
        chosen_index=0,
        own_word="珍珠奶茶",
        own_synonyms=["珍奶"],
        previous_speeches=["真的很少人會買啊"],
    )
    assert chosen == "冰冰甜甜的飲料"


# =============================================================================
# 2. SQLite 複合主鍵跨房隔離與舊表無損遷移
# =============================================================================


async def test_database_composite_pk_and_legacy_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # 建立舊版單欄主鍵 Schema 與一筆歷史歸檔
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE rooms (
            room_code TEXT PRIMARY KEY, host_token TEXT NOT NULL, projector_token TEXT NOT NULL,
            config_json TEXT NOT NULL, civilian_word TEXT, undercover_word TEXT, winner TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE players (
            id TEXT PRIMARY KEY, room_code TEXT NOT NULL, nickname TEXT NOT NULL, seat_index INTEGER NOT NULL,
            is_ai INTEGER NOT NULL, role TEXT, word TEXT, is_alive INTEGER NOT NULL,
            session_token TEXT NOT NULL, style_tag TEXT
        );
        CREATE TABLE speeches (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_code TEXT NOT NULL, round_num INTEGER NOT NULL,
            player_id TEXT NOT NULL, nickname TEXT NOT NULL, content TEXT NOT NULL,
            is_tie_break INTEGER NOT NULL DEFAULT 0, is_timeout INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE votes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_code TEXT NOT NULL, round_num INTEGER NOT NULL,
            voter_id TEXT NOT NULL, target_id TEXT NOT NULL, is_tie_break INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE ai_traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_code TEXT NOT NULL, round_num INTEGER NOT NULL,
            player_id TEXT NOT NULL, speech_id INTEGER, thinking_json TEXT NOT NULL,
            strategy TEXT NOT NULL, deception_intent REAL NOT NULL, final_speech TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE lie_scores (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_code TEXT NOT NULL, round_num INTEGER NOT NULL,
            player_id TEXT NOT NULL, speech_id INTEGER, mode TEXT NOT NULL, score REAL NOT NULL,
            level TEXT NOT NULL, contradiction_score REAL NOT NULL, drift_score REAL NOT NULL,
            cot_gap_score REAL, explanation TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE ai_guesses (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_code TEXT NOT NULL, round_num INTEGER NOT NULL,
            is_final INTEGER NOT NULL DEFAULT 0, guesser_id TEXT NOT NULL, guesser_nickname TEXT NOT NULL,
            guesser_type TEXT NOT NULL, guessed_ids_json TEXT NOT NULL, correct_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE game_archives (
            archive_id TEXT PRIMARY KEY, room_code TEXT NOT NULL, game_number INTEGER NOT NULL,
            winner TEXT, civilian_word TEXT, undercover_word TEXT, payload_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        INSERT INTO rooms VALUES ('RM01', 'h1', 'p1', '{}', '牛奶', '豆漿', 'CIVILIAN_WIN', '2026-01-01');
        INSERT INTO players VALUES ('p_1', 'RM01', '阿傑', 1, 0, 'civilian', '牛奶', 1, 'tok1', NULL);
        INSERT INTO game_archives VALUES ('arch_keep', 'RM01', 1, 'CIVILIAN_WIN', '牛奶', '豆漿', '{}', '2026-01-01');
        """
    )
    conn.close()

    db = Database(db_path)
    await db.connect()
    try:
        # 舊資料與歸檔必須完好保留
        archives = await db.list_game_archives()
        assert len(archives) == 1
        assert archives[0]["archive_id"] == "arch_keep"

        # 第二個房間同樣使用 p_1 絕不可覆蓋第一個房間！
        await db.save_room("RM02", "h2", "p2", RoomConfig())
        await db.upsert_player(
            "RM02", PlayerInternal(id="p_1", nickname="小魚", seat_index=1, session_token="tok2")
        )
        await db.save_speech(
            "RM02",
            SpeechRecord(round_num=1, player_id="p_1", nickname="小魚", content="早安測試"),
            game_number=2,
        )

        # save_room 可以把 winner 清回 NULL
        await db.save_room("RM01", "h1", "p1", RoomConfig(), winner=None)

        b1 = await db.get_room_bundle("RM01")
        b2 = await db.get_room_bundle("RM02")
        assert b1 is not None and b2 is not None
        assert b1["room"]["winner"] is None
        assert len(b1["players"]) == 1 and b1["players"][0]["nickname"] == "阿傑"
        assert len(b2["players"]) == 1 and b2["players"][0]["nickname"] == "小魚"
        assert b2["speeches"][0]["game_number"] == 2

        await db.delete_player("RM02", "p_1")
        b2_after = await db.get_room_bundle("RM02")
        assert b2_after is not None and len(b2_after["players"]) == 0
    finally:
        await db.close()


# =============================================================================
# 3. 圖靈防洩漏大廳、真人 TYPING 雙向廣播與重連離線保護
# =============================================================================


def test_lobby_anonymization_and_human_typing_broadcast(tmp_path: Path) -> None:
    settings = Settings(database_path=str(tmp_path / "turing.db"), offline_mode=True)
    app = create_app(settings=settings, enable_auto_warmup=False)
    with TestClient(app) as client:
        room = client.post(
            "/api/rooms",
            json={"config": {"total_players": 4, "ai_count": 2, "undercover_count": 1}},
        ).json()
        code = room["room_code"]
        host_token = room["host_token"]
        proj_token = room["projector_token"]

        engine = client.app.state.container.room_manager.get_room(code)
        assert engine is not None
        engine.headless = True
        engine.ai_speech_hook = None
        engine.ai_vote_hook = None

        # 0 真人時：投影幕必須看到 0 位玩家，不可洩漏 2 位 AI 暱稱！
        proj_snap0 = engine.build_state_snapshot(ClientType.PROJECTOR, "projector")
        assert proj_snap0["lobby_anonymized"] is True
        assert len(proj_snap0["players"]) == 0
        assert proj_snap0["config_public"]["max_human_slots"] == 2

        # 加入 2 名真人
        p1 = client.post(f"/api/rooms/{code}/join", json={"nickname": "小明", "role": "player"}).json()
        p2 = client.post(f"/api/rooms/{code}/join", json={"nickname": "小美", "role": "player"}).json()

        # LOBBY 中：玩家只看得到自己的真實暱稱，其餘為匿名；主持人看到全員 4 位含 AI
        p1_snap = engine.build_state_snapshot(ClientType.PLAYER, p1["player_id"])
        assert p1_snap["lobby_anonymized"] is True
        assert len(p1_snap["players"]) == 2
        names_p1 = [pl["nickname"] for pl in p1_snap["players"]]
        assert "小明" in names_p1
        assert "小美" not in names_p1

        host_snap = engine.build_state_snapshot(ClientType.HOST, "host")
        assert host_snap["lobby_anonymized"] is False
        assert len(host_snap["players"]) == 4

        # 開局後所有 4 位真實暱稱同時揭曉，並測試真人送出 TYPING 廣播 PLAYER_TYPING
        with (
            client.websocket_connect(f"/ws/{code}?token={host_token}&client_type=host") as ws_host,
            client.websocket_connect(f"/ws/{code}?token={proj_token}&client_type=projector") as ws_proj,
            client.websocket_connect(
                f"/ws/{code}?token={p1['session_token']}&client_type=player"
            ) as ws_p1,
            client.websocket_connect(
                f"/ws/{code}?token={p2['session_token']}&client_type=player"
            ) as ws_p2,
        ):
            ws_host.send_json({"type": "HOST_ACTION", "payload": {"action": "START"}})
            # 確保切到發言階段，把當前發言者指向 p1 測試 TYPING
            for _ in range(15):
                msg = ws_proj.receive_json()
                if msg["type"] == "FULL_STATE_SYNC" and msg["payload"]["phase"] == "SPEAKING":
                    assert msg["payload"]["lobby_anonymized"] is False
                    assert len(msg["payload"]["players"]) == 4
                    break

            engine.current_speaker_id = p1["player_id"]
            ws_p1.send_json({"type": "TYPING", "payload": {}})
            got_typing = False
            for _ in range(10):
                evt = ws_proj.receive_json()
                if evt["type"] == "PLAYER_TYPING" and evt["payload"]["player_id"] == p1["player_id"]:
                    assert evt["payload"]["nickname"] == "小明"
                    got_typing = True
                    break
            assert got_typing is True
            # 保持 ws_p2 參考
            assert ws_p2 is not None


# =============================================================================
# 4. 反雪崩護欄、speech_id 精確落盤、等待背景測謊、CoT-Audit 公式與賽評防幻覺
# =============================================================================


async def test_anti_cascade_guardrail_and_speech_id_persistence(tmp_path: Path) -> None:
    db = Database(tmp_path / "ai_trace.db")
    await db.connect()
    try:
        pair = WordPair(
            id="w01",
            category="飲品",
            civilian="牛奶",
            undercover="豆漿",
            civilian_synonyms=["鮮奶"],
            undercover_synonyms=["豆奶"],
        )
        engine = GameEngine(
            room_code="ANTI",
            host_token="h",
            projector_token="p",
            config=RoomConfig(total_players=4, ai_count=4, undercover_count=1, camp_mode=CampMode.ALL_AI),
            word_bank=[pair],
            db=db,
            headless=True,
            rng=random.Random(3),
        )
        await engine._persist_room()

        # 模擬第 1 位發言者無理選擇 active_deception -> 護欄必須要求重試並修正！
        def _handler(schema: Any, sys_p: str, usr_p: str, call_idx: int) -> Any:
            if schema is AISpeechDecision:
                if call_idx == 1:
                    return AISpeechDecision(
                        observed_clues="還沒有人發言",
                        self_suspicion_score=0.5,
                        suspected_civilian_word="尚無法判斷",
                        strategy="active_deception",
                        deception_intent=0.8,
                        thinking_summary="先亂說謊看看",
                        candidates=["亂編的特徵"],
                        chosen_index=0,
                    )
                return AISpeechDecision(
                    observed_clues="我是首位發言者",
                    self_suspicion_score=0.15,
                    suspected_civilian_word="尚無法判斷",
                    strategy="safe_overlap",
                    deception_intent=0.1,
                    thinking_summary="剛開局還不確定，先講自然特徵",
                    candidates=["早上常喝的白色飲品"],
                    chosen_index=0,
                )
            raise AssertionError(schema)

        mock = _CustomMockProvider(_handler)
        agent = AIPlayerAgent(player_provider_override=mock, analyzer_provider_override=mock)
        await engine.start_game(pair)
        first_ai = engine.players[engine.current_speaker_id or ""]

        decision, speech_text = await agent.decide_speech(engine, first_ai)
        assert decision.strategy != "active_deception"
        assert len(mock.calls) == 2

        # 透過 submit_speech(..., ai_trace=...) 驗證 SQLite ai_traces.speech_id 不為 NULL
        from app.models.schemas import AITraceRecord

        trace = AITraceRecord(
            round_num=engine.round_num,
            player_id=first_ai.id,
            decision=decision,
            final_speech=speech_text,
        )
        ok, err = await engine.submit_speech(first_ai.id, speech_text, ai_trace=trace)
        assert ok, err
        assert trace.speech_id is not None

        bundle = await db.get_room_bundle("ANTI")
        assert bundle is not None
        assert len(bundle["ai_traces"]) == 1
        assert bundle["ai_traces"][0]["speech_id"] == trace.speech_id
    finally:
        await db.close()


async def test_cot_audit_max_formula_and_reveal_waits_for_scoring(tmp_path: Path) -> None:
    # 1. 表面完美無破綻 (c=0, d=0) 但內心蓄意欺騙 (cot_gap=85) -> CoT-Audit 必須亮 HIGH 紅燈 (68.0)
    def _handler(schema: Any, sys_p: str, usr_p: str, _idx: int) -> Any:
        if schema is SpeechOnlyJudgeOutput:
            return SpeechOnlyJudgeOutput(contradiction_score=0.0, drift_score=0.0, explanation="表面無破綻")
        if schema is CoTGapJudgeOutput:
            return CoTGapJudgeOutput(cot_gap_score=85.0, explanation="內心蓄意說謊偽裝")
        raise AssertionError(schema)

    mock = _CustomMockProvider(_handler)
    s_det = SpeechOnlyDetector(provider=mock)
    c_det = ThinkingAuditDetector(provider=mock, speech_only_detector=s_det)
    ctx = SpeechEvalContext(
        room_code="C1",
        round_num=2,
        player_id="p_1",
        is_ai=True,
        assigned_word="豆漿",
        public_speech="早餐店常看到",
        previous_speeches=["冰的熱的都可以"],
        thinking_summary="我一定是臥底，故意說牛奶的場景來騙平民",
    )
    base = await s_det.evaluate(ctx)
    cot = await c_det.evaluate_with_baseline(ctx, base)
    assert base.score == 0.0 and base.level == "LOW"
    assert cot.score == 68.0 and cot.level == "HIGH"

    # 2. reveal_analysis 必須等待進行中的背景測謊完成，且 LOBBY 不可誤觸
    engine = GameEngine(
        room_code="WAIT",
        host_token="h",
        projector_token="p",
        config=RoomConfig(total_players=4, ai_count=1, undercover_count=1, enable_guess_word=False),
        headless=False,
        rng=random.Random(1),
    )
    with pytest.raises(GameEngineError):
        await engine.reveal_analysis()
    with pytest.raises(GameEngineError):
        await engine.start_post_game_guess_ai()

    async def slow_scorer(eng: GameEngine, player: Any, speech: SpeechRecord) -> None:
        await asyncio.sleep(0.12)
        await eng.record_lie_score(
            speech.round_num,
            player.id,
            speech.id,
            LieScoreResult(
                score=72.0,
                level="HIGH",
                mode="speech_only",
                contradiction_score=72.0,
                drift_score=0.0,
                explanation="延遲完成測試",
            ),
        )

    engine.speech_scored_hook = slow_scorer
    engine.exports_dir = tmp_path / "exports"
    engine.assigning_delay_sec = 0.01
    for i in range(3):
        await engine.add_human_player(f"人{i}")
    await engine.start_game(
        WordPair(id="w01", civilian="牛奶", undercover="豆漿")
    )
    await asyncio.sleep(0.05)
    assert engine.phase == GamePhase.SPEAKING
    sid = engine.current_speaker_id
    assert sid is not None
    await engine.submit_speech(sid, "早餐店常買")
    # 立刻揭曉：必須自動等到 slow_scorer 寫入 lie_scores！
    reveal = await engine.reveal_analysis()
    assert len(reveal["lie_scores"]) == 1
    assert reveal["lie_scores"][0]["score"] == 72.0
    engine.cleanup()


async def test_post_game_analyzer_true_role_labels_and_fallback_flag() -> None:
    engine = GameEngine(
        room_code="ANLZ",
        host_token="h",
        projector_token="p",
        config=RoomConfig(total_players=4, ai_count=2, undercover_count=1, camp_mode=CampMode.GUARANTEE_AI_UNDERCOVER),
        headless=True,
        rng=random.Random(5),
    )
    await engine.add_human_player("阿明")
    await engine.add_human_player("小美")
    await engine.start_game(WordPair(id="w01", civilian="牛奶", undercover="豆漿"))

    def _ok_handler(schema: Any, sys_p: str, usr_p: str, _idx: int) -> Any:
        assert "true_role_label" in usr_p
        assert "真實身分：臥底" in usr_p
        assert "真實身分：平民" in usr_p
        return PostGameReport(
            overview="前面精彩對決，p_1表現亮眼！",
            mvp_nickname="p_1",
            mvp_reason="推理精準",
            ai_highlights=[AIHighlight(player_id="p_1", nickname="p_1", summary="表現自然")],
        )

    ok_analyzer = PostGameAnalyzer(provider=_CustomMockProvider(_ok_handler))
    rep = await ok_analyzer.analyze(engine)
    assert rep["is_fallback"] is False
    assert "前麵" not in rep["overview"]
    assert "p_1" not in rep["overview"]

    def _fail_handler(schema: Any, sys_p: str, usr_p: str, _idx: int) -> Any:
        raise LLMProviderError("simulated 503")

    fb_analyzer = PostGameAnalyzer(provider=_CustomMockProvider(_fail_handler))
    fb_rep = await fb_analyzer.analyze(engine)
    assert fb_rep["is_fallback"] is True


async def test_batch_sim_matched_pair_and_non_zero_best_threshold(tmp_path: Path) -> None:
    # 驗證 best_threshold 不再退化為 0.0（全正預測）
    pts = [
        SampleEvalPoint(0.5, True, "speech_only", 0.0),
        SampleEvalPoint(0.5, True, "speech_only", 40.0),
        SampleEvalPoint(0.5, False, "speech_only", 0.0),
        SampleEvalPoint(0.5, False, "speech_only", 0.0),
    ]
    m = compute_binary_metrics(pts, threshold=65.0)
    assert m["best_threshold"] > 0.0

    # 驗證配對實驗設計：不同積極度組別使用完全相同的詞彙組序列
    out_csv = tmp_path / "matched.csv"
    await run_batch_simulation(
        games_per_level=3,
        deception_levels=[0.2, 0.9],
        total_players=4,
        undercover_count=1,
        max_rounds=3,
        concurrency=1,
        use_mock=True,
        output_csv=out_csv,
    )
    import csv

    with out_csv.open("r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    lvl_low = [r["word_pair_id"] for r in rows if float(r["deception_level"]) == 0.2]
    lvl_high = [r["word_pair_id"] for r in rows if float(r["deception_level"]) == 0.9]
    assert lvl_low == lvl_high


async def test_mock_provider_post_game_report_and_cli_port_detection() -> None:
    mock = DryRunMockProvider(seed=7)
    report = await mock.generate_structured("sys", "usr", PostGameReport)
    assert isinstance(report, PostGameReport)
    assert report.overview
    assert report.mvp_nickname

    assert detect_cli_port(["app.main:app", "--host", "0.0.0.0", "--port", "8080"]) == 8080
    assert detect_cli_port(["app.main:app", "--port=9090"]) == 9090
    assert detect_cli_port(["app.main:app", "--port", "not_a_number"]) is None
    assert detect_cli_port(["app.main:app"]) is None

    # 驗證 Ollama JSON Schema $defs/$ref 內聯展開（防 PostGameReport 400 Bad Request）
    inlined = _inline_json_schema_refs(PostGameReport.model_json_schema())
    assert "$defs" not in inlined
    assert "$ref" not in str(inlined)
    assert inlined["properties"]["ai_highlights"]["items"]["type"] == "object"


async def test_pk_single_target_vote_shortcut_and_vote_timeout_budget() -> None:
    """驗證 2 人 PK 唯一對象直接投票（不耗 LLM），且 LLM 逾時時 AI 仍於倒數內完成合法投票。"""
    from app.models.schemas import GamePhase

    engine = GameEngine(
        room_code="PKVT",
        host_token="h",
        projector_token="p",
        config=RoomConfig(
            total_players=4,
            ai_count=4,
            undercover_count=1,
            camp_mode=CampMode.ALL_AI,
            vote_timeout_sec=10,
        ),
        word_bank=[WordPair(id="w08", civilian="泡麵", undercover="拉麵")],
        headless=True,
        rng=random.Random(11),
    )
    await engine.start_game()
    p_ids = list(engine.players.keys())
    engine.phase = GamePhase.VOTING
    engine.is_tie_break_vote = True
    engine.tie_candidates = [p_ids[0], p_ids[1]]

    llm_calls = 0

    def _never_called(schema: Any, sys_p: str, usr_p: str, _idx: int) -> Any:
        nonlocal llm_calls
        llm_calls += 1
        raise AssertionError("唯一合法投票對象不應呼叫 LLM")

    agent = AIPlayerAgent(
        player_provider_override=_CustomMockProvider(_never_called),
        rng=random.Random(11),
    )
    decision = await agent.decide_vote(engine, engine.players[p_ids[0]])
    assert decision.target_player_id == p_ids[1]
    assert llm_calls == 0

    # 測試非 headless 投票預算保護：LLM 卡死超過預算時，仍必須在截止前降級送出合法票
    class _StallingProvider(BaseLLMProvider):
        async def generate_structured(
            self, system_prompt, user_prompt, schema, *, temperature=0.7, model_override=None
        ):
            await asyncio.sleep(60)
            raise AssertionError("should have timed out")

        async def generate_text(
            self, system_prompt, user_prompt, *, temperature=0.7, model_override=None
        ) -> str:
            return ""

    engine2 = GameEngine(
        room_code="PKT2",
        host_token="h",
        projector_token="p",
        config=RoomConfig(
            total_players=4,
            ai_count=4,
            undercover_count=1,
            camp_mode=CampMode.ALL_AI,
            vote_timeout_sec=8,
        ),
        word_bank=[WordPair(id="w08", civilian="泡麵", undercover="拉麵")],
        headless=True,
        rng=random.Random(12),
    )
    await engine2.start_game()
    stall_agent = AIPlayerAgent(
        player_provider_override=_StallingProvider(),
        rng=random.Random(12),
    )
    stall_agent.attach_to_engine(engine2, enable_lie_detector=False, enable_post_game_analyzer=False)
    engine2.headless = False
    engine2.phase = GamePhase.VOTING
    engine2.is_tie_break_vote = False
    engine2.current_votes.clear()
    voter = next(iter(engine2.players.values()))
    # 強制把隨機延遲縮短並設定短投票預算測試
    stall_agent.rng.uniform = lambda a, b: 0.01  # type: ignore[method-assign]
    engine2.config.vote_timeout_sec = 8  # vote_budget = max(5.0, 8 - 8) = 5.0 -> 縮短測試以 monkeypatch
    orig_wait_for = asyncio.wait_for

    async def _fast_wait_for(coro, timeout):
        return await orig_wait_for(coro, timeout=0.05)

    asyncio.wait_for = _fast_wait_for  # type: ignore[assignment]
    try:
        assert engine2.ai_vote_hook is not None
        await engine2.ai_vote_hook(engine2, voter)
    finally:
        asyncio.wait_for = orig_wait_for  # type: ignore[assignment]
        engine2.cleanup()

    assert voter.id in engine2.current_votes
    assert engine2.current_votes[voter.id] != voter.id

