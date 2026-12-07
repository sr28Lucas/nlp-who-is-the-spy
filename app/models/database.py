"""SQLite 非同步持久化層（aiosqlite）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiosqlite

from app.models.schemas import (
    AIGuessRecord,
    AITraceRecord,
    LieScoreResult,
    PlayerInternal,
    RoomConfig,
    SpeechRecord,
    VoteRecord,
    WinnerSide,
    utc_now_iso,
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS rooms (
    room_code TEXT PRIMARY KEY,
    host_token TEXT NOT NULL,
    projector_token TEXT NOT NULL,
    config_json TEXT NOT NULL,
    civilian_word TEXT,
    undercover_word TEXT,
    winner TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS players (
    id TEXT NOT NULL,
    room_code TEXT NOT NULL,
    nickname TEXT NOT NULL,
    seat_index INTEGER NOT NULL,
    is_ai INTEGER NOT NULL,
    role TEXT,
    word TEXT,
    is_alive INTEGER NOT NULL,
    session_token TEXT NOT NULL,
    style_tag TEXT,
    PRIMARY KEY (room_code, id),
    FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS speeches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_code TEXT NOT NULL,
    game_number INTEGER NOT NULL DEFAULT 1,
    round_num INTEGER NOT NULL,
    player_id TEXT NOT NULL,
    nickname TEXT NOT NULL,
    content TEXT NOT NULL,
    is_tie_break INTEGER NOT NULL DEFAULT 0,
    is_timeout INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_code TEXT NOT NULL,
    game_number INTEGER NOT NULL DEFAULT 1,
    round_num INTEGER NOT NULL,
    voter_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    is_tie_break INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_code TEXT NOT NULL,
    game_number INTEGER NOT NULL DEFAULT 1,
    round_num INTEGER NOT NULL,
    player_id TEXT NOT NULL,
    speech_id INTEGER,
    thinking_json TEXT NOT NULL,
    strategy TEXT NOT NULL,
    deception_intent REAL NOT NULL,
    final_speech TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS lie_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_code TEXT NOT NULL,
    game_number INTEGER NOT NULL DEFAULT 1,
    round_num INTEGER NOT NULL,
    player_id TEXT NOT NULL,
    speech_id INTEGER,
    mode TEXT NOT NULL,
    score REAL NOT NULL,
    level TEXT NOT NULL,
    contradiction_score REAL NOT NULL,
    drift_score REAL NOT NULL,
    cot_gap_score REAL,
    explanation TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_guesses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_code TEXT NOT NULL,
    game_number INTEGER NOT NULL DEFAULT 1,
    round_num INTEGER NOT NULL,
    is_final INTEGER NOT NULL DEFAULT 0,
    guesser_id TEXT NOT NULL,
    guesser_nickname TEXT NOT NULL,
    guesser_type TEXT NOT NULL,
    guessed_ids_json TEXT NOT NULL,
    correct_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS game_archives (
    archive_id TEXT PRIMARY KEY,
    room_code TEXT NOT NULL,
    game_number INTEGER NOT NULL,
    winner TEXT,
    civilian_word TEXT,
    undercover_word TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    """封裝 SQLite 連線、建表與遊戲事件存取。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        if self.db_path != Path(":memory:"):
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._migrate_schema()
        await self._conn.commit()

    async def _migrate_schema(self) -> None:
        """對既有的 data/game.db 執行安全、冪等的原地升級，保留所有 rooms 與 game_archives。"""
        async with self.conn.execute("PRAGMA table_info(players)") as cur:
            player_cols = {row["name"]: dict(row) for row in await cur.fetchall()}

        if "room_code" in player_cols and int(player_cols["room_code"]["pk"]) == 0:
            await self.conn.commit()
            await self.conn.execute("PRAGMA foreign_keys = OFF")
            try:
                await self.conn.execute("DROP TABLE IF EXISTS players_new")
                await self.conn.execute(
                    """
                    CREATE TABLE players_new (
                        id TEXT NOT NULL,
                        room_code TEXT NOT NULL,
                        nickname TEXT NOT NULL,
                        seat_index INTEGER NOT NULL,
                        is_ai INTEGER NOT NULL,
                        role TEXT,
                        word TEXT,
                        is_alive INTEGER NOT NULL,
                        session_token TEXT NOT NULL,
                        style_tag TEXT,
                        PRIMARY KEY (room_code, id),
                        FOREIGN KEY (room_code) REFERENCES rooms(room_code) ON DELETE CASCADE
                    )
                    """
                )
                await self.conn.execute(
                    """
                    INSERT OR IGNORE INTO players_new (
                        id, room_code, nickname, seat_index, is_ai,
                        role, word, is_alive, session_token, style_tag
                    )
                    SELECT
                        id, room_code, nickname, seat_index, is_ai,
                        role, word, is_alive, session_token, style_tag
                    FROM players
                    """
                )
                await self.conn.execute("DROP TABLE players")
                await self.conn.execute("ALTER TABLE players_new RENAME TO players")
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise
            finally:
                await self.conn.execute("PRAGMA foreign_keys = ON")

        for table in ("speeches", "votes", "ai_traces", "lie_scores", "ai_guesses"):
            async with self.conn.execute(f"PRAGMA table_info({table})") as cur:
                col_names = {row["name"] for row in await cur.fetchall()}
            if "game_number" not in col_names:
                await self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN game_number INTEGER NOT NULL DEFAULT 1"
                )
        await self.conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database 尚未連線，請先呼叫 connect()")
        return self._conn

    async def save_room(
        self,
        room_code: str,
        host_token: str,
        projector_token: str,
        config: RoomConfig,
        civilian_word: str | None = None,
        undercover_word: str | None = None,
        winner: WinnerSide | None = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO rooms (
                room_code, host_token, projector_token, config_json,
                civilian_word, undercover_word, winner, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(room_code) DO UPDATE SET
                config_json = excluded.config_json,
                civilian_word = excluded.civilian_word,
                undercover_word = excluded.undercover_word,
                winner = excluded.winner
            """,
            (
                room_code,
                host_token,
                projector_token,
                config.model_dump_json(),
                civilian_word,
                undercover_word,
                winner.value if winner else None,
                utc_now_iso(),
            ),
        )
        await self.conn.commit()

    async def upsert_player(self, room_code: str, player: PlayerInternal) -> None:
        await self.conn.execute(
            """
            INSERT INTO players (
                id, room_code, nickname, seat_index, is_ai,
                role, word, is_alive, session_token, style_tag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(room_code, id) DO UPDATE SET
                nickname = excluded.nickname,
                seat_index = excluded.seat_index,
                is_ai = excluded.is_ai,
                role = excluded.role,
                word = excluded.word,
                is_alive = excluded.is_alive,
                session_token = excluded.session_token,
                style_tag = excluded.style_tag
            """,
            (
                player.id,
                room_code,
                player.nickname,
                player.seat_index,
                int(player.is_ai),
                player.role.value if player.role else None,
                player.word,
                int(player.is_alive),
                player.session_token,
                player.style_tag,
            ),
        )
        await self.conn.commit()

    async def delete_player(self, room_code: str, player_id: str) -> None:
        await self.conn.execute(
            "DELETE FROM players WHERE room_code = ? AND id = ?",
            (room_code, player_id),
        )
        await self.conn.commit()

    async def save_speech(
        self, room_code: str, speech: SpeechRecord, game_number: int = 1
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO speeches (
                room_code, game_number, round_num, player_id, nickname, content,
                is_tie_break, is_timeout, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_code,
                game_number,
                speech.round_num,
                speech.player_id,
                speech.nickname,
                speech.content,
                int(speech.is_tie_break),
                int(speech.is_timeout),
                speech.created_at,
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def save_vote(
        self, room_code: str, vote: VoteRecord, game_number: int = 1
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO votes (
                room_code, game_number, round_num, voter_id, target_id, is_tie_break, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_code,
                game_number,
                vote.round_num,
                vote.voter_id,
                vote.target_id,
                int(vote.is_tie_break),
                utc_now_iso(),
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def save_ai_trace(
        self, room_code: str, trace: AITraceRecord, game_number: int = 1
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO ai_traces (
                room_code, game_number, round_num, player_id, speech_id, thinking_json,
                strategy, deception_intent, final_speech, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_code,
                game_number,
                trace.round_num,
                trace.player_id,
                trace.speech_id,
                trace.decision.model_dump_json(),
                trace.decision.strategy,
                trace.decision.deception_intent,
                trace.final_speech,
                trace.created_at,
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def save_lie_score(
        self,
        room_code: str,
        round_num: int,
        player_id: str,
        speech_id: int | None,
        result: LieScoreResult,
        game_number: int = 1,
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO lie_scores (
                room_code, game_number, round_num, player_id, speech_id, mode, score, level,
                contradiction_score, drift_score, cot_gap_score, explanation, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_code,
                game_number,
                round_num,
                player_id,
                speech_id,
                result.mode,
                result.score,
                result.level,
                result.contradiction_score,
                result.drift_score,
                result.cot_gap_score,
                result.explanation,
                utc_now_iso(),
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def save_ai_guess(
        self, room_code: str, guess: AIGuessRecord, game_number: int = 1
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO ai_guesses (
                room_code, game_number, round_num, is_final, guesser_id, guesser_nickname,
                guesser_type, guessed_ids_json, correct_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_code,
                game_number,
                guess.round_num,
                int(guess.is_final),
                guess.guesser_id,
                guess.guesser_nickname,
                guess.guesser_type,
                json.dumps(guess.guessed_ids, ensure_ascii=False),
                guess.correct_count,
                guess.created_at,
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def get_room_bundle(self, room_code: str) -> dict[str, Any] | None:
        """讀取單一房間的完整紀錄，供賽後復盤或資料匯出使用。"""
        async with self.conn.execute(
            "SELECT * FROM rooms WHERE room_code = ?", (room_code,)
        ) as cur:
            room_row = await cur.fetchone()
        if room_row is None:
            return None

        async def fetch_all(query: str) -> list[dict[str, Any]]:
            async with self.conn.execute(query, (room_code,)) as c:
                rows = await c.fetchall()
                return [dict(r) for r in rows]

        return {
            "room": dict(room_row),
            "players": await fetch_all(
                "SELECT * FROM players WHERE room_code = ? ORDER BY seat_index ASC"
            ),
            "speeches": await fetch_all(
                "SELECT * FROM speeches WHERE room_code = ? ORDER BY id ASC"
            ),
            "votes": await fetch_all(
                "SELECT * FROM votes WHERE room_code = ? ORDER BY id ASC"
            ),
            "ai_traces": await fetch_all(
                "SELECT * FROM ai_traces WHERE room_code = ? ORDER BY id ASC"
            ),
            "lie_scores": await fetch_all(
                "SELECT * FROM lie_scores WHERE room_code = ? ORDER BY id ASC"
            ),
            "ai_guesses": await fetch_all(
                "SELECT * FROM ai_guesses WHERE room_code = ? ORDER BY id ASC"
            ),
        }

    async def save_game_archive(
        self,
        archive_id: str,
        room_code: str,
        game_number: int,
        winner: str | None,
        civilian_word: str | None,
        undercover_word: str | None,
        payload: dict[str, Any],
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO game_archives (
                archive_id, room_code, game_number, winner,
                civilian_word, undercover_word, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(archive_id) DO UPDATE SET
                winner = excluded.winner,
                payload_json = excluded.payload_json
            """,
            (
                archive_id,
                room_code,
                game_number,
                winner,
                civilian_word,
                undercover_word,
                json.dumps(payload, ensure_ascii=False),
                utc_now_iso(),
            ),
        )
        await self.conn.commit()

    async def list_game_archives(self, limit: int = 50) -> list[dict[str, Any]]:
        async with self.conn.execute(
            """
            SELECT archive_id, room_code, game_number, winner,
                   civilian_word, undercover_word, created_at
            FROM game_archives
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_game_archive(self, archive_id: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT * FROM game_archives WHERE archive_id = ?", (archive_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json"))
        return data
