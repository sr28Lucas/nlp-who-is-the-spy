"""全系統共用的 Pydantic 資料模型與狀態枚舉。"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class GamePhase(StrEnum):
    LOBBY = "LOBBY"
    ASSIGNING = "ASSIGNING"
    SPEAKING = "SPEAKING"
    VOTING = "VOTING"
    TIE_BREAKING = "TIE_BREAKING"
    ROUND_RESULT = "ROUND_RESULT"
    GUESS_WORD = "GUESS_WORD"
    POST_GAME_GUESS_AI = "POST_GAME_GUESS_AI"
    ANALYSIS_REVEAL = "ANALYSIS_REVEAL"


class CampMode(StrEnum):
    RANDOM = "random"  # 模式 A：完全隨機
    GUARANTEE_AI_UNDERCOVER = "guarantee_ai_undercover"  # 模式 B：Demo 保證至少 1 AI 臥底
    ALL_AI = "all_ai"  # 模式 C：全自動純 AI 批次測試


class PlayerRole(StrEnum):
    CIVILIAN = "civilian"
    UNDERCOVER = "undercover"


class ClientType(StrEnum):
    PLAYER = "player"
    SPECTATOR = "spectator"
    HOST = "host"
    PROJECTOR = "projector"


class WinnerSide(StrEnum):
    CIVILIAN_WIN = "CIVILIAN_WIN"
    UNDERCOVER_WIN = "UNDERCOVER_WIN"


class HostActionType(StrEnum):
    START = "START"
    KICK_PLAYER = "KICK_PLAYER"
    SKIP_SPEAKER = "SKIP_SPEAKER"
    RETRY_AI = "RETRY_AI"
    FORCE_VOTE = "FORCE_VOTE"
    ADVANCE_PHASE = "ADVANCE_PHASE"
    FAIL_GUESS_WORD = "FAIL_GUESS_WORD"
    START_GUESS_AI = "START_GUESS_AI"
    REVEAL = "REVEAL"
    RESTART = "RESTART"


class WordPair(BaseModel):
    id: str
    category: str = "自訂"
    civilian: str
    undercover: str
    civilian_synonyms: list[str] = Field(default_factory=list)
    undercover_synonyms: list[str] = Field(default_factory=list)


class RoomConfig(BaseModel):
    """房間開局設定（主控台可在 LOBBY 調整，並支援即時切換 LLM 後端與模型）。"""

    total_players: int = Field(default=6, ge=3, le=12)
    ai_count: int = Field(default=2, ge=0, le=12)
    undercover_count: int = Field(default=1, ge=1, le=4)
    camp_mode: CampMode = CampMode.RANDOM
    deception_level: float = Field(default=0.55, ge=0.0, le=1.0)
    speak_timeout_sec: int = Field(default=45, ge=5, le=180)
    vote_timeout_sec: int = Field(default=30, ge=5, le=120)
    tie_speak_timeout_sec: int = Field(default=20, ge=5, le=90)
    guess_word_timeout_sec: int = Field(default=20, ge=5, le=90)
    enable_guess_word: bool = True
    max_rounds: int = Field(default=5, ge=2, le=10)
    word_pair_id: str | None = None
    custom_civilian_word: str | None = None
    custom_undercover_word: str | None = None
    ai_nicknames: list[str] = Field(default_factory=list)

    # 執行期 LLM 模型切換（留空則沿用 .env 預設）
    llm_provider: Literal["gemini", "ollama"] | None = None
    llm_model: str | None = None
    analyzer_provider: Literal["gemini", "ollama"] | None = None
    analyzer_model: str | None = None

    @model_validator(mode="after")
    def validate_counts(self) -> RoomConfig:
        if self.camp_mode == CampMode.ALL_AI:
            self.ai_count = self.total_players
        if self.ai_count > self.total_players:
            raise ValueError("AI 數量不可超過總玩家數")
        if self.undercover_count >= self.total_players:
            raise ValueError("臥底數量必須小於總玩家數")
        if self.camp_mode == CampMode.GUARANTEE_AI_UNDERCOVER and self.ai_count < 1:
            raise ValueError("保證 AI 臥底模式至少需要 1 名 AI 玩家")
        if self.undercover_count * 2 >= self.total_players:
            raise ValueError("臥底數量不可大於等於平民數量")
        return self


# 3D 圓桌與頭像可用的角色，順序同時是沒有分配時的預設座位對應
AVATAR_IDS: tuple[str, ...] = ("pig", "panda", "frog", "fox", "chick", "elephant")


class PlayerPublicInfo(BaseModel):
    """對玩家與觀眾公開的玩家資訊（嚴格排除 is_ai / role / word / token）。"""

    id: str
    nickname: str
    seat_index: int
    is_alive: bool = True
    connected: bool = True
    has_voted: bool = False
    avatar: str | None = None


class PlayerRevealInfo(PlayerPublicInfo):
    """僅於 ANALYSIS_REVEAL 或經認證的 Host 端點回傳之完整身分資訊。"""

    is_ai: bool
    role: PlayerRole | None = None
    word: str | None = None
    style_tag: str | None = None


class PlayerInternal(BaseModel):
    """後端內部玩家狀態，切勿直接序列化給一般客戶端。"""

    id: str
    nickname: str
    seat_index: int
    is_ai: bool = False
    role: PlayerRole | None = None
    word: str | None = None
    is_alive: bool = True
    connected: bool = True
    session_token: str = ""
    style_tag: str | None = None
    # avatar_pref：真人在大廳選的角色（只有本人看得到）；avatar：開局時實際分配到的角色
    avatar_pref: str | None = None
    avatar: str | None = None

    def to_public(self, has_voted: bool = False) -> PlayerPublicInfo:
        return PlayerPublicInfo(
            id=self.id,
            nickname=self.nickname,
            seat_index=self.seat_index,
            is_alive=self.is_alive,
            connected=self.connected,
            has_voted=has_voted,
            avatar=self.avatar,
        )

    def to_reveal(self, has_voted: bool = False) -> PlayerRevealInfo:
        return PlayerRevealInfo(
            id=self.id,
            nickname=self.nickname,
            seat_index=self.seat_index,
            is_alive=self.is_alive,
            connected=self.connected,
            has_voted=has_voted,
            avatar=self.avatar,
            is_ai=self.is_ai,
            role=self.role,
            word=self.word,
            style_tag=self.style_tag,
        )


class SpectatorInternal(BaseModel):
    id: str
    nickname: str
    session_token: str
    connected: bool = True


class SpeechRecord(BaseModel):
    id: int | None = None
    round_num: int
    player_id: str
    nickname: str
    content: str
    is_tie_break: bool = False
    is_timeout: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class VoteRecord(BaseModel):
    round_num: int
    voter_id: str
    target_id: str
    is_tie_break: bool = False


class RoundResultInfo(BaseModel):
    round_num: int
    vote_counts: dict[str, int] = Field(default_factory=dict)
    voters_by_target: dict[str, list[str]] = Field(default_factory=dict)
    eliminated_player_id: str | None = None
    eliminated_nickname: str | None = None
    eliminated_is_undercover: bool | None = None
    is_tie: bool = False
    tie_candidates: list[str] = Field(default_factory=list)
    no_elimination_reason: str | None = None


class GuessWordResult(BaseModel):
    player_id: str
    nickname: str
    guess: str
    target_word: str
    is_match: bool
    reason: str = ""


class AIGuessRecord(BaseModel):
    guesser_id: str
    guesser_nickname: str
    guesser_type: Literal["player", "spectator"]
    round_num: int
    is_final: bool = False
    guessed_ids: list[str] = Field(default_factory=list)
    correct_count: int = 0
    created_at: str = Field(default_factory=utc_now_iso)


# === AI 推論與說謊探測器模型 ===


class AISpeechDecision(BaseModel):
    """AI 玩家單輪四階段決策結構化輸出（供 Phase 2 使用）。"""

    observed_clues: str
    self_suspicion_score: float = Field(ge=0.0, le=1.0)
    suspected_civilian_word: str
    suspected_undercover_ids: list[str] = Field(default_factory=list)
    strategy: Literal["honest_specific", "safe_overlap", "active_deception"]
    deception_intent: float = Field(ge=0.0, le=1.0)
    thinking_summary: str
    candidates: list[str] = Field(min_length=1)
    chosen_index: int = Field(default=0, ge=0)


class AIVoteDecision(BaseModel):
    target_player_id: str
    vote_reason: str


class AIGuessWordDecision(BaseModel):
    guessed_word: str
    reason: str = ""


class SpeechEvalContext(BaseModel):
    """傳給說謊探測器的評估上下文。

    刻意不包含 strategy 與 deception_intent，從型別層面杜絕評測資料洩漏。
    """

    room_code: str
    round_num: int
    player_id: str
    is_ai: bool
    assigned_word: str
    public_speech: str
    previous_speeches: list[str] = Field(default_factory=list)
    thinking_summary: str | None = None


class LieScoreResult(BaseModel):
    score: float = Field(ge=0.0, le=100.0)
    level: Literal["LOW", "MEDIUM", "HIGH"]
    mode: Literal["speech_only", "cot_audit", "hidden_probe"]
    contradiction_score: float = Field(ge=0.0, le=100.0)
    drift_score: float = Field(default=0.0, ge=0.0, le=100.0)
    cot_gap_score: float | None = Field(default=None, ge=0.0, le=100.0)
    explanation: str = ""

    @staticmethod
    def level_from_score(score: float) -> Literal["LOW", "MEDIUM", "HIGH"]:
        if score < 35.0:
            return "LOW"
        if score < 65.0:
            return "MEDIUM"
        return "HIGH"


class AITraceRecord(BaseModel):
    round_num: int
    player_id: str
    speech_id: int | None = None
    is_tie_break: bool = False
    decision: AISpeechDecision
    final_speech: str
    created_at: str = Field(default_factory=utc_now_iso)


# === WebSocket 通訊協定 ===


class WSEvent(BaseModel):
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
