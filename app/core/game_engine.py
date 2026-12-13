"""《誰是臥底》核心有限狀態機 (FSM) 與單房遊戲引擎。"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import secrets
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import PROJECT_ROOT, Settings, get_settings
from app.core.validator import exact_or_synonym_match, validate_human_speech
from app.core.ws_manager import ConnectionManager
from app.models.database import Database
from app.models.schemas import (
    AVATAR_IDS,
    AIGuessRecord,
    AITraceRecord,
    CampMode,
    ClientType,
    GamePhase,
    GuessWordResult,
    LieScoreResult,
    PlayerInternal,
    PlayerRole,
    RoomConfig,
    RoundResultInfo,
    SpectatorInternal,
    SpeechRecord,
    VoteRecord,
    WinnerSide,
    WordPair,
    WSEvent,
)

logger = logging.getLogger(__name__)

# 真人與 AI 共用的台灣大學生風格預設暱稱池（同風格避免靠名字辨識 AI）
SHARED_NICKNAME_POOL = [
    "阿傑",
    "小魚",
    "奶茶控",
    "阿軒",
    "柚子",
    "米糕",
    "小晴",
    "阿哲",
    "可樂",
    "包子",
    "阿凱",
    "芋圓",
    "早八超人",
    "微糖去冰",
    "蛋餅加起司",
    "宵夜獵人",
    "拿鐵人",
    "泡麵專家",
    "抹茶控",
    "雞排加辣",
    "布丁狗",
    "貓奴",
    "咖啡因",
    "冬瓜茶",
    "鹹酥雞",
    "薯條",
    "豆花",
    "小宇",
    "阿宏",
    "毛豆",
]
DEFAULT_AI_NICKNAMES = SHARED_NICKNAME_POOL

# AI 微語氣風格標籤（讓同局多位 AI 說話節奏不完全相同）
AI_STYLE_TAGS = [
    "簡短派：習慣講 4~8 字重點，不愛廢話",
    "生活經驗派：喜歡偶爾帶『我都...』『平常會...』",
    "稍微猶豫派：偶爾用『應該算...』『感覺有點...』",
    "直覺派：講話口語輕鬆，常從第一印象切入",
]

# 型別別名：供 Phase 2 掛載 AI 決策、探測器與模糊比對回呼
FuzzyWordMatcher = Callable[[str, str], Awaitable[tuple[bool, str]]]
AISpeechHook = Callable[["GameEngine", PlayerInternal], Awaitable[None]]
AIVoteHook = Callable[["GameEngine", PlayerInternal], Awaitable[None]]
AIGuessWordHook = Callable[["GameEngine", PlayerInternal], Awaitable[None]]
SpeechScoredHook = Callable[["GameEngine", PlayerInternal, SpeechRecord], Awaitable[None]]
PostGameAnalyzerHook = Callable[["GameEngine"], Awaitable[dict[str, Any]]]


class GameEngineError(ValueError):
    """非法狀態或規則違規時拋出的遊戲引擎例外。"""


class GameEngine:
    """單一遊戲房間的有限狀態機與規則引擎。

    支援互動模式（搭配 WebSocket + 計時器 + SQLite）與無頭模式（headless=True，供批次測試用）。
    """

    def __init__(
        self,
        room_code: str,
        host_token: str,
        projector_token: str,
        config: RoomConfig | None = None,
        word_bank: list[WordPair] | None = None,
        ws_manager: ConnectionManager | None = None,
        db: Database | None = None,
        *,
        settings: Settings | None = None,
        headless: bool = False,
        rng: random.Random | None = None,
        fuzzy_word_matcher: FuzzyWordMatcher | None = None,
        ai_speech_hook: AISpeechHook | None = None,
        ai_vote_hook: AIVoteHook | None = None,
        ai_guess_word_hook: AIGuessWordHook | None = None,
        speech_scored_hook: SpeechScoredHook | None = None,
        post_game_analyzer_hook: PostGameAnalyzerHook | None = None,
    ) -> None:
        self.room_code = room_code
        self.host_token = host_token
        self.projector_token = projector_token
        self.config = config or RoomConfig()
        self.word_bank = word_bank or []
        self.ws_manager = ws_manager
        self.db = db
        self.settings = settings
        self.headless = headless
        self.rng = rng or random.Random()

        # Phase 2 擴充掛鉤
        self.fuzzy_word_matcher = fuzzy_word_matcher
        self.ai_speech_hook = ai_speech_hook
        self.ai_vote_hook = ai_vote_hook
        self.ai_guess_word_hook = ai_guess_word_hook
        self.speech_scored_hook = speech_scored_hook
        self.post_game_analyzer_hook = post_game_analyzer_hook

        # 核心狀態
        self.phase: GamePhase = GamePhase.LOBBY
        self.round_num: int = 0
        self.word_pair: WordPair | None = None
        self.winner: WinnerSide | None = None
        self.win_reason_code: str | None = None
        self.win_reason: str | None = None
        self.deadline_ts: float | None = None

        # 參與者
        self.players: dict[str, PlayerInternal] = {}
        self.spectators: dict[str, SpectatorInternal] = {}
        self._player_seq: int = 0
        self._spectator_seq: int = 0

        # 回合流程狀態
        self.turn_order: list[str] = []
        self.speaking_queue: list[str] = []
        self.current_speaker_id: str | None = None
        self.is_tie_break_vote: bool = False
        self.tie_candidates: list[str] = []
        self.current_votes: dict[str, str] = {}
        self.last_round_result: RoundResultInfo | None = None
        self.guessing_player_id: str | None = None
        self.guess_word_result: GuessWordResult | None = None

        # 紀錄與賽後分析資料
        self.speeches: list[SpeechRecord] = []
        self.votes: list[VoteRecord] = []
        self.round_results: list[RoundResultInfo] = []
        self.ai_traces: list[AITraceRecord] = []
        self.lie_scores: list[dict[str, Any]] = []
        self.ai_guesses: list[AIGuessRecord] = []
        self.post_game_summary: dict[str, Any] | None = None

        # 背景任務、鎖與計時器
        self._state_lock = asyncio.Lock()
        self._phase_timer: asyncio.Task[None] | None = None
        self._active_ai_speech_task: asyncio.Task[Any] | None = None
        self._scoring_tasks: set[asyncio.Task[Any]] = set()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._revealing: bool = False
        self._speech_seq: int = 0
        self.game_number: int = 1
        self.ai_busy_info: dict[str, Any] | None = None
        self.last_archive_id: str | None = None
        self.last_export_path: str | None = None
        self.exports_dir: Path | None = None if headless else (PROJECT_ROOT / "data" / "exports")

        # 過場時間（互動模式預設值，單元測試可覆寫縮短）
        self.assigning_delay_sec: float = 3.0
        self.reading_buffer_sec: float = 3.0
        self.round_result_delay_sec: float = 4.0

        # 初始化 AI 座位（大廳中即混入，避免真人分辨）
        self._sync_ai_players()

    # =========================================================================
    # 參與者與大廳管理
    # =========================================================================

    def _next_player_id(self) -> str:
        self._player_seq += 1
        return f"p_{self._player_seq}"

    def _next_spectator_id(self) -> str:
        self._spectator_seq += 1
        return f"s_{self._spectator_seq}"

    @property
    def human_players(self) -> list[PlayerInternal]:
        return [p for p in self.players.values() if not p.is_ai]

    @property
    def ai_players(self) -> list[PlayerInternal]:
        return [p for p in self.players.values() if p.is_ai]

    @property
    def ordered_players(self) -> list[PlayerInternal]:
        return sorted(self.players.values(), key=lambda p: p.seat_index)

    @property
    def alive_players(self) -> list[PlayerInternal]:
        return [p for p in self.ordered_players if p.is_alive]

    @property
    def max_human_slots(self) -> int:
        return max(0, self.config.total_players - self.config.ai_count)

    def get_own_synonyms(self, player: PlayerInternal) -> list[str]:
        """回傳指定玩家所屬詞彙的同義詞表（僅限己方，避免任何跨陣營洩漏）。"""
        if self.word_pair is None:
            return []
        if player.role == PlayerRole.UNDERCOVER:
            return list(self.word_pair.undercover_synonyms)
        return list(self.word_pair.civilian_synonyms)

    def _pick_ai_nickname(self, used: set[str], index: int) -> str:
        if index < len(self.config.ai_nicknames):
            custom = self.config.ai_nicknames[index].strip()
            if custom and custom not in used:
                return custom
        pool = [name for name in DEFAULT_AI_NICKNAMES if name not in used]
        if pool:
            return self.rng.choice(pool)
        n = 1
        while f"玩家{n}" in used:
            n += 1
        return f"玩家{n}"

    def _reindex_seats(self) -> None:
        for idx, p in enumerate(self.ordered_players, start=1):
            p.seat_index = idx

    def _sync_ai_players(self) -> None:
        """在大廳階段同步 AI 玩家人數與配置。"""
        if self.phase != GamePhase.LOBBY:
            return

        current_ais = [p for p in self.ordered_players if p.is_ai]
        target_ai = self.config.ai_count

        if len(current_ais) > target_ai:
            for extra in current_ais[target_ai:]:
                self.players.pop(extra.id, None)
        elif len(current_ais) < target_ai:
            used_names = {p.nickname for p in self.players.values()}
            for idx in range(len(current_ais), target_ai):
                pid = self._next_player_id()
                nickname = self._pick_ai_nickname(used_names, idx)
                used_names.add(nickname)
                style_tag = AI_STYLE_TAGS[idx % len(AI_STYLE_TAGS)]
                self.players[pid] = PlayerInternal(
                    id=pid,
                    nickname=nickname,
                    seat_index=len(self.players) + 1,
                    is_ai=True,
                    connected=True,
                    session_token="",
                    style_tag=style_tag,
                )

        self._reindex_seats()

    async def update_config(self, new_config: RoomConfig) -> None:
        async with self._state_lock:
            if self.phase != GamePhase.LOBBY:
                raise GameEngineError("只能在準備大廳修改房間設定")
            if len(self.human_players) > (new_config.total_players - new_config.ai_count):
                raise GameEngineError("已加入的真人玩家數量超過新設定的真人上限")

            self.config = new_config
            self._sync_ai_players()
            await self._persist_room()
            await self._broadcast_snapshots()

    async def resume_disconnected_human(self, nickname: str) -> PlayerInternal | None:
        """用同一個暱稱接回「已斷線」的真人座位。

        外網通道重連後網址會改變，手機在新網址讀不到原本的登入資料，
        所以讓玩家重新掃碼、輸入原本的暱稱接回座位。只接回目前斷線中的座位，
        避免別人用暱稱搶走還在線上的玩家。
        """
        cleaned = nickname.strip()
        async with self._state_lock:
            for p in self.human_players:
                if p.nickname == cleaned and not p.connected:
                    return p
        return None

    async def add_human_player(self, nickname: str) -> PlayerInternal:
        async with self._state_lock:
            if self.phase != GamePhase.LOBBY:
                raise GameEngineError("遊戲已開始，無法以玩家身分加入（請改用觀眾模式）")
            cleaned = nickname.strip()
            if not cleaned or len(cleaned) > 16:
                raise GameEngineError("暱稱長度需介於 1 至 16 字")
            if len(self.human_players) >= self.max_human_slots:
                raise GameEngineError("玩家名額已滿，請改以觀眾身分加入")

            # 若與預設 AI 暱稱撞名，先幫 AI 改名，確保真人可使用自己喜歡的暱稱
            for p in self.ai_players:
                if p.nickname == cleaned:
                    used = {x.nickname for x in self.players.values()} | {cleaned}
                    p.nickname = self._pick_ai_nickname(used, 99)

            if any(p.nickname == cleaned for p in self.human_players):
                raise GameEngineError("此暱稱已被其他玩家使用，請換一個")

            pid = self._next_player_id()
            player = PlayerInternal(
                id=pid,
                nickname=cleaned,
                seat_index=len(self.players) + 1,
                is_ai=False,
                connected=True,
                session_token=secrets.token_urlsafe(24),
            )
            self.players[pid] = player
            self._reindex_seats()

            if self.db:
                await self.db.upsert_player(self.room_code, player)
            await self._broadcast_snapshots()
            return player

    async def add_spectator(self, nickname: str) -> SpectatorInternal:
        async with self._state_lock:
            cleaned = nickname.strip()
            if not cleaned or len(cleaned) > 16:
                raise GameEngineError("暱稱長度需介於 1 至 16 字")
            sid = self._next_spectator_id()
            spectator = SpectatorInternal(
                id=sid,
                nickname=cleaned,
                session_token=secrets.token_urlsafe(24),
                connected=True,
            )
            self.spectators[sid] = spectator
            await self._broadcast_snapshots()
            return spectator

    async def kick_player(self, player_id: str) -> None:
        async with self._state_lock:
            if self.phase != GamePhase.LOBBY:
                raise GameEngineError("僅能在準備大廳踢出玩家")
            player = self.players.get(player_id)
            if player is None:
                raise GameEngineError("找不到指定玩家")
            if player.is_ai:
                raise GameEngineError("請透過調整 AI 數量來移除 AI 玩家")
            self.players.pop(player_id, None)
            self._reindex_seats()
            if self.db:
                await self.db.delete_player(self.room_code, player_id)

        if self.ws_manager:
            await self.ws_manager.close_client(
                self.room_code,
                ClientType.PLAYER,
                player_id,
                code=4003,
                reason="已被主持人移出房間",
            )
        await self._broadcast_snapshots()

    def set_connection_status(
        self, client_type: ClientType, client_id: str, connected: bool
    ) -> None:
        if client_type == ClientType.PLAYER and client_id in self.players:
            self.players[client_id].connected = connected
        elif client_type == ClientType.SPECTATOR and client_id in self.spectators:
            self.spectators[client_id].connected = connected

    # =========================================================================
    # 開局與陣營／詞彙分配
    # =========================================================================

    def _select_word_pair(self, explicit_pair: WordPair | None = None) -> WordPair:
        if explicit_pair is not None:
            return explicit_pair
        if self.config.custom_civilian_word and self.config.custom_undercover_word:
            return WordPair(
                id="custom",
                category="自訂",
                civilian=self.config.custom_civilian_word.strip(),
                undercover=self.config.custom_undercover_word.strip(),
            )
        picked: WordPair | None = None
        if self.config.word_pair_id:
            for wp in self.word_bank:
                if wp.id == self.config.word_pair_id:
                    picked = wp
                    break
        if picked is None:
            if self.word_bank:
                picked = self.rng.choice(self.word_bank)
            else:
                picked = WordPair(
                    id="fallback",
                    category="飲品",
                    civilian="牛奶",
                    undercover="豆漿",
                    civilian_synonyms=["鮮奶"],
                    undercover_synonyms=["豆奶"],
                )
        if self.rng.random() < 0.5:
            return WordPair(
                id=picked.id,
                category=picked.category,
                civilian=picked.undercover,
                undercover=picked.civilian,
                civilian_synonyms=list(picked.undercover_synonyms),
                undercover_synonyms=list(picked.civilian_synonyms),
            )
        return picked.model_copy(deep=True)

    def _assign_roles_and_words(self, word_pair: WordPair) -> None:
        all_players = self.ordered_players
        undercover_count = self.config.undercover_count

        if undercover_count >= len(all_players) or undercover_count * 2 >= len(all_players):
            raise GameEngineError("目前玩家人數不足以分配指定數量的臥底")

        undercover_ids: set[str] = set()
        if self.config.camp_mode == CampMode.GUARANTEE_AI_UNDERCOVER:
            ais = [p.id for p in all_players if p.is_ai]
            if not ais:
                raise GameEngineError("保證 AI 臥底模式需要至少 1 名 AI 玩家")
            first_spy = self.rng.choice(ais)
            undercover_ids.add(first_spy)
            remaining_needed = undercover_count - 1
            if remaining_needed > 0:
                others = [p.id for p in all_players if p.id != first_spy]
                undercover_ids.update(self.rng.sample(others, remaining_needed))
        else:
            picked = self.rng.sample([p.id for p in all_players], undercover_count)
            undercover_ids.update(picked)

        for p in all_players:
            p.is_alive = True
            if p.id in undercover_ids:
                p.role = PlayerRole.UNDERCOVER
                p.word = word_pair.undercover
            else:
                p.role = PlayerRole.CIVILIAN
                p.word = word_pair.civilian

    async def set_avatar_preference(self, player_id: str, avatar: str | None) -> None:
        """真人在大廳選想要的角色；傳 None 代表交給系統隨機。"""
        async with self._state_lock:
            if self.phase != GamePhase.LOBBY:
                raise GameEngineError("開局後不能更換角色")
            player = self.players.get(player_id)
            if player is None or player.is_ai:
                raise GameEngineError("無效的玩家身分")
            if avatar is not None and avatar not in AVATAR_IDS:
                raise GameEngineError("沒有這個角色")
            player.avatar_pref = avatar
        await self._broadcast_snapshots()

    def _assign_avatars(self, order: list[PlayerInternal]) -> None:
        """開局時分配角色：真人選的優先，其餘隨機。

        order 是已經洗過的座位順序，所以兩位真人選到同一隻時等於隨機決定誰拿到。
        沒拿到的人、沒選的人和 AI 都從目前最少人用的角色裡隨機抽。
        6 人以內角色不重複；超過 6 人時每個角色最多 ceil(n / 6) 位。
        用獨立的亂數（不動 self.rng），避免改變發牌與座位的亂數序列。
        """
        rng = random.Random(f"{self.host_token}:{self.game_number}:{','.join(self.turn_order)}")
        cap = -(-len(order) // len(AVATAR_IDS))
        counts = dict.fromkeys(AVATAR_IDS, 0)
        pending: list[PlayerInternal] = []
        for p in order:
            wish = None if p.is_ai else p.avatar_pref
            if wish in counts and counts[wish] < cap:
                p.avatar = wish
                counts[wish] += 1
            else:
                pending.append(p)
        for p in pending:
            fewest = min(counts.values())
            p.avatar = rng.choice([a for a in AVATAR_IDS if counts[a] == fewest])
            counts[p.avatar] += 1

    async def start_game(self, word_pair: WordPair | None = None) -> None:
        async with self._state_lock:
            if self.phase != GamePhase.LOBBY:
                raise GameEngineError("遊戲已經進行中，無法重複開始")

            self._sync_ai_players()
            if len(self.players) < 3:
                raise GameEngineError("至少需要 3 位玩家（含 AI）才能開始遊戲")

            self.word_pair = self._select_word_pair(word_pair)
            self._assign_roles_and_words(self.word_pair)

            # 重置賽局狀態
            self._revealing = False
            self.round_num = 1
            self.winner = None
            self.win_reason_code = None
            self.win_reason = None
            self.speeches.clear()
            self.votes.clear()
            self.round_results.clear()
            self.ai_traces.clear()
            self.lie_scores.clear()
            self.ai_guesses.clear()
            self.post_game_summary = None
            self.current_votes.clear()
            self.is_tie_break_vote = False
            self.tie_candidates.clear()
            self.last_round_result = None
            self.guessing_player_id = None
            self.guess_word_result = None

            # 隨機打亂座位與發言順序（避免 AI 永遠排在最後幾個座位被看出來！）
            shuffled = list(self.players.values())
            self.rng.shuffle(shuffled)
            for idx, p in enumerate(shuffled, start=1):
                p.seat_index = idx
            self.turn_order = [p.id for p in shuffled]
            self._assign_avatars(shuffled)

            await self._persist_room()
            if self.db:
                for p in shuffled:
                    await self.db.upsert_player(self.room_code, p)

            # 進入 ASSIGNING 階段並私密推送詞彙
            await self._enter_phase(
                GamePhase.ASSIGNING,
                timeout_sec=0 if self.headless else int(self.assigning_delay_sec),
            )

            if self.ws_manager:
                for p in shuffled:
                    if not p.is_ai and p.word:
                        await self.ws_manager.send_to_client(
                            self.room_code,
                            p.id,
                            WSEvent(type="YOUR_WORD", payload={"word": p.word}),
                        )

        if self.headless:
            await self._begin_speaking_round()
        else:
            self._schedule_timer(self.assigning_delay_sec, self._begin_speaking_round)

    # =========================================================================
    # 發言階段 (SPEAKING / TIE_BREAKING)
    # =========================================================================

    async def _begin_speaking_round(self) -> None:
        async with self._state_lock:
            self.is_tie_break_vote = False
            self.tie_candidates = []
            self.current_votes.clear()
            self.speaking_queue = [
                pid for pid in self.turn_order if pid in self.players and self.players[pid].is_alive
            ]
            if not self.speaking_queue:
                raise GameEngineError("場上已無存活玩家")

            self.current_speaker_id = self.speaking_queue.pop(0)
            await self._enter_phase(
                GamePhase.SPEAKING,
                timeout_sec=0 if self.headless else self.config.speak_timeout_sec,
            )
        await self._on_speaker_turn_started()

    async def _begin_tie_breaking(self, candidates: list[str]) -> None:
        async with self._state_lock:
            self.is_tie_break_vote = True
            self.tie_candidates = list(candidates)
            self.current_votes.clear()
            self.speaking_queue = list(candidates)
            self.current_speaker_id = self.speaking_queue.pop(0)

            await self._enter_phase(
                GamePhase.TIE_BREAKING,
                timeout_sec=0 if self.headless else self.config.tie_speak_timeout_sec,
            )
        await self._on_speaker_turn_started()

    async def _on_speaker_turn_started(self) -> None:
        speaker_id = self.current_speaker_id
        if speaker_id is None:
            return
        speaker = self.players[speaker_id]

        if not self.headless:
            timeout = (
                self.config.tie_speak_timeout_sec
                if self.phase == GamePhase.TIE_BREAKING
                else self.config.speak_timeout_sec
            )
            self._schedule_timer(float(timeout), self._on_speak_timeout, expected_speaker=speaker_id)

        if speaker.is_ai and self.ai_speech_hook is not None:
            if self.headless:
                await self.ai_speech_hook(self, speaker)
            else:
                self._cancel_active_ai_speech_task()
                task = asyncio.create_task(self.ai_speech_hook(self, speaker))
                self._active_ai_speech_task = task
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

    async def _on_speak_timeout(self, expected_speaker: str | None = None) -> None:
        if self.phase not in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
            return
        if expected_speaker and self.current_speaker_id != expected_speaker:
            return
        if self.current_speaker_id is None:
            return
        try:
            await self.submit_speech(
                self.current_speaker_id,
                "（思考太久跳過）",
                is_timeout=True,
            )
        except GameEngineError:
            return

    async def submit_speech(
        self,
        player_id: str,
        content: str,
        *,
        is_timeout: bool = False,
        ai_trace: AITraceRecord | None = None,
    ) -> tuple[bool, str | None]:
        """提交單次發言（同時適用於 SPEAKING 與 TIE_BREAKING）。"""
        next_action: str = "reading_buffer"
        speech_to_score: tuple[PlayerInternal, SpeechRecord] | None = None

        async with self._state_lock:
            if self.phase not in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
                raise GameEngineError("目前不在發言階段")
            if player_id != self.current_speaker_id:
                raise GameEngineError("尚未輪到你發言")

            player = self.players.get(player_id)
            if player is None or not player.is_alive:
                raise GameEngineError("無效的發言玩家")

            if not is_timeout and not player.is_ai:
                existing = [s.content for s in self.speeches if not s.is_timeout]
                ok, err = validate_human_speech(
                    content,
                    player.word or "",
                    own_synonyms=self.get_own_synonyms(player),
                    existing_speeches=existing,
                )
                if not ok:
                    if self.ws_manager:
                        await self.ws_manager.send_to_client(
                            self.room_code,
                            player_id,
                            WSEvent(type="SPEECH_REJECTED", payload={"reason": err}),
                        )
                    return False, err

            self._cancel_timer()
            self._cancel_active_ai_speech_task()
            self.ai_busy_info = None
            self._speech_seq += 1
            speech = SpeechRecord(
                id=self._speech_seq,
                round_num=self.round_num,
                player_id=player.id,
                nickname=player.nickname,
                content=content.strip(),
                is_tie_break=(self.phase == GamePhase.TIE_BREAKING),
                is_timeout=is_timeout,
            )
            if self.db:
                db_id = await self.db.save_speech(
                    self.room_code, speech, game_number=self.game_number
                )
                speech.id = db_id
            self.speeches.append(speech)

            if ai_trace is not None:
                ai_trace.speech_id = speech.id
                ai_trace.is_tie_break = speech.is_tie_break
                await self.record_ai_trace(ai_trace)

            if self.ws_manager:
                await self.ws_manager.broadcast(
                    self.room_code,
                    WSEvent(type="SPEECH_ADDED", payload=speech.model_dump(mode="json")),
                )

            if not is_timeout and self.speech_scored_hook is not None:
                speech_to_score = (player, speech)

            # 推進至下一位發言者或投票階段
            if self.speaking_queue:
                self.current_speaker_id = self.speaking_queue.pop(0)
                timeout = (
                    self.config.tie_speak_timeout_sec
                    if self.phase == GamePhase.TIE_BREAKING
                    else self.config.speak_timeout_sec
                )
                self.deadline_ts = None if self.headless else (time.time() + timeout)
                await self._broadcast_snapshots()
                next_action = "next_speaker"
            else:
                self.current_speaker_id = None
                if self.headless:
                    next_action = "enter_voting"
                else:
                    # 最後一位發言完畢後給予閱讀緩衝
                    self.deadline_ts = time.time() + self.reading_buffer_sec
                    await self._broadcast_snapshots()
                    self._schedule_timer(self.reading_buffer_sec, self._enter_voting)
                    next_action = "reading_buffer"

        # 非同步觸發說謊探測器（與遊戲主流程並行，不卡頓，並於 _scoring_tasks 追蹤供賽後等待）
        if speech_to_score is not None and self.speech_scored_hook is not None:
            scored_player, scored_speech = speech_to_score
            if self.headless:
                await self.speech_scored_hook(self, scored_player, scored_speech)
            else:
                task = asyncio.create_task(
                    self.speech_scored_hook(self, scored_player, scored_speech)
                )
                self._scoring_tasks.add(task)
                task.add_done_callback(self._scoring_tasks.discard)
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

        if next_action == "next_speaker":
            await self._on_speaker_turn_started()
        elif next_action == "enter_voting":
            await self._enter_voting()

        return True, None

    async def skip_current_speaker(self) -> None:
        """主控台救場：強制跳過當前發言者。"""
        if self.phase not in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
            raise GameEngineError("目前不在發言階段")
        if self.current_speaker_id is None:
            raise GameEngineError("目前沒有等待中的發言者")
        await self.submit_speech(
            self.current_speaker_id,
            "（主持人跳過本輪發言）",
            is_timeout=True,
        )

    async def retry_current_ai_speech(self) -> None:
        """主控台救場：重新觸發當前 AI 玩家發言。"""
        async with self._state_lock:
            if self.phase not in (GamePhase.SPEAKING, GamePhase.TIE_BREAKING):
                raise GameEngineError("目前不在發言階段")
            if self.current_speaker_id is None:
                raise GameEngineError("目前沒有等待中的發言者")
            speaker = self.players[self.current_speaker_id]
            if not speaker.is_ai:
                raise GameEngineError("當前發言者不是 AI 玩家")
            if self.ai_speech_hook is None:
                raise GameEngineError("尚未掛載 AI 發言模組")
            hook = self.ai_speech_hook
            if not self.headless:
                self._cancel_active_ai_speech_task()
                task = asyncio.create_task(hook(self, speaker))
                self._active_ai_speech_task = task
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
                return
        await hook(self, speaker)

    # =========================================================================
    # 投票與平票處理 (VOTING -> TIE_BREAKING / ROUND_RESULT)
    # =========================================================================

    def get_valid_vote_targets(self, voter_id: str) -> list[str]:
        if self.is_tie_break_vote:
            return [
                pid
                for pid in self.tie_candidates
                if pid != voter_id and pid in self.players and self.players[pid].is_alive
            ]
        return [p.id for p in self.alive_players if p.id != voter_id]

    async def _enter_voting(self) -> None:
        async with self._state_lock:
            self.current_votes.clear()
            await self._enter_phase(
                GamePhase.VOTING,
                timeout_sec=0 if self.headless else self.config.vote_timeout_sec,
            )
            if not self.headless:
                self._schedule_timer(float(self.config.vote_timeout_sec), self.tally_votes)
            alive_ais = [p for p in self.alive_players if p.is_ai]

        # 觸發所有存活 AI 進行投票
        if self.ai_vote_hook is not None:
            for p in alive_ais:
                if self.headless:
                    await self.ai_vote_hook(self, p)
                else:
                    self._spawn_background(self.ai_vote_hook(self, p))

    async def submit_vote(self, voter_id: str, target_id: str) -> None:
        should_tally = False
        async with self._state_lock:
            if self.phase != GamePhase.VOTING:
                raise GameEngineError("目前不在投票階段")

            voter = self.players.get(voter_id)
            if voter is None or not voter.is_alive:
                raise GameEngineError("只有存活玩家可以投票")
            if voter_id in self.current_votes:
                raise GameEngineError("本輪已經投過票了")

            valid_targets = self.get_valid_vote_targets(voter_id)
            if target_id not in valid_targets:
                raise GameEngineError("無效的投票對象")

            self.current_votes[voter_id] = target_id
            vote = VoteRecord(
                round_num=self.round_num,
                voter_id=voter_id,
                target_id=target_id,
                is_tie_break=self.is_tie_break_vote,
            )
            self.votes.append(vote)
            if self.db:
                await self.db.save_vote(self.room_code, vote, game_number=self.game_number)

            await self._broadcast_snapshots()

            # 檢查是否所有可投票的存活玩家皆已投票
            eligible_voters = [
                p.id for p in self.alive_players if self.get_valid_vote_targets(p.id)
            ]
            if all(vid in self.current_votes for vid in eligible_voters):
                should_tally = True

        if should_tally:
            try:
                await self.tally_votes()
            except GameEngineError:
                pass

    async def tally_votes(self) -> RoundResultInfo:
        """計票並決定出局者、進入 PK 或無人出局。"""
        entered_tie_breaking = False
        async with self._state_lock:
            if self.phase != GamePhase.VOTING:
                raise GameEngineError("目前不在投票階段")

            self._cancel_timer()

            vote_counts: dict[str, int] = dict(Counter(self.current_votes.values()))
            voters_by_target: dict[str, list[str]] = {}
            for vid, tid in self.current_votes.items():
                voters_by_target.setdefault(tid, []).append(vid)

            # 完全無人投票（例如全員超時）→ 視為無人出局
            if not vote_counts:
                result = RoundResultInfo(
                    round_num=self.round_num,
                    vote_counts={},
                    voters_by_target={},
                    is_tie=False,
                    no_elimination_reason="本輪無人投票，無人出局",
                )
                await self._apply_round_result_locked(result)
            else:
                max_votes = max(vote_counts.values())
                top_candidates = [
                    pid
                    for pid in self.turn_order
                    if vote_counts.get(pid, 0) == max_votes
                ]

                if len(top_candidates) == 1:
                    eliminated = self.players[top_candidates[0]]
                    eliminated.is_alive = False
                    if self.db:
                        await self.db.upsert_player(self.room_code, eliminated)
                    result = RoundResultInfo(
                        round_num=self.round_num,
                        vote_counts=vote_counts,
                        voters_by_target=voters_by_target,
                        eliminated_player_id=eliminated.id,
                        eliminated_nickname=eliminated.nickname,
                        eliminated_is_undercover=(eliminated.role == PlayerRole.UNDERCOVER),
                        is_tie=False,
                    )
                    await self._apply_round_result_locked(result)
                elif not self.is_tie_break_vote:
                    # 平票處理：第 1 次平票進入 PK；第 2 次仍平票則本輪無人出局（防死鎖）
                    result = RoundResultInfo(
                        round_num=self.round_num,
                        vote_counts=vote_counts,
                        voters_by_target=voters_by_target,
                        is_tie=True,
                        tie_candidates=top_candidates,
                    )
                    self.last_round_result = result
                    self.round_results.append(result)
                    if self.ws_manager:
                        await self.ws_manager.broadcast(
                            self.room_code,
                            WSEvent(type="ROUND_RESULT", payload=result.model_dump(mode="json")),
                        )
                    self.is_tie_break_vote = True
                    self.tie_candidates = list(top_candidates)
                    self.current_votes.clear()
                    self.speaking_queue = list(top_candidates)
                    self.current_speaker_id = self.speaking_queue.pop(0)
                    await self._enter_phase(
                        GamePhase.TIE_BREAKING,
                        timeout_sec=0 if self.headless else self.config.tie_speak_timeout_sec,
                    )
                    entered_tie_breaking = True
                else:
                    result = RoundResultInfo(
                        round_num=self.round_num,
                        vote_counts=vote_counts,
                        voters_by_target=voters_by_target,
                        is_tie=True,
                        tie_candidates=top_candidates,
                        no_elimination_reason="平票重投仍平票，本輪無人出局",
                    )
                    await self._apply_round_result_locked(result)

        if entered_tie_breaking:
            await self._on_speaker_turn_started()
        elif self.headless:
            await self.proceed_after_round_result()
        else:
            self._schedule_timer(self.round_result_delay_sec, self.proceed_after_round_result)
        return result

    async def _apply_round_result_locked(self, result: RoundResultInfo) -> None:
        self.last_round_result = result
        self.round_results.append(result)
        await self._enter_phase(
            GamePhase.ROUND_RESULT,
            timeout_sec=0 if self.headless else int(self.round_result_delay_sec),
        )
        if self.ws_manager:
            await self.ws_manager.broadcast(
                self.room_code,
                WSEvent(type="ROUND_RESULT", payload=result.model_dump(mode="json")),
            )

    async def _enter_round_result(self, result: RoundResultInfo) -> RoundResultInfo:
        async with self._state_lock:
            await self._apply_round_result_locked(result)
        if self.headless:
            await self.proceed_after_round_result()
        else:
            self._schedule_timer(self.round_result_delay_sec, self.proceed_after_round_result)
        return result

    # =========================================================================
    # 勝負判定與翻盤猜詞 (ROUND_RESULT -> GUESS_WORD / POST_GAME_GUESS_AI / SPEAKING)
    # =========================================================================

    def _count_alive_by_role(self) -> tuple[int, int]:
        alive_civ = sum(
            1 for p in self.alive_players if p.role == PlayerRole.CIVILIAN
        )
        alive_spy = sum(
            1 for p in self.alive_players if p.role == PlayerRole.UNDERCOVER
        )
        return alive_civ, alive_spy

    async def proceed_after_round_result(self) -> None:
        """根據本輪結果判定勝負、觸發猜詞翻盤或進入下一輪。"""
        post_action: str | None = None
        guess_spy: PlayerInternal | None = None

        async with self._state_lock:
            if self.phase != GamePhase.ROUND_RESULT:
                return
            self._cancel_timer()

            alive_civ, alive_spy = self._count_alive_by_role()

            # 1. 臥底全滅
            if alive_spy == 0:
                eliminated_id = (
                    self.last_round_result.eliminated_player_id
                    if self.last_round_result
                    else None
                )
                if (
                    self.config.enable_guess_word
                    and eliminated_id is not None
                    and self.guess_word_result is None
                ):
                    self.guessing_player_id = eliminated_id
                    await self._enter_phase(
                        GamePhase.GUESS_WORD,
                        timeout_sec=0 if self.headless else self.config.guess_word_timeout_sec,
                    )
                    if not self.headless:
                        self._schedule_timer(
                            float(self.config.guess_word_timeout_sec),
                            self.fail_guess_word,
                        )
                    guess_spy = self.players[eliminated_id]
                    post_action = "guess_word"
                else:
                    should_reveal = await self._apply_finish_game_locked(
                        WinnerSide.CIVILIAN_WIN,
                        reason_code="ALL_UNDERCOVERS_ELIMINATED",
                        reason="所有臥底皆已被投票出局，平民陣營獲勝！",
                    )
                    if should_reveal:
                        post_action = "reveal"

            # 2. 臥底人數大於等於平民
            elif alive_spy >= alive_civ:
                should_reveal = await self._apply_finish_game_locked(
                    WinnerSide.UNDERCOVER_WIN,
                    reason_code="UNDERCOVER_OUTNUMBERED",
                    reason=f"存活臥底人數（{alive_spy} 人）已大於等於平民（{alive_civ} 人），臥底陣營壓制獲勝！",
                )
                if should_reveal:
                    post_action = "reveal"

            # 3. 達到最大回合上限，臥底存活勝利
            elif self.round_num >= self.config.max_rounds:
                should_reveal = await self._apply_finish_game_locked(
                    WinnerSide.UNDERCOVER_WIN,
                    reason_code="MAX_ROUNDS_SURVIVED",
                    reason=f"撐滿最大 {self.config.max_rounds} 回合且仍有臥底存活，臥底潛伏獲勝！",
                )
                if should_reveal:
                    post_action = "reveal"

            # 4. 勝負未分，進入下一輪
            else:
                self.round_num += 1
                self.is_tie_break_vote = False
                self.tie_candidates = []
                self.current_votes.clear()
                self.speaking_queue = [
                    pid
                    for pid in self.turn_order
                    if pid in self.players and self.players[pid].is_alive
                ]
                if not self.speaking_queue:
                    raise GameEngineError("場上已無存活玩家")
                self.current_speaker_id = self.speaking_queue.pop(0)
                await self._enter_phase(
                    GamePhase.SPEAKING,
                    timeout_sec=0 if self.headless else self.config.speak_timeout_sec,
                )
                post_action = "next_round"

        if post_action == "guess_word" and guess_spy is not None:
            if guess_spy.is_ai and self.ai_guess_word_hook is not None:
                if self.headless:
                    await self.ai_guess_word_hook(self, guess_spy)
                else:
                    self._spawn_background(self.ai_guess_word_hook(self, guess_spy))
        elif post_action == "reveal":
            await self.reveal_analysis()
        elif post_action == "next_round":
            await self._on_speaker_turn_started()

    async def _enter_guess_word(self, spy_player_id: str) -> None:
        async with self._state_lock:
            self.guessing_player_id = spy_player_id
            await self._enter_phase(
                GamePhase.GUESS_WORD,
                timeout_sec=0 if self.headless else self.config.guess_word_timeout_sec,
            )
            if not self.headless:
                self._schedule_timer(
                    float(self.config.guess_word_timeout_sec),
                    self.fail_guess_word,
                )
            spy = self.players[spy_player_id]

        if spy.is_ai and self.ai_guess_word_hook is not None:
            if self.headless:
                await self.ai_guess_word_hook(self, spy)
            else:
                self._spawn_background(self.ai_guess_word_hook(self, spy))

    async def submit_guess_word(self, player_id: str, guess: str) -> GuessWordResult:
        should_reveal = False
        async with self._state_lock:
            if self.phase != GamePhase.GUESS_WORD:
                raise GameEngineError("目前不在猜詞翻盤階段")
            if player_id != self.guessing_player_id:
                raise GameEngineError("僅剛出局的最後一名臥底可以猜詞")
            if self.word_pair is None:
                raise GameEngineError("詞彙組遺失")

            self._cancel_timer()
            cleaned = guess.strip()
            target = self.word_pair.civilian

            is_match = exact_or_synonym_match(
                cleaned, target, self.word_pair.civilian_synonyms
            )
            reason = "精確或同義詞命中" if is_match else ""

            if not is_match and cleaned and self.fuzzy_word_matcher is not None:
                try:
                    is_match, reason = await self.fuzzy_word_matcher(cleaned, target)
                except Exception:  # noqa: BLE001
                    is_match = False
                    reason = "語意比對失敗，退回精確比對未命中"
            elif not is_match:
                reason = "未命中平民詞彙"

            spy = self.players[player_id]
            result = GuessWordResult(
                player_id=player_id,
                nickname=spy.nickname,
                guess=cleaned,
                target_word=target,
                is_match=is_match,
                reason=reason,
            )
            self.guess_word_result = result

            if is_match:
                should_reveal = await self._apply_finish_game_locked(
                    WinnerSide.UNDERCOVER_WIN,
                    reason_code="GUESS_WORD_FLIP",
                    reason=f"最後臥底「{spy.nickname}」出局後猜中平民詞「{target}」（作答：{cleaned}），成功逆轉翻盤！",
                )
            else:
                should_reveal = await self._apply_finish_game_locked(
                    WinnerSide.CIVILIAN_WIN,
                    reason_code="GUESS_WORD_FAILED",
                    reason=f"最後臥底「{spy.nickname}」出局後猜詞「{cleaned or '未作答'}」失敗（正確為「{target}」），平民守住勝利！",
                )

        if should_reveal:
            await self.reveal_analysis()
        return result

    async def fail_guess_word(self) -> GuessWordResult:
        should_reveal = False
        async with self._state_lock:
            if self.phase != GamePhase.GUESS_WORD:
                raise GameEngineError("目前不在猜詞翻盤階段")
            self._cancel_timer()
            spy_id = self.guessing_player_id or ""
            spy_name = self.players[spy_id].nickname if spy_id in self.players else ""
            target = self.word_pair.civilian if self.word_pair else ""
            result = GuessWordResult(
                player_id=spy_id,
                nickname=spy_name,
                guess="",
                target_word=target,
                is_match=False,
                reason="猜詞超時或主持人判定翻盤失敗",
            )
            self.guess_word_result = result
            should_reveal = await self._apply_finish_game_locked(
                WinnerSide.CIVILIAN_WIN,
                reason_code="GUESS_WORD_TIMEOUT",
                reason=f"最後臥底「{spy_name}」猜詞超時或放棄翻盤（平民詞為「{target}」），平民獲勝！",
            )

        if should_reveal:
            await self.reveal_analysis()
        return result

    # =========================================================================
    # 賽後猜 AI、揭曉與再開一局
    # =========================================================================

    async def _apply_finish_game_locked(
        self,
        winner: WinnerSide,
        *,
        reason_code: str = "GAME_OVER",
        reason: str = "",
    ) -> bool:
        self._cancel_timer()
        self.winner = winner
        self.win_reason_code = reason_code
        self.win_reason = reason or (
            "平民陣營達成勝利條件" if winner == WinnerSide.CIVILIAN_WIN else "臥底陣營達成勝利條件"
        )
        await self._persist_room()

        # 無頭純 AI 批次模式直接進入 ANALYSIS_REVEAL；互動模式先進入 POST_GAME_GUESS_AI
        if self.headless and self.config.camp_mode == CampMode.ALL_AI:
            return True
        await self._enter_phase(GamePhase.POST_GAME_GUESS_AI)
        return False

    async def _finish_game(
        self,
        winner: WinnerSide,
        *,
        reason_code: str = "GAME_OVER",
        reason: str = "",
    ) -> None:
        async with self._state_lock:
            should_reveal = await self._apply_finish_game_locked(
                winner, reason_code=reason_code, reason=reason
            )
        if should_reveal:
            await self.reveal_analysis()

    async def submit_ai_guess(
        self,
        guesser_id: str,
        guesser_type: ClientType,
        suspected_ai_ids: list[str],
        *,
        is_final: bool = True,
    ) -> AIGuessRecord:
        async with self._state_lock:
            if guesser_type not in (ClientType.PLAYER, ClientType.SPECTATOR):
                raise GameEngineError("僅玩家或觀眾可參與猜 AI 投票")

            if is_final and self.phase != GamePhase.POST_GAME_GUESS_AI:
                raise GameEngineError("目前不在賽後全班猜 AI 階段")
            if not is_final and guesser_type != ClientType.SPECTATOR:
                raise GameEngineError("僅觀眾可於對局進行中每輪標記猜測")
            if not is_final and self.phase not in (
                GamePhase.SPEAKING,
                GamePhase.VOTING,
                GamePhase.TIE_BREAKING,
                GamePhase.ROUND_RESULT,
            ):
                raise GameEngineError("目前階段不可送出每輪觀眾猜測")

            if guesser_type == ClientType.PLAYER:
                guesser = self.players.get(guesser_id)
                if guesser is None or guesser.is_ai:
                    raise GameEngineError("無效的玩家身分")
                guesser_nickname = guesser.nickname
            else:
                spec = self.spectators.get(guesser_id)
                if spec is None:
                    raise GameEngineError("無效的觀眾身分")
                guesser_nickname = spec.nickname

            # 去重且過濾無效 ID，並限制最多選 ai_count 位（若 ai_count == 0 則允許空陣列）
            unique_ids: list[str] = []
            for pid in suspected_ai_ids:
                if pid in self.players and pid != guesser_id and pid not in unique_ids:
                    unique_ids.append(pid)
            max_picks = max(1, len(self.ai_players)) if self.ai_players else 0
            if len(unique_ids) > max_picks:
                unique_ids = unique_ids[:max_picks]

            true_ai_ids = {p.id for p in self.ai_players}
            correct_count = sum(1 for pid in unique_ids if pid in true_ai_ids)

            # 若同一人在同一輪（或最終投票）重複送出，覆蓋最新選擇
            self.ai_guesses = [
                g
                for g in self.ai_guesses
                if not (
                    g.guesser_id == guesser_id
                    and g.is_final == is_final
                    and (is_final or g.round_num == self.round_num)
                )
            ]

            record = AIGuessRecord(
                guesser_id=guesser_id,
                guesser_nickname=guesser_nickname,
                guesser_type="player" if guesser_type == ClientType.PLAYER else "spectator",
                round_num=self.round_num,
                is_final=is_final,
                guessed_ids=unique_ids,
                correct_count=correct_count,
            )
            self.ai_guesses.append(record)
            if self.db:
                await self.db.save_ai_guess(
                    self.room_code, record, game_number=self.game_number
                )

            await self._broadcast_snapshots()
            return record

    async def start_post_game_guess_ai(self) -> None:
        """主控台手動切入全班猜 AI 階段。"""
        async with self._state_lock:
            if self.phase == GamePhase.LOBBY:
                raise GameEngineError("尚未開局，無法切入全班猜 AI")
            self._cancel_timer()
            self._cancel_active_ai_speech_task()
            self.ai_busy_info = None
            await self._enter_phase(GamePhase.POST_GAME_GUESS_AI)

    async def record_ai_trace(self, trace: AITraceRecord) -> None:
        self.ai_traces.append(trace)
        if self.db:
            await self.db.save_ai_trace(
                self.room_code, trace, game_number=self.game_number
            )
        # 僅即時推播更新給 Host 上帝視角，絕不傳給玩家／觀眾／投影幕
        if self.ws_manager:
            targets = {ClientType.HOST}
            if self.phase == GamePhase.ANALYSIS_REVEAL:
                targets.add(ClientType.PROJECTOR)
            for ctype in targets:
                cid = "host" if ctype == ClientType.HOST else "projector"
                snap = self.build_state_snapshot(ctype, cid)
                await self.ws_manager.broadcast(
                    self.room_code,
                    WSEvent(type="FULL_STATE_SYNC", payload=snap),
                    only_client_types={ctype},
                )

    async def record_lie_score(
        self,
        round_num: int,
        player_id: str,
        speech_id: int | None,
        result: LieScoreResult,
    ) -> None:
        entry = {
            "round_num": round_num,
            "player_id": player_id,
            "speech_id": speech_id,
            **result.model_dump(mode="json"),
        }
        self.lie_scores.append(entry)
        if self.db:
            await self.db.save_lie_score(
                self.room_code,
                round_num,
                player_id,
                speech_id,
                result,
                game_number=self.game_number,
            )
        if self.ws_manager:
            targets = {ClientType.HOST}
            if self.phase == GamePhase.ANALYSIS_REVEAL:
                targets.add(ClientType.PROJECTOR)
            for ctype in targets:
                cid = "host" if ctype == ClientType.HOST else "projector"
                snap = self.build_state_snapshot(ctype, cid)
                await self.ws_manager.broadcast(
                    self.room_code,
                    WSEvent(type="FULL_STATE_SYNC", payload=snap),
                    only_client_types={ctype},
                )

    def _compute_turing_group(self, guesses: list[AIGuessRecord]) -> dict[str, Any]:
        total_voters = len(guesses)
        ai_count = len(self.ai_players)
        perfect_match_count = sum(
            1 for g in guesses if ai_count > 0 and g.correct_count == ai_count
        )
        suspected_counts: dict[str, int] = {p.id: 0 for p in self.ordered_players}
        for g in guesses:
            for pid in g.guessed_ids:
                if pid in suspected_counts:
                    suspected_counts[pid] += 1

        player_suspicion_rates = [
            {
                "player_id": p.id,
                "nickname": p.nickname,
                "is_ai": p.is_ai,
                "votes": suspected_counts[p.id],
                "rate": round((suspected_counts[p.id] / total_voters) * 100, 1)
                if total_voters > 0
                else 0.0,
            }
            for p in self.ordered_players
        ]
        return {
            "total_voters": total_voters,
            "ai_count": ai_count,
            "perfect_match_count": perfect_match_count,
            "perfect_match_rate": round((perfect_match_count / total_voters) * 100, 1)
            if total_voters > 0
            else 0.0,
            "player_suspicion_rates": player_suspicion_rates,
        }

    # 猜 AI 排行榜的計分：最終投票每猜中一位 AI 得 10 分、全部猜中再加 10 分；
    # 觀眾在對局中每一輪的直覺標記，每標中一位 AI 得 2 分（越早開始標中累積越多）。
    GUESS_FINAL_POINTS = 10
    GUESS_PERFECT_BONUS = 10
    GUESS_ROUND_POINTS = 2

    def compute_guess_leaderboard(self) -> list[dict[str, Any]]:
        """把最終投票與觀眾每輪直覺標記合成一張猜 AI 排行榜（場上真人與觀眾一起排）。"""
        true_ai_ids = {p.id for p in self.ai_players}
        ai_count = len(true_ai_ids)
        rows: dict[str, dict[str, Any]] = {}

        def row_for(g: AIGuessRecord) -> dict[str, Any]:
            return rows.setdefault(
                g.guesser_id,
                {
                    "guesser_id": g.guesser_id,
                    "guesser_nickname": g.guesser_nickname,
                    "guesser_type": g.guesser_type,
                    "final_correct": 0,
                    "final_voted": False,
                    "perfect": False,
                    "final_points": 0,
                    "round_points": 0,
                    "rounds_marked": 0,
                    "first_hit_round": None,
                },
            )

        for g in self.ai_guesses:
            row = row_for(g)
            hits = sum(1 for pid in g.guessed_ids if pid in true_ai_ids)
            if g.is_final:
                row["final_voted"] = True
                row["final_correct"] = hits
                row["perfect"] = ai_count > 0 and hits == ai_count
                row["final_points"] = hits * self.GUESS_FINAL_POINTS + (
                    self.GUESS_PERFECT_BONUS if row["perfect"] else 0
                )
            else:
                row["rounds_marked"] += 1
                row["round_points"] += hits * self.GUESS_ROUND_POINTS
                if hits and (row["first_hit_round"] is None or g.round_num < row["first_hit_round"]):
                    row["first_hit_round"] = g.round_num

        board = list(rows.values())
        for row in board:
            row["score"] = row["final_points"] + row["round_points"]
        # 同分時，比較早在對局中標中 AI 的人排前面
        board.sort(
            key=lambda r: (
                -r["score"],
                r["first_hit_round"] if r["first_hit_round"] is not None else 10**6,
                r["guesser_nickname"],
            )
        )
        prev_key: tuple[int, int | None] | None = None
        rank = 0
        for i, row in enumerate(board, start=1):
            key = (row["score"], row["first_hit_round"])
            if key != prev_key:
                rank = i
                prev_key = key
            row["rank"] = rank
        return board

    def compute_turing_stats(self) -> dict[str, Any]:
        """計算全班猜誰是 AI 的最終統計（同步拆分場上真人玩家 vs 場外觀眾）。"""
        final_guesses = [g for g in self.ai_guesses if g.is_final]
        player_guesses = [g for g in final_guesses if g.guesser_type == "player"]
        spectator_guesses = [g for g in final_guesses if g.guesser_type == "spectator"]

        combined = self._compute_turing_group(final_guesses)
        players_only = self._compute_turing_group(player_guesses)
        players_only["eligible_voters"] = len(self.human_players)
        spectators_only = self._compute_turing_group(spectator_guesses)
        spectators_only["eligible_voters"] = len(self.spectators)

        return {
            **combined,
            "players_only": players_only,
            "spectators_only": spectators_only,
            "voter_results": [
                {
                    "guesser_id": g.guesser_id,
                    "guesser_nickname": g.guesser_nickname,
                    "guesser_type": g.guesser_type,
                    "guessed_ids": g.guessed_ids,
                    "correct_count": g.correct_count,
                }
                for g in final_guesses
            ],
            "leaderboard": self.compute_guess_leaderboard(),
        }

    def _resolve_effective_models(self) -> dict[str, Any]:
        """解析本局實際執行的 LLM 後端與模型名稱（補齊 config 中為 null 的預設值）。"""
        settings = self.settings or get_settings()
        player_provider = (
            "ollama"
            if settings.offline_mode
            else (self.config.llm_provider or settings.effective_llm_provider)
        )
        player_model = self.config.llm_model or (
            settings.gemini_model if player_provider == "gemini" else settings.ollama_model
        )
        analyzer_provider = (
            "ollama"
            if settings.offline_mode
            else (self.config.analyzer_provider or settings.effective_analyzer_provider)
        )
        analyzer_model = self.config.analyzer_model or (
            settings.gemini_analyzer_model
            if analyzer_provider == "gemini"
            else settings.ollama_analyzer_model
        )
        return {
            "offline_mode": settings.offline_mode,
            "player_provider": player_provider,
            "player_model": player_model,
            "analyzer_provider": analyzer_provider,
            "analyzer_model": analyzer_model,
        }

    def build_reveal_payload(self) -> dict[str, Any]:
        """組裝賽後完整揭曉與復盤資料（含所有對局原始資料，可供匯出分析）。"""
        id_to_name = {p.id: p.nickname for p in self.players.values()}
        enriched_traces = [
            {
                **t.model_dump(mode="json"),
                "nickname": id_to_name.get(t.player_id, t.player_id),
            }
            for t in self.ai_traces
        ]
        enriched_lie_scores = [
            {
                **s,
                "nickname": s.get("nickname") or id_to_name.get(str(s.get("player_id", "")), ""),
            }
            for s in self.lie_scores
        ]
        return {
            "archive_id": self.last_archive_id,
            "room_code": self.room_code,
            "game_number": self.game_number,
            "actual_player_count": len(self.ordered_players),
            "effective_models": self._resolve_effective_models(),
            "config": self.config.model_dump(mode="json"),
            "winner": self.winner.value if self.winner else None,
            "win_reason_code": self.win_reason_code,
            "win_reason": self.win_reason,
            "rounds_played": self.round_num,
            "word_pair": self.word_pair.model_dump(mode="json") if self.word_pair else None,
            "players": [
                p.to_reveal(has_voted=(p.id in self.current_votes)).model_dump(mode="json")
                for p in self.ordered_players
            ],
            "speeches": [s.model_dump(mode="json") for s in self.speeches],
            "votes": [v.model_dump(mode="json") for v in self.votes],
            "round_results": [r.model_dump(mode="json") for r in self.round_results],
            "guess_word_result": (
                self.guess_word_result.model_dump(mode="json")
                if self.guess_word_result
                else None
            ),
            "ai_traces": enriched_traces,
            "lie_scores": enriched_lie_scores,
            "ai_guesses": [g.model_dump(mode="json") for g in self.ai_guesses],
            "turing_stats": self.compute_turing_stats(),
            "post_game_summary": self.post_game_summary,
        }

    async def _archive_game(self, reveal: dict[str, Any]) -> None:
        """將完整對局資料永久保存至 SQLite game_archives 與 data/exports/*.json。"""
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        archive_id = f"{self.room_code}_g{self.game_number}_{ts}"
        self.last_archive_id = archive_id
        reveal["archive_id"] = archive_id
        reveal["archived_at"] = datetime.now(UTC).isoformat()

        if self.db:
            await self.db.save_game_archive(
                archive_id=archive_id,
                room_code=self.room_code,
                game_number=self.game_number,
                winner=self.winner.value if self.winner else None,
                civilian_word=self.word_pair.civilian if self.word_pair else None,
                undercover_word=self.word_pair.undercover if self.word_pair else None,
                payload=reveal,
            )

        if self.exports_dir is not None:
            try:
                self.exports_dir.mkdir(parents=True, exist_ok=True)
                out_file = self.exports_dir / f"{archive_id}.json"
                out_file.write_text(
                    json.dumps(reveal, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                self.last_export_path = str(out_file)
            except OSError as exc:
                logger.warning("寫入對局匯出檔失敗：%s", exc)

    async def reveal_analysis(self) -> dict[str, Any]:
        async with self._state_lock:
            if self.phase == GamePhase.LOBBY:
                raise GameEngineError("尚未開局，無法揭曉賽局")
            if self.phase == GamePhase.ANALYSIS_REVEAL or self._revealing:
                return self.build_reveal_payload()
            self._revealing = True
            self._cancel_timer()
            self._cancel_active_ai_speech_task()
            self.ai_busy_info = None

        try:
            pending = [t for t in list(self._scoring_tasks) if not t.done()]
            if pending:
                _, still_pending = await asyncio.wait(pending, timeout=18.0)
                if still_pending:
                    logger.warning("揭曉時仍有 %d 筆背景測謊尚未完成", len(still_pending))

            if self.post_game_analyzer_hook is not None and self.post_game_summary is None:
                try:
                    self.post_game_summary = await self.post_game_analyzer_hook(self)
                except Exception:
                    logger.exception("賽後分析模組執行失敗")
                    self.post_game_summary = None

            async with self._state_lock:
                reveal = self.build_reveal_payload()
                await self._archive_game(reveal)
                await self._enter_phase(GamePhase.ANALYSIS_REVEAL)
                if self.ws_manager:
                    await self.ws_manager.broadcast(
                        self.room_code,
                        WSEvent(type="REVEAL_DATA", payload=reveal),
                    )
                return reveal
        finally:
            self._revealing = False

    async def restart_to_lobby(self) -> None:
        """保留已加入的真人玩家與觀眾，重置對局回到 LOBBY 並遞增局號。"""
        async with self._state_lock:
            self._cancel_timer()
            self._cancel_active_ai_speech_task()
            for task in list(self._scoring_tasks):
                if not task.done():
                    task.cancel()
            self._scoring_tasks.clear()
            self._revealing = False
            self.ai_busy_info = None
            self.game_number += 1
            self.phase = GamePhase.LOBBY
            self.round_num = 0
            self.word_pair = None
            self.winner = None
            self.win_reason_code = None
            self.win_reason = None
            self.deadline_ts = None
            self.turn_order.clear()
            self.speaking_queue.clear()
            self.current_speaker_id = None
            self.is_tie_break_vote = False
            self.tie_candidates.clear()
            self.current_votes.clear()
            self.last_round_result = None
            self.guessing_player_id = None
            self.guess_word_result = None
            self.speeches.clear()
            self.votes.clear()
            self.round_results.clear()
            self.ai_traces.clear()
            self.lie_scores.clear()
            self.ai_guesses.clear()
            self.post_game_summary = None

            for p in self.players.values():
                p.role = None
                p.word = None
                p.is_alive = True
                p.avatar = None

            self._sync_ai_players()
            await self._persist_room()
            await self._broadcast_snapshots()

    # =========================================================================
    # 角色隔離狀態快照 (FULL_STATE_SYNC)
    # =========================================================================

    def build_state_snapshot(self, client_type: ClientType, client_id: str) -> dict[str, Any]:
        """依據客戶端角色嚴格過濾敏感欄位，防止 F12 偷看或投影幕提前劇透。"""
        is_host = client_type == ClientType.HOST
        is_revealed = self.phase == GamePhase.ANALYSIS_REVEAL
        show_secrets = is_host or is_revealed
        lobby_anonymized = self.phase == GamePhase.LOBBY and not is_host

        if lobby_anonymized:
            ordered_humans = sorted(self.human_players, key=lambda p: p.seat_index)
            players_data = []
            for idx, p in enumerate(ordered_humans, start=1):
                is_self = client_type == ClientType.PLAYER and p.id == client_id
                pub = p.to_public(has_voted=(p.id in self.current_votes)).model_dump(mode="json")
                pub["seat_index"] = idx
                # 大廳只讓本人看到自己選的角色；別人選了什麼不公開
                pub["avatar"] = p.avatar_pref if is_self else None
                if not is_self:
                    pub["id"] = f"anon_{idx}"
                    pub["nickname"] = f"神秘玩家 #{idx}"
                players_data.append(pub)
        else:
            players_data = [
                (
                    p.to_reveal(has_voted=(p.id in self.current_votes)).model_dump(mode="json")
                    if show_secrets
                    else p.to_public(has_voted=(p.id in self.current_votes)).model_dump(
                        mode="json"
                    )
                )
                for p in self.ordered_players
            ]

        final_voters_count = sum(1 for g in self.ai_guesses if g.is_final)
        final_player_voters = sum(
            1 for g in self.ai_guesses if g.is_final and g.guesser_type == "player"
        )
        final_spectator_voters = sum(
            1 for g in self.ai_guesses if g.is_final and g.guesser_type == "spectator"
        )

        snapshot: dict[str, Any] = {
            "room_code": self.room_code,
            "game_number": self.game_number,
            "phase": self.phase.value,
            "lobby_anonymized": lobby_anonymized,
            "round_num": self.round_num,
            "deadline_ts": self.deadline_ts,
            "current_speaker_id": self.current_speaker_id,
            "is_tie_break_vote": self.is_tie_break_vote,
            "tie_candidates": list(self.tie_candidates),
            "guessing_player_id": self.guessing_player_id,
            "winner": self.winner.value if self.winner else None,
            "win_reason_code": self.win_reason_code,
            "win_reason": self.win_reason,
            "players": players_data,
            "human_player_count": len(self.human_players),
            "spectator_count": len(self.spectators),
            "speeches": [s.model_dump(mode="json") for s in self.speeches],
            "last_round_result": (
                self.last_round_result.model_dump(mode="json")
                if self.last_round_result
                else None
            ),
            "guess_word_result": (
                self.guess_word_result.model_dump(mode="json")
                if self.guess_word_result
                else None
            ),
            "ai_count": len(self.ai_players),
            "final_ai_guess_count": final_voters_count,
            "final_player_ai_guess_count": final_player_voters,
            "final_spectator_ai_guess_count": final_spectator_voters,
            "config_public": {
                "total_players": self.config.total_players,
                "max_human_slots": self.max_human_slots,
                "undercover_count": self.config.undercover_count,
                "enable_guess_word": self.config.enable_guess_word,
                "max_rounds": self.config.max_rounds,
            },
        }

        if client_type == ClientType.PLAYER:
            me = self.players.get(client_id)
            snapshot["me"] = {
                "player_id": client_id,
                "nickname": me.nickname if me else "",
                "is_alive": me.is_alive if me else False,
                "my_word": me.word if me else None,
                "avatar_pref": me.avatar_pref if me else None,
                "has_voted": client_id in self.current_votes,
                "valid_vote_targets": (
                    self.get_valid_vote_targets(client_id)
                    if self.phase == GamePhase.VOTING and me and me.is_alive
                    else []
                ),
                "has_submitted_ai_guess": any(
                    g.guesser_id == client_id and g.is_final for g in self.ai_guesses
                ),
            }
        elif client_type == ClientType.SPECTATOR:
            spec = self.spectators.get(client_id)
            snapshot["me"] = {
                "spectator_id": client_id,
                "nickname": spec.nickname if spec else "",
                "has_submitted_ai_guess": any(
                    g.guesser_id == client_id and g.is_final for g in self.ai_guesses
                ),
            }

        if is_host:
            snapshot["config"] = self.config.model_dump(mode="json")
            snapshot["word_pair"] = (
                self.word_pair.model_dump(mode="json") if self.word_pair else None
            )
            snapshot["ai_traces"] = [t.model_dump(mode="json") for t in self.ai_traces]
            snapshot["lie_scores"] = list(self.lie_scores)
            snapshot["ai_busy_info"] = self.ai_busy_info
            snapshot["last_archive_id"] = self.last_archive_id
            snapshot["spectators"] = [
                {"id": s.id, "nickname": s.nickname, "connected": s.connected}
                for s in self.spectators.values()
            ]

        if is_revealed:
            snapshot["reveal"] = self.build_reveal_payload()

        return snapshot

    # =========================================================================
    # 內部輔助方法（狀態切換、計時器、持久化）
    # =========================================================================

    async def _enter_phase(self, phase: GamePhase, timeout_sec: int = 0) -> None:
        self._cancel_timer()
        self.phase = phase
        self.deadline_ts = (time.time() + timeout_sec) if timeout_sec > 0 else None

        if self.ws_manager:
            await self.ws_manager.broadcast(
                self.room_code,
                WSEvent(
                    type="PHASE_CHANGED",
                    payload={
                        "phase": self.phase.value,
                        "round_num": self.round_num,
                        "deadline_ts": self.deadline_ts,
                        "current_speaker_id": self.current_speaker_id,
                        "tie_candidates": list(self.tie_candidates),
                        "guessing_player_id": self.guessing_player_id,
                    },
                ),
            )
        await self._broadcast_snapshots()

    async def _broadcast_snapshots(self) -> None:
        if self.ws_manager:
            await self.ws_manager.broadcast_state_snapshots(
                self.room_code, self.build_state_snapshot
            )

    async def _persist_room(self) -> None:
        if self.db:
            await self.db.save_room(
                room_code=self.room_code,
                host_token=self.host_token,
                projector_token=self.projector_token,
                config=self.config,
                civilian_word=self.word_pair.civilian if self.word_pair else None,
                undercover_word=self.word_pair.undercover if self.word_pair else None,
                winner=self.winner,
            )

    def _schedule_timer(
        self,
        delay_sec: float,
        callback: Callable[..., Awaitable[Any]],
        **kwargs: Any,
    ) -> None:
        self._cancel_timer()

        async def _runner() -> None:
            current = asyncio.current_task()
            try:
                await asyncio.sleep(delay_sec)
                if self._phase_timer is current:
                    self._phase_timer = None
                await callback(**kwargs)
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("計時器回呼 %s 執行失敗", callback.__name__)

        self._phase_timer = asyncio.create_task(_runner())

    def _cancel_timer(self) -> None:
        current = asyncio.current_task()
        if (
            self._phase_timer is not None
            and not self._phase_timer.done()
            and self._phase_timer is not current
        ):
            self._phase_timer.cancel()
        if self._phase_timer is not current:
            self._phase_timer = None

    def _cancel_active_ai_speech_task(self) -> None:
        current = asyncio.current_task()
        if (
            self._active_ai_speech_task is not None
            and not self._active_ai_speech_task.done()
            and self._active_ai_speech_task is not current
        ):
            self._active_ai_speech_task.cancel()
        if self._active_ai_speech_task is not current:
            self._active_ai_speech_task = None

    async def set_ai_busy(self, info: dict[str, Any] | None) -> None:
        """更新 AI 推論緩衝狀態並通知主控台（絕不向玩家或投影幕洩漏 AI 身分）。"""
        self.ai_busy_info = info
        if self.ws_manager:
            await self.ws_manager.broadcast(
                self.room_code,
                WSEvent(type="AI_STATUS", payload=info or {"status": "idle"}),
                only_client_types={ClientType.HOST},
            )

    def _spawn_background(self, coro: Awaitable[Any]) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def cleanup(self) -> None:
        self._cancel_timer()
        self._cancel_active_ai_speech_task()
        for task in list(self._scoring_tasks):
            if not task.done():
                task.cancel()
        self._scoring_tasks.clear()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        self._background_tasks.clear()
