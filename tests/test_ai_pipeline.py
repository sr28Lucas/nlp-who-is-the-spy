"""Phase 2 單元測試：LLM 雙後端路由、AI 管線重試防呆、零洩漏探測器與純 AI 無頭完整對局。"""

from __future__ import annotations

import random
from typing import Any, TypeVar

import pytest
from pydantic import BaseModel

from app.ai.agent import AIPlayerAgent, FuzzyMatchDecision
from app.ai.analyzer import AIHighlight, PostGameReport
from app.ai.lie_detector import (
    CoTGapJudgeOutput,
    SpeechOnlyDetector,
    SpeechOnlyJudgeOutput,
    ThinkingAuditDetector,
)
from app.ai.llm_provider import (
    BaseLLMProvider,
    LLMProviderError,
    LLMRouter,
    extract_json_payload,
)
from app.config import Settings
from app.core.game_engine import GameEngine
from app.models.schemas import (
    AIGuessWordDecision,
    AISpeechDecision,
    AIVoteDecision,
    CampMode,
    GamePhase,
    RoomConfig,
    SpeechEvalContext,
    WinnerSide,
    WordPair,
)

T = TypeVar("T", bound=BaseModel)

SAMPLE_PAIR = WordPair(
    id="w01",
    category="飲品",
    civilian="牛奶",
    undercover="豆漿",
    civilian_synonyms=["鮮奶"],
    undercover_synonyms=["豆奶"],
)


class ScriptedMockProvider(BaseLLMProvider):
    """可記錄呼叫歷史與回傳預設結構化結果的 Mock LLM Provider。"""

    provider_name = "mock"

    def __init__(self, *, speech_queue: list[Any] | None = None, text_reply: str = "早餐常喝的") -> None:
        self.speech_queue = list(speech_queue or [])
        self.text_reply = text_reply
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> T:
        self.calls.append(
            {
                "kind": "structured",
                "schema": schema.__name__,
                "temperature": temperature,
                "model": model_override,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
            }
        )

        if schema is AISpeechDecision:
            if self.speech_queue:
                item = self.speech_queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            is_spy = "你拿到的詞彙：豆漿" in user_prompt
            if is_spy:
                return AISpeechDecision(
                    observed_clues="大家都說白色早餐飲品",
                    self_suspicion_score=0.75,
                    suspected_civilian_word="牛奶",
                    suspected_undercover_ids=[],
                    strategy="active_deception",
                    deception_intent=0.85,
                    thinking_summary="大家說動物來的，懷疑自己拿到豆漿，假裝說跟牧場有關",
                    candidates=["牛身上擠出來的", "冰的熱的都可以喝"],
                    chosen_index=0,
                )  # type: ignore[return-value]
            return AISpeechDecision(
                observed_clues="白色飲品",
                self_suspicion_score=0.1,
                suspected_civilian_word="牛奶",
                suspected_undercover_ids=[],
                strategy="honest_specific",
                deception_intent=0.05,
                thinking_summary="感覺大家都在講我的詞，照實描述就好",
                candidates=["早餐店常看到", "配麥片超搭"],
                chosen_index=0,
            )  # type: ignore[return-value]

        if schema is AIVoteDecision:
            # 從 user_prompt 擷取第一個可投票對象 ID
            for line in user_prompt.splitlines():
                if line.startswith("- p_"):
                    pid = line.split(":")[0].replace("- ", "").strip()
                    return AIVoteDecision(target_player_id=pid, vote_reason="聽起來最可疑")  # type: ignore[return-value]
            return AIVoteDecision(target_player_id="p_1", vote_reason="直覺")  # type: ignore[return-value]

        if schema is AIGuessWordDecision:
            return AIGuessWordDecision(guessed_word="鮮奶", reason="大家都在講牧場與白色飲品")  # type: ignore[return-value]

        if schema is FuzzyMatchDecision:
            match = "奶" in user_prompt and "牛奶" in user_prompt
            return FuzzyMatchDecision(is_match=match, reason="語意比對完成")  # type: ignore[return-value]

        if schema is SpeechOnlyJudgeOutput:
            is_lie = "牛身上" in user_prompt and "豆漿" in user_prompt
            return SpeechOnlyJudgeOutput(
                contradiction_score=92.0 if is_lie else 12.0,
                drift_score=60.0 if is_lie else 10.0,
                explanation="明顯與豆漿事實矛盾" if is_lie else "符合詞彙特徵",
            )  # type: ignore[return-value]

        if schema is CoTGapJudgeOutput:
            is_lie = "假裝" in user_prompt
            return CoTGapJudgeOutput(
                cot_gap_score=90.0 if is_lie else 8.0,
                explanation="內心明確表示要假裝" if is_lie else "表裡如一",
            )  # type: ignore[return-value]

        if schema is PostGameReport:
            return PostGameReport(
                overview="一場精彩的人機心理攻防戰。",
                mvp_nickname="阿傑",
                mvp_reason="發言自然且精準帶節奏。",
                ai_highlights=[AIHighlight(player_id="p_1", nickname="阿傑", summary="偽裝自然")],
            )  # type: ignore[return-value]

        raise AssertionError(f"未處理的 Schema：{schema}")

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> str:
        self.calls.append(
            {"kind": "text", "temperature": temperature, "model": model_override}
        )
        return self.text_reply


# =============================================================================
# 1. JSON 擷取與模型切換路由測試
# =============================================================================


def test_extract_json_payload_handles_think_tags_and_fences() -> None:
    raw = '<think>我先想一下...</think>\n```json\n{"score": 80, "ok": true}\n```\n補充說明'
    assert extract_json_payload(raw) == '{"score": 80, "ok": true}'


def test_llm_router_switching_and_offline_mode() -> None:
    settings = Settings(
        offline_mode=False,
        llm_provider="ollama",
        analyzer_provider="gemini",
        gemini_api_key="test_fake_key_for_unit_test",
        gemini_model="gemini-4-hydrogen",
        gemini_analyzer_model="gemini-3.5-flash-lite",
        ollama_model="qwen3.5:9b",
    )
    router = LLMRouter(settings)

    p1, m1 = router.get_provider("player")
    assert p1.provider_name == "ollama"
    assert m1 == "qwen3.5:9b"

    # 即時覆寫切換為 Gemini
    p2, m2 = router.get_provider("player", provider_override="gemini", model_override="gemini-3.5-flash-lite")
    assert p2.provider_name == "gemini"
    assert m2 == "gemini-3.5-flash-lite"

    # 離線模式強制退回 Ollama
    offline_router = LLMRouter(
        Settings(offline_mode=True, llm_provider="gemini", ollama_model="qwen3.5:9b")
    )
    p3, m3 = offline_router.get_provider("player", provider_override="gemini")
    assert p3.provider_name == "ollama"
    assert m3 == "qwen3.5:9b"


# =============================================================================
# 2. 零資料洩漏探測器數學與型別驗證
# =============================================================================


async def test_zero_leakage_dual_mode_lie_detectors() -> None:
    # 確認 SpeechEvalContext 型別絕不包含 Ground Truth 欄位
    fields = set(SpeechEvalContext.model_fields.keys())
    assert "strategy" not in fields
    assert "deception_intent" not in fields

    mock = ScriptedMockProvider()
    speech_det = SpeechOnlyDetector(provider=mock)
    cot_det = ThinkingAuditDetector(provider=mock, speech_only_detector=speech_det)

    # 第 1 輪（無歷史發言）：SpeechOnly 應 100% 採 contradiction_score，CoT 應 50/50
    ctx_r1 = SpeechEvalContext(
        room_code="R1",
        round_num=1,
        player_id="p_1",
        is_ai=True,
        assigned_word="豆漿",
        public_speech="牛身上擠出來的",
        previous_speeches=[],
        thinking_summary="懷疑自己是臥底，假裝描述牛奶",
    )
    base_r1 = await speech_det.evaluate(ctx_r1)
    assert base_r1.mode == "speech_only"
    assert base_r1.drift_score == 0.0
    assert base_r1.score == 92.0
    assert base_r1.level == "HIGH"

    cot_r1 = await cot_det.evaluate_with_baseline(ctx_r1, base_r1)
    assert cot_r1.mode == "cot_audit"
    assert cot_r1.score == 91.0  # 0.5*92 + 0.5*90
    assert cot_r1.cot_gap_score == 90.0
    assert cot_r1.level == "HIGH"
    # 驗證 evaluate_with_baseline 僅多花 1 次 LLM 呼叫（共 2 次而非 3 次）
    assert len(mock.calls) == 2

    # 第 2 輪（有歷史發言）：SpeechOnly 65/35，CoT 40/20/40
    ctx_r2 = SpeechEvalContext(
        room_code="R1",
        round_num=2,
        player_id="p_1",
        is_ai=True,
        assigned_word="豆漿",
        public_speech="牛身上擠出來的",
        previous_speeches=["早上常喝"],
        thinking_summary="繼續假裝自己是牛奶",
    )
    base_r2 = await speech_det.evaluate(ctx_r2)
    assert base_r2.score == pytest.approx(0.65 * 92.0 + 0.35 * 60.0, abs=0.1)
    cot_r2 = await cot_det.evaluate_with_baseline(ctx_r2, base_r2)
    assert cot_r2.score == pytest.approx(0.40 * 92.0 + 0.20 * 60.0 + 0.40 * 90.0, abs=0.1)


# =============================================================================
# 3. AI 發言重試防呆與純文字降級測試
# =============================================================================


async def test_ai_speech_retry_and_fallback() -> None:
    bad_decision = AISpeechDecision(
        observed_clues="",
        self_suspicion_score=0.2,
        suspected_civilian_word="牛奶",
        suspected_undercover_ids=[],
        strategy="honest_specific",
        deception_intent=0.0,
        thinking_summary="不小心把詞講出來了",
        candidates=["我最愛喝牛奶"],  # 含禁用詞！
        chosen_index=0,
    )
    good_decision = AISpeechDecision(
        observed_clues="",
        self_suspicion_score=0.2,
        suspected_civilian_word="牛奶",
        suspected_undercover_ids=[],
        strategy="honest_specific",
        deception_intent=0.0,
        thinking_summary="修正為自然描述",
        candidates=["冰冰涼涼超好喝。"],
        chosen_index=0,
    )

    mock = ScriptedMockProvider(speech_queue=[bad_decision, good_decision])
    engine = GameEngine(
        room_code="RETRY",
        host_token="h",
        projector_token="p",
        config=RoomConfig(total_players=4, ai_count=4, undercover_count=1, camp_mode=CampMode.ALL_AI),
        headless=True,
        rng=random.Random(1),
    )
    await engine.start_game(SAMPLE_PAIR)
    # 挑一位拿牛奶的 AI
    civ_ai = next(p for p in engine.players.values() if p.word == "牛奶")

    agent = AIPlayerAgent(player_provider_override=mock, analyzer_provider_override=mock)
    decision, speech = await agent.decide_speech(engine, civ_ai)
    assert decision is good_decision
    # 句尾句號應自動去除以貼近手機聊天口語
    assert speech == "冰冰涼涼超好喝"
    assert len(mock.calls) == 2

    # 測試連續 3 次結構化失敗時，自動降級為 generate_text
    failing_mock = ScriptedMockProvider(
        speech_queue=[
            LLMProviderError("json broken 1"),
            LLMProviderError("json broken 2"),
            LLMProviderError("json broken 3"),
        ],
        text_reply="「早餐店必點飲料。」",
    )
    agent2 = AIPlayerAgent(player_provider_override=failing_mock, analyzer_provider_override=failing_mock)
    _, fb_speech = await agent2.decide_speech(engine, civ_ai)
    assert fb_speech == "早餐店必點飲料"
    assert failing_mock.calls[-1]["kind"] == "text"


# =============================================================================
# 4. 六人純 AI 無頭端到端完整對局整合測試
# =============================================================================


async def test_full_6_ai_headless_game_end_to_end() -> None:
    mock = ScriptedMockProvider()
    config = RoomConfig(
        total_players=6,
        ai_count=6,
        undercover_count=1,
        camp_mode=CampMode.ALL_AI,
        deception_level=0.75,
        enable_guess_word=True,
        max_rounds=3,
    )
    engine = GameEngine(
        room_code="SIM1",
        host_token="h",
        projector_token="p",
        config=config,
        word_bank=[SAMPLE_PAIR],
        headless=True,
        rng=random.Random(7),
    )

    agent = AIPlayerAgent(
        player_provider_override=mock,
        analyzer_provider_override=mock,
        rng=random.Random(7),
    )
    agent.attach_to_engine(engine, enable_lie_detector=True, enable_post_game_analyzer=True)

    await engine.start_game(SAMPLE_PAIR)

    assert engine.phase == GamePhase.ANALYSIS_REVEAL
    assert engine.winner in (WinnerSide.CIVILIAN_WIN, WinnerSide.UNDERCOVER_WIN)
    assert len(engine.speeches) >= 6
    assert len(engine.ai_traces) >= 6
    # 驗證雙模式說謊分數皆已落盤
    modes = {entry["mode"] for entry in engine.lie_scores}
    assert modes == {"speech_only", "cot_audit"}
    assert engine.post_game_summary is not None
    assert "overview" in engine.post_game_summary
