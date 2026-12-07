"""AI 玩家四階段決策管線、擬人化打字延遲控制與 GameEngine 掛鉤整合。"""

from __future__ import annotations

import asyncio
import logging
import random
import time

logger = logging.getLogger(__name__)

from pydantic import BaseModel

from app.ai.analyzer import PostGameAnalyzer
from app.ai.lie_detector import SpeechOnlyDetector, ThinkingAuditDetector
from app.ai.llm_provider import BaseLLMProvider, LLMProviderError, LLMRouter
from app.ai.prompts import (
    build_fuzzy_match_prompts,
    build_guess_word_prompts,
    build_speech_fallback_prompt,
    build_speech_prompts,
    build_vote_prompts,
)
from app.config import Settings, get_settings
from app.core.game_engine import GameEngine
from app.core.validator import (
    filter_ai_candidates,
    replace_player_ids_with_nicknames,
    to_traditional_chinese,
    validate_human_speech,
)
from app.models.schemas import (
    AIGuessWordDecision,
    AISpeechDecision,
    AITraceRecord,
    AIVoteDecision,
    GamePhase,
    PlayerInternal,
    RoomConfig,
    SpeechEvalContext,
    SpeechRecord,
    WSEvent,
)


class FuzzyMatchDecision(BaseModel):
    is_match: bool
    reason: str = ""


class AIPlayerAgent:
    """負責驅動單房內 AI 玩家的發言、投票、翻盤猜詞、說謊評分與賽後復盤。"""

    def __init__(
        self,
        llm_router: LLMRouter | None = None,
        settings: Settings | None = None,
        *,
        player_provider_override: BaseLLMProvider | None = None,
        analyzer_provider_override: BaseLLMProvider | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm_router = llm_router or LLMRouter(self.settings)
        self._player_provider_override = player_provider_override
        self._analyzer_provider_override = analyzer_provider_override
        self.rng = rng or random.Random()

    def _resolve_player_llm(self, config: RoomConfig) -> tuple[BaseLLMProvider, str | None]:
        if self._player_provider_override is not None:
            return self._player_provider_override, config.llm_model
        return self.llm_router.get_provider(
            "player",
            provider_override=config.llm_provider,
            model_override=config.llm_model,
        )

    def _resolve_analyzer_llm(self, config: RoomConfig) -> tuple[BaseLLMProvider, str | None]:
        if self._analyzer_provider_override is not None:
            return self._analyzer_provider_override, config.analyzer_model
        return self.llm_router.get_provider(
            "analyzer",
            provider_override=config.analyzer_provider,
            model_override=config.analyzer_model,
        )

    def compute_typing_delay(self, speech: str) -> float:
        """擬人化打字延遲公式（防止秒回暴露 AI 身分）。"""
        raw = self.rng.uniform(2.5, 4.5) + len(speech) * self.rng.uniform(0.18, 0.32)
        return max(
            self.settings.default_ai_min_delay_sec,
            min(self.settings.default_ai_max_delay_sec, raw),
        )

    @staticmethod
    def _format_speech_history(engine: GameEngine) -> list[str]:
        return [
            f"[第{s.round_num}輪{'·PK' if s.is_tie_break else ''}] {s.nickname}({s.player_id}): {s.content}"
            for s in engine.speeches
        ]

    @staticmethod
    def _format_own_thinking(engine: GameEngine, player_id: str) -> list[str]:
        return [
            f"[第{t.round_num}輪] 懷疑度={t.decision.self_suspicion_score:.2f}｜推測平民詞={t.decision.suspected_civilian_word}｜想法={t.decision.thinking_summary}"
            for t in engine.ai_traces
            if t.player_id == player_id
        ]

    async def decide_speech(
        self,
        engine: GameEngine,
        player: PlayerInternal,
    ) -> tuple[AISpeechDecision, str]:
        """執行四階段思考管線，含小模型結構化解析重試與違規詞過濾降級。"""
        provider, model = self._resolve_player_llm(engine.config)
        my_word = player.word or ""
        alive_pairs = [(p.id, p.nickname) for p in engine.alive_players]
        speech_history = self._format_speech_history(engine)
        own_thinking = self._format_own_thinking(engine, player.id)

        system_prompt, user_prompt = build_speech_prompts(
            nickname=player.nickname,
            my_word=my_word,
            round_num=engine.round_num,
            style_tag=player.style_tag or "口語輕鬆、簡短自然",
            deception_level=engine.config.deception_level,
            alive_players=alive_pairs,
            speech_history=speech_history,
            own_past_thinking=own_thinking,
            is_tie_break=(engine.phase == GamePhase.TIE_BREAKING),
        )

        last_error = ""
        last_decision: AISpeechDecision | None = None

        for attempt in range(3):
            prompt_for_turn = user_prompt
            if attempt > 0:
                prompt_for_turn = (
                    f"{user_prompt}\n\n"
                    f"【重要修正提醒】前一次輸出失敗（原因：{last_error}）。"
                    f"請務必遵守 JSON 格式，每個候選句 4~16 字且絕對不可包含「{my_word}」！"
                )
            try:
                decision = await provider.generate_structured(
                    system_prompt,
                    prompt_for_turn,
                    AISpeechDecision,
                    temperature=0.75,
                    model_override=model,
                )
                last_decision = decision
                own_prev_speeches = [
                    s.content for s in engine.speeches if s.player_id == player.id and not s.is_timeout
                ]
                chosen = filter_ai_candidates(
                    candidates=decision.candidates,
                    chosen_index=decision.chosen_index,
                    own_word=my_word,
                    suspected_other_word=decision.suspected_civilian_word,
                    previous_own_speeches=own_prev_speeches,
                    max_length=24,
                )
                if chosen is not None:
                    # 修正句尾不自然的句號，並清除 thinking_summary 內殘留的 p_X 內部 ID
                    chosen = chosen.rstrip("。")
                    id_to_name = {p.id: p.nickname for p in engine.players.values()}
                    decision.thinking_summary = replace_player_ids_with_nicknames(
                        to_traditional_chinese(decision.thinking_summary), id_to_name
                    )
                    decision.observed_clues = replace_player_ids_with_nicknames(
                        decision.observed_clues, id_to_name
                    )
                    return decision, chosen
                last_error = "所有候選句皆違反禁用詞或字數超過 24 字"
            except LLMProviderError as exc:
                last_error = str(exc)

        # 三層防呆最終降級：純文字生成（若仍失敗則回傳安全描述，保證不卡死）
        fallback_speech = "平常滿常看到的東西"
        try:
            fb_sys, fb_user = build_speech_fallback_prompt(
                my_word=my_word,
                speech_history=speech_history,
                reason=last_error or "候選句全數不合規",
            )
            raw = await provider.generate_text(
                fb_sys, fb_user, temperature=0.7, model_override=model
            )
            cleaned = to_traditional_chinese(
                raw.strip().strip("「」\"'").splitlines()[0].rstrip("。")
            )
            ok, _ = validate_human_speech(cleaned, my_word, max_length=24)
            if ok:
                fallback_speech = cleaned
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI 降級純文字生成失敗，改用安全預設句：%s", exc)

        if last_decision is not None:
            return last_decision, fallback_speech

        synthetic = AISpeechDecision(
            observed_clues="（降級模式）",
            self_suspicion_score=0.5,
            suspected_civilian_word=my_word,
            suspected_undercover_ids=[],
            strategy="safe_overlap",
            deception_intent=0.3,
            thinking_summary="模型輸出格式異常，改採保守安全描述先撐過本輪。",
            candidates=[fallback_speech],
            chosen_index=0,
        )
        return synthetic, fallback_speech

    async def decide_vote(
        self,
        engine: GameEngine,
        player: PlayerInternal,
    ) -> AIVoteDecision:
        valid_ids = engine.get_valid_vote_targets(player.id)
        if not valid_ids:
            raise ValueError("沒有可投票對象")

        valid_pairs = [(pid, engine.players[pid].nickname) for pid in valid_ids]
        provider, model = self._resolve_player_llm(engine.config)
        system_prompt, user_prompt = build_vote_prompts(
            nickname=player.nickname,
            my_word=player.word or "",
            round_num=engine.round_num,
            valid_targets=valid_pairs,
            speech_history=self._format_speech_history(engine),
            own_past_thinking=self._format_own_thinking(engine, player.id),
            is_tie_break=engine.is_tie_break_vote,
        )

        try:
            decision = await provider.generate_structured(
                system_prompt,
                user_prompt,
                AIVoteDecision,
                temperature=0.3,
                model_override=model,
            )
            if decision.target_player_id in valid_ids:
                return decision
            # 若模型回傳暱稱而非 ID，自動映射回 ID
            for pid, name in valid_pairs:
                if decision.target_player_id.strip() == name:
                    return AIVoteDecision(target_player_id=pid, vote_reason=decision.vote_reason)
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI 投票決策失敗，退回隨機合法候選人：%s", exc)

        return AIVoteDecision(
            target_player_id=self.rng.choice(valid_ids),
            vote_reason="綜合本輪發言直覺投票",
        )

    async def decide_guess_word(
        self,
        engine: GameEngine,
        player: PlayerInternal,
    ) -> AIGuessWordDecision:
        provider, model = self._resolve_player_llm(engine.config)
        system_prompt, user_prompt = build_guess_word_prompts(
            my_word=player.word or "",
            speech_history=self._format_speech_history(engine),
            own_past_thinking=self._format_own_thinking(engine, player.id),
        )
        try:
            return await provider.generate_structured(
                system_prompt,
                user_prompt,
                AIGuessWordDecision,
                temperature=0.2,
                model_override=model,
            )
        except Exception:  # noqa: BLE001
            # 退回最近一輪自己推測的平民詞
            for trace in reversed(engine.ai_traces):
                if trace.player_id == player.id and trace.decision.suspected_civilian_word:
                    return AIGuessWordDecision(
                        guessed_word=trace.decision.suspected_civilian_word,
                        reason="沿用前輪推測之平民詞",
                    )
            return AIGuessWordDecision(guessed_word=player.word or "", reason="降級猜測")

    async def fuzzy_match_word(
        self,
        guess: str,
        target_word: str,
        *,
        config: RoomConfig | None = None,
    ) -> tuple[bool, str]:
        effective_cfg = config or RoomConfig()
        provider, model = self._resolve_analyzer_llm(effective_cfg)
        system_prompt, user_prompt = build_fuzzy_match_prompts(guess, target_word)
        decision = await provider.generate_structured(
            system_prompt,
            user_prompt,
            FuzzyMatchDecision,
            temperature=0.0,
            model_override=model,
        )
        return decision.is_match, decision.reason

    async def evaluate_speech_scores(
        self,
        engine: GameEngine,
        player: PlayerInternal,
        speech: SpeechRecord,
    ) -> None:
        """對單次發言執行零洩漏說謊探測（全員跑 SpeechOnly，AI 另加跑 CoT-Audit）。"""
        provider, model = self._resolve_analyzer_llm(engine.config)
        prev_speeches = [
            s.content
            for s in engine.speeches
            if s.player_id == player.id and s.id != speech.id and not s.is_timeout
        ]

        thinking_summary: str | None = None
        if player.is_ai:
            matching_trace = next(
                (
                    t
                    for t in reversed(engine.ai_traces)
                    if t.player_id == player.id and t.round_num == speech.round_num
                ),
                None,
            )
            if matching_trace is not None:
                thinking_summary = matching_trace.decision.thinking_summary

        context = SpeechEvalContext(
            room_code=engine.room_code,
            round_num=speech.round_num,
            player_id=player.id,
            is_ai=player.is_ai,
            assigned_word=player.word or "",
            public_speech=speech.content,
            previous_speeches=prev_speeches,
            thinking_summary=thinking_summary,
        )

        speech_detector = SpeechOnlyDetector(provider=provider, model_override=model)
        baseline = await speech_detector.evaluate(context)
        await engine.record_lie_score(speech.round_num, player.id, speech.id, baseline)

        if player.is_ai and thinking_summary:
            cot_detector = ThinkingAuditDetector(
                provider=provider,
                model_override=model,
                speech_only_detector=speech_detector,
            )
            cot_result = await cot_detector.evaluate_with_baseline(context, baseline)
            await engine.record_lie_score(speech.round_num, player.id, speech.id, cot_result)

    # =========================================================================
    # GameEngine 生命週期掛鉤 (Attach Hooks)
    # =========================================================================

    def attach_to_engine(
        self,
        engine: GameEngine,
        *,
        enable_lie_detector: bool = True,
        enable_post_game_analyzer: bool = True,
    ) -> None:
        """將 AI 發言、投票、猜詞、模糊比對、探測器與賽後復盤全部掛載至 GameEngine。"""

        async def _on_ai_speech(eng: GameEngine, player: PlayerInternal) -> None:
            started_at = time.monotonic()
            await eng.set_ai_busy(
                {
                    "status": "thinking",
                    "player_id": player.id,
                    "nickname": player.nickname,
                    "stage": "speaking",
                    "started_at": time.time(),
                }
            )
            try:
                if not eng.headless:
                    # 模擬短暫閱讀前面發言後，立即顯示輸入中狀態並開始背景推論
                    await asyncio.sleep(0.8)
                    if eng.current_speaker_id != player.id:
                        return
                    if eng.ws_manager:
                        await eng.ws_manager.broadcast(
                            eng.room_code,
                            WSEvent(
                                type="PLAYER_TYPING",
                                payload={"player_id": player.id, "nickname": player.nickname},
                            ),
                        )

                decision, final_speech = await self.decide_speech(eng, player)

                if not eng.headless:
                    target_delay = self.compute_typing_delay(final_speech)
                    elapsed = time.monotonic() - started_at
                    if target_delay > elapsed:
                        await asyncio.sleep(target_delay - elapsed)

                # 防止等待期間已被主持人強制跳過或超時推進
                if eng.phase not in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
                    return
                if eng.current_speaker_id != player.id:
                    return

                trace = AITraceRecord(
                    round_num=eng.round_num,
                    player_id=player.id,
                    speech_id=None,
                    decision=decision,
                    final_speech=final_speech,
                )
                await eng.record_ai_trace(trace)
                await eng.submit_speech(player.id, final_speech)
                if eng.speeches and eng.speeches[-1].player_id == player.id:
                    trace.speech_id = eng.speeches[-1].id
            except asyncio.CancelledError:
                return
            finally:
                if eng.ai_busy_info and eng.ai_busy_info.get("player_id") == player.id:
                    await eng.set_ai_busy(None)

        async def _on_ai_vote(eng: GameEngine, player: PlayerInternal) -> None:
            if not eng.headless:
                await asyncio.sleep(self.rng.uniform(1.5, 4.0))
            if eng.phase != GamePhase.VOTING or player.id in eng.current_votes:
                return
            decision = await self.decide_vote(eng, player)
            if eng.phase != GamePhase.VOTING or player.id in eng.current_votes:
                return
            await eng.submit_vote(player.id, decision.target_player_id)

        async def _on_ai_guess_word(eng: GameEngine, player: PlayerInternal) -> None:
            if not eng.headless:
                await asyncio.sleep(self.rng.uniform(2.0, 4.0))
            if eng.phase != GamePhase.GUESS_WORD or eng.guessing_player_id != player.id:
                return
            decision = await self.decide_guess_word(eng, player)
            if eng.phase != GamePhase.GUESS_WORD or eng.guessing_player_id != player.id:
                return
            await eng.submit_guess_word(player.id, decision.guessed_word)

        async def _fuzzy_matcher(guess: str, target: str) -> tuple[bool, str]:
            return await self.fuzzy_match_word(guess, target, config=engine.config)

        async def _on_speech_scored(
            eng: GameEngine, player: PlayerInternal, speech: SpeechRecord
        ) -> None:
            await self.evaluate_speech_scores(eng, player, speech)

        async def _on_post_game_analyze(eng: GameEngine) -> dict:
            provider, model = self._resolve_analyzer_llm(eng.config)
            analyzer = PostGameAnalyzer(provider=provider, model_override=model)
            return await analyzer.analyze(eng)

        engine.ai_speech_hook = _on_ai_speech
        engine.ai_vote_hook = _on_ai_vote
        engine.ai_guess_word_hook = _on_ai_guess_word
        engine.fuzzy_word_matcher = _fuzzy_matcher
        engine.speech_scored_hook = _on_speech_scored if enable_lie_detector else None
        engine.post_game_analyzer_hook = (
            _on_post_game_analyze if enable_post_game_analyzer else None
        )
