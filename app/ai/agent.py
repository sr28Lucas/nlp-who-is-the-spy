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

    @staticmethod
    def _format_round_results(engine: GameEngine) -> list[str]:
        id_to_name = {p.id: p.nickname for p in engine.players.values()}
        lines: list[str] = []
        for r in engine.round_results:
            vote_parts: list[str] = []
            for target_id, voter_ids in r.voters_by_target.items():
                target_name = id_to_name.get(target_id, target_id)
                voter_names = "、".join(id_to_name.get(vid, vid) for vid in voter_ids)
                vote_parts.append(f"{target_name}({len(voter_ids)}票：{voter_names})")
            votes_summary = "；".join(vote_parts) if vote_parts else "無有效票"

            if r.eliminated_nickname:
                role_label = "臥底" if r.eliminated_is_undercover else "平民"
                outcome = f"淘汰 {r.eliminated_nickname}（揭曉身分：{role_label}）"
            elif r.is_tie:
                tie_names = "、".join(id_to_name.get(tid, tid) for tid in r.tie_candidates)
                reason = f"（{r.no_elimination_reason}）" if r.no_elimination_reason else ""
                outcome = f"平票（{tie_names}）未淘汰{reason}"
            else:
                reason = r.no_elimination_reason or "無人淘汰"
                outcome = f"無人淘汰（{reason}）"

            lines.append(f"[第{r.round_num}輪投票] {outcome}｜票型：{votes_summary}")
        return lines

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
        round_results_history = self._format_round_results(engine)
        all_prev_speeches = [s.content for s in engine.speeches if not s.is_timeout]
        own_synonyms = (
            engine.get_own_synonyms(player) if hasattr(engine, "get_own_synonyms") else []
        )
        id_to_name = {p.id: p.nickname for p in engine.players.values()}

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
            total_players=len(engine.players),
            undercover_count=engine.config.undercover_count,
            round_results_history=round_results_history,
            own_synonyms=own_synonyms,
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

                # 反誤判連鎖護欄（Programmatic Guardrail）
                if len(all_prev_speeches) == 0 and decision.strategy == "active_deception":
                    if attempt < 2:
                        last_error = (
                            "你是全場第一位發言者，尚無任何線索，嚴禁選擇 active_deception！"
                            "請誠實描述自己的詞彙並將 self_suspicion_score 設為 <= 0.20"
                        )
                        continue
                    decision.strategy = "safe_overlap"
                    decision.self_suspicion_score = min(decision.self_suspicion_score, 0.2)
                    decision.deception_intent = min(decision.deception_intent, 0.2)

                if decision.strategy == "active_deception" and (
                    decision.self_suspicion_score < 0.35
                    or decision.suspected_civilian_word.strip() in ("", "尚無法判斷", my_word)
                ):
                    if attempt < 2:
                        last_error = (
                            "你的懷疑度過低或尚未推測出具體不同的平民詞，不可選擇 active_deception，"
                            "請改用 honest_specific 或 safe_overlap"
                        )
                        continue
                    decision.strategy = "safe_overlap"
                    decision.deception_intent = min(decision.deception_intent, 0.3)

                own_prev_speeches = [
                    s.content for s in engine.speeches if s.player_id == player.id and not s.is_timeout
                ]
                chosen = filter_ai_candidates(
                    candidates=decision.candidates,
                    chosen_index=decision.chosen_index,
                    own_word=my_word,
                    suspected_other_word=decision.suspected_civilian_word,
                    previous_own_speeches=own_prev_speeches,
                    own_synonyms=own_synonyms,
                    previous_speeches=all_prev_speeches,
                    max_length=24,
                )
                if chosen is not None:
                    # 修正句尾不自然的句號，並清除 thinking_summary / observed_clues 內殘留的 p_X 內部 ID 與簡體字
                    chosen = chosen.rstrip("。")
                    decision.thinking_summary = replace_player_ids_with_nicknames(
                        to_traditional_chinese(decision.thinking_summary), id_to_name
                    )
                    decision.observed_clues = replace_player_ids_with_nicknames(
                        to_traditional_chinese(decision.observed_clues), id_to_name
                    )
                    decision.suspected_civilian_word = to_traditional_chinese(
                        decision.suspected_civilian_word
                    )
                    return decision, chosen
                last_error = "所有候選句皆違反禁用詞、重複先前發言或字數超過 24 字"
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
            stripped_raw = raw.strip().strip("「」\"'")
            first_line = stripped_raw.splitlines()[0] if stripped_raw else ""
            cleaned = to_traditional_chinese(first_line.rstrip("。"))
            ok, _ = validate_human_speech(
                cleaned,
                my_word,
                own_synonyms=own_synonyms,
                existing_speeches=all_prev_speeches,
                max_length=24,
            )
            if ok:
                fallback_speech = cleaned
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI 降級純文字生成失敗，改用安全預設句：%s", exc)

        raw_thinking = (
            last_decision.thinking_summary
            if last_decision is not None and last_decision.thinking_summary.strip()
            else "模型輸出格式異常，改採保守安全描述先撐過本輪。"
        )
        sanitized_thinking = replace_player_ids_with_nicknames(
            to_traditional_chinese(raw_thinking), id_to_name
        )
        raw_clues = (
            last_decision.observed_clues
            if last_decision is not None and last_decision.observed_clues.strip()
            else "（降級模式）"
        )
        sanitized_clues = replace_player_ids_with_nicknames(
            to_traditional_chinese(raw_clues), id_to_name
        )
        raw_suspected = (
            last_decision.suspected_civilian_word
            if last_decision is not None and last_decision.suspected_civilian_word.strip()
            else "尚無法判斷"
        )
        sanitized_suspected = to_traditional_chinese(raw_suspected)
        suspicion_score = (
            min(last_decision.self_suspicion_score, 0.2)
            if (last_decision is not None and len(all_prev_speeches) == 0)
            else (last_decision.self_suspicion_score if last_decision is not None else 0.2)
        )

        synthetic = AISpeechDecision(
            observed_clues=sanitized_clues,
            self_suspicion_score=suspicion_score,
            suspected_civilian_word=sanitized_suspected,
            suspected_undercover_ids=(
                list(last_decision.suspected_undercover_ids) if last_decision is not None else []
            ),
            strategy="safe_overlap",
            deception_intent=0.2,
            thinking_summary=sanitized_thinking,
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
        if len(valid_ids) == 1:
            return AIVoteDecision(
                target_player_id=valid_ids[0],
                vote_reason="平票 PK 唯一合法投票對象",
            )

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
            round_results_history=self._format_round_results(engine),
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
            round_results_history=self._format_round_results(engine),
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
            matching_trace = None
            if speech.id is not None:
                matching_trace = next(
                    (t for t in reversed(engine.ai_traces) if t.speech_id == speech.id),
                    None,
                )
            if matching_trace is None:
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
                    # 模擬隨機短暫閱讀前面發言後，立即顯示輸入中狀態並開始背景推論
                    await asyncio.sleep(self.rng.uniform(1.0, 2.2))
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
                await eng.submit_speech(player.id, final_speech, ai_trace=trace)
            except asyncio.CancelledError:
                return
            finally:
                if eng.ai_busy_info and eng.ai_busy_info.get("player_id") == player.id:
                    await eng.set_ai_busy(None)

        async def _on_ai_vote(eng: GameEngine, player: PlayerInternal) -> None:
            try:
                if not eng.headless:
                    await asyncio.sleep(self.rng.uniform(1.5, 4.0))
                if eng.phase != GamePhase.VOTING or player.id in eng.current_votes:
                    return
                if eng.headless:
                    decision = await self.decide_vote(eng, player)
                else:
                    # 預留緩衝時間於投票倒數截止前必完成投票，避免雲端 LLM 逾時造成 0 票流局
                    vote_budget = max(5.0, float(eng.config.vote_timeout_sec) - 8.0)
                    try:
                        decision = await asyncio.wait_for(
                            self.decide_vote(eng, player),
                            timeout=vote_budget,
                        )
                    except TimeoutError:
                        valid_ids = eng.get_valid_vote_targets(player.id)
                        if not valid_ids:
                            return
                        logger.warning(
                            "AI %s 投票推論超過 %.1fs 預算，降級隨機合法候選人以避免逾時棄票",
                            player.nickname,
                            vote_budget,
                        )
                        decision = AIVoteDecision(
                            target_player_id=self.rng.choice(valid_ids),
                            vote_reason="投票推論逾時，依直覺投票",
                        )
                if eng.phase != GamePhase.VOTING or player.id in eng.current_votes:
                    return
                await eng.submit_vote(player.id, decision.target_player_id)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("AI %s 背景投票流程異常：%s", player.nickname, exc)

        async def _on_ai_guess_word(eng: GameEngine, player: PlayerInternal) -> None:
            try:
                if not eng.headless:
                    await asyncio.sleep(self.rng.uniform(2.0, 4.0))
                if eng.phase != GamePhase.GUESS_WORD or eng.guessing_player_id != player.id:
                    return
                if eng.headless:
                    decision = await self.decide_guess_word(eng, player)
                else:
                    guess_budget = max(5.0, float(eng.config.guess_word_timeout_sec) - 5.0)
                    try:
                        decision = await asyncio.wait_for(
                            self.decide_guess_word(eng, player),
                            timeout=guess_budget,
                        )
                    except TimeoutError:
                        logger.warning(
                            "AI %s 翻盤猜詞超過 %.1fs 預算，沿用前輪推測詞彙",
                            player.nickname,
                            guess_budget,
                        )
                        fallback_word = player.word or ""
                        for trace in reversed(eng.ai_traces):
                            if (
                                trace.player_id == player.id
                                and trace.decision.suspected_civilian_word
                                and trace.decision.suspected_civilian_word != "尚無法判斷"
                            ):
                                fallback_word = trace.decision.suspected_civilian_word
                                break
                        decision = AIGuessWordDecision(
                            guessed_word=fallback_word,
                            reason="猜詞推論逾時，沿用前輪推測之平民詞",
                        )
                if eng.phase != GamePhase.GUESS_WORD or eng.guessing_player_id != player.id:
                    return
                await eng.submit_guess_word(player.id, decision.guessed_word)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("AI %s 翻盤猜詞流程異常：%s", player.nickname, exc)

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
