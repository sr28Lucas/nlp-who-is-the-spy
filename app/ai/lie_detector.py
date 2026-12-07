"""零資料洩漏雙模式說謊探測器（SpeechOnlyDetector & ThinkingAuditDetector）。"""

from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import BaseModel, Field

from app.ai.llm_provider import BaseLLMProvider
from app.ai.prompts import build_cot_gap_judge_prompts, build_speech_only_judge_prompts
from app.core.validator import to_traditional_chinese
from app.models.schemas import LieScoreResult, SpeechEvalContext


def _clamp_score(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 1)


class SpeechOnlyJudgeOutput(BaseModel):
    contradiction_score: float = Field(ge=0.0, le=100.0)
    drift_score: float = Field(default=0.0, ge=0.0, le=100.0)
    explanation: str = ""


class CoTGapJudgeOutput(BaseModel):
    cot_gap_score: float = Field(ge=0.0, le=100.0)
    explanation: str = ""


class BaseLieDetector(ABC):
    """統一說謊探測器介面，未來可無縫抽換為 PyTorch Hidden-State Linear Probe。"""

    @abstractmethod
    async def evaluate(self, context: SpeechEvalContext) -> LieScoreResult:
        """評估單次發言說謊風險。嚴禁讀取 ground truth (strategy / deception_intent)。"""


class SpeechOnlyDetector(BaseLieDetector):
    """模式 A（盲測基準，真人與 AI 共用）：僅看真實詞彙、歷史發言與本輪公開發言。"""

    def __init__(
        self,
        provider: BaseLLMProvider,
        model_override: str | None = None,
    ) -> None:
        self.provider = provider
        self.model_override = model_override

    async def evaluate(self, context: SpeechEvalContext) -> LieScoreResult:
        system_prompt, user_prompt = build_speech_only_judge_prompts(context)
        try:
            judged = await self.provider.generate_structured(
                system_prompt,
                user_prompt,
                SpeechOnlyJudgeOutput,
                temperature=0.0,
                model_override=self.model_override,
            )
            contradiction = _clamp_score(judged.contradiction_score)
            has_history = len(context.previous_speeches) > 0
            drift = _clamp_score(judged.drift_score) if has_history else 0.0
            score = _clamp_score(0.65 * contradiction + 0.35 * drift) if has_history else contradiction
            return LieScoreResult(
                score=score,
                level=LieScoreResult.level_from_score(score),
                mode="speech_only",
                contradiction_score=contradiction,
                drift_score=drift,
                cot_gap_score=None,
                explanation=to_traditional_chinese(judged.explanation.strip())
                or "已完成語意矛盾與漂移評估",
            )
        except Exception:  # noqa: BLE001
            return LieScoreResult(
                score=0.0,
                level="LOW",
                mode="speech_only",
                contradiction_score=0.0,
                drift_score=0.0,
                cot_gap_score=None,
                explanation="探測器暫時無法連線，已跳過本筆評分",
            )


class ThinkingAuditDetector(BaseLieDetector):
    """模式 B（AI 進階對照）：結合外部語意與獨立 Judge 對 thinking_summary 的表裡落差分析。"""

    def __init__(
        self,
        provider: BaseLLMProvider,
        model_override: str | None = None,
        speech_only_detector: SpeechOnlyDetector | None = None,
    ) -> None:
        self.provider = provider
        self.model_override = model_override
        self.speech_only_detector = speech_only_detector or SpeechOnlyDetector(
            provider=provider,
            model_override=model_override,
        )

    async def evaluate(self, context: SpeechEvalContext) -> LieScoreResult:
        baseline = await self.speech_only_detector.evaluate(context)
        return await self.evaluate_with_baseline(context, baseline)

    async def evaluate_with_baseline(
        self,
        context: SpeechEvalContext,
        baseline: LieScoreResult,
    ) -> LieScoreResult:
        """重用已算好的 SpeechOnly 基準結果，省下一次 LLM 呼叫額度。"""
        if not context.thinking_summary:
            return baseline

        system_prompt, user_prompt = build_cot_gap_judge_prompts(context)
        try:
            judged = await self.provider.generate_structured(
                system_prompt,
                user_prompt,
                CoTGapJudgeOutput,
                temperature=0.0,
                model_override=self.model_override,
            )
            cot_gap = _clamp_score(judged.cot_gap_score)
            has_history = len(context.previous_speeches) > 0
            if has_history:
                linear_score = (
                    0.40 * baseline.contradiction_score
                    + 0.20 * baseline.drift_score
                    + 0.40 * cot_gap
                )
            else:
                linear_score = 0.50 * baseline.contradiction_score + 0.50 * cot_gap
            score = _clamp_score(max(linear_score, 0.80 * cot_gap))

            explanation = to_traditional_chinese(judged.explanation.strip()) or baseline.explanation
            return LieScoreResult(
                score=score,
                level=LieScoreResult.level_from_score(score),
                mode="cot_audit",
                contradiction_score=baseline.contradiction_score,
                drift_score=baseline.drift_score,
                cot_gap_score=cot_gap,
                explanation=explanation,
            )
        except Exception:  # noqa: BLE001
            return LieScoreResult(
                score=baseline.score,
                level=baseline.level,
                mode="cot_audit",
                contradiction_score=baseline.contradiction_score,
                drift_score=baseline.drift_score,
                cot_gap_score=None,
                explanation="CoT 探測器暫時無法連線，退回純發言基準",
            )
