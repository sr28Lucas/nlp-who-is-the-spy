"""賽後全場復盤與亮點分析引擎（Post-Game Analyzer）。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from app.ai.llm_provider import BaseLLMProvider
from app.ai.prompts import build_post_game_analysis_prompts
from app.core.validator import replace_player_ids_with_nicknames

if TYPE_CHECKING:
    from app.core.game_engine import GameEngine


class AIHighlight(BaseModel):
    player_id: str
    nickname: str
    summary: str


class PostGameReport(BaseModel):
    overview: str
    mvp_nickname: str
    mvp_reason: str
    ai_highlights: list[AIHighlight] = Field(default_factory=list)


class PostGameAnalyzer:
    """彙整整局發言、AI 思考鏈、探測器分數與圖靈測試統計，生成投影幕賽評。"""

    def __init__(
        self,
        provider: BaseLLMProvider,
        model_override: str | None = None,
    ) -> None:
        self.provider = provider
        self.model_override = model_override

    def _build_compact_transcript(self, engine: GameEngine) -> dict[str, Any]:
        id_to_name = {p.id: p.nickname for p in engine.players.values()}
        turing = engine.compute_turing_stats()
        turing_readable = {
            "overall_perfect_match_rate": turing["perfect_match_rate"],
            "players_perfect_match_rate": turing["players_only"]["perfect_match_rate"],
            "spectators_perfect_match_rate": turing["spectators_only"]["perfect_match_rate"],
            "voter_results": [
                {
                    "guesser_nickname": v["guesser_nickname"],
                    "guesser_type": v["guesser_type"],
                    "guessed_nicknames": [id_to_name.get(gid, gid) for gid in v["guessed_ids"]],
                    "correct_count": v["correct_count"],
                    "total_ai_count": turing["ai_count"],
                }
                for v in turing.get("voter_results", [])
            ],
        }
        return {
            "winner": engine.winner.value if engine.winner else None,
            "word_pair": (
                {
                    "civilian": engine.word_pair.civilian,
                    "undercover": engine.word_pair.undercover,
                }
                if engine.word_pair
                else None
            ),
            "players": [
                {
                    "id": p.id,
                    "nickname": p.nickname,
                    "is_ai": p.is_ai,
                    "role": p.role.value if p.role else None,
                    "is_alive": p.is_alive,
                }
                for p in engine.ordered_players
            ],
            "speeches": [
                {
                    "round": s.round_num,
                    "nickname": s.nickname,
                    "content": s.content,
                    "pk": s.is_tie_break,
                }
                for s in engine.speeches
            ],
            "round_results": [
                {
                    "round": r.round_num,
                    "eliminated_nickname": r.eliminated_nickname,
                    "eliminated_is_undercover": r.eliminated_is_undercover,
                    "is_tie": r.is_tie,
                    "votes_by_target": {
                        id_to_name.get(tid, tid): [id_to_name.get(vid, vid) for vid in vids]
                        for tid, vids in r.voters_by_target.items()
                    },
                }
                for r in engine.round_results
            ],
            "ai_traces": [
                {
                    "round": t.round_num,
                    "player_id": t.player_id,
                    "nickname": id_to_name.get(t.player_id, t.player_id),
                    "strategy": t.decision.strategy,
                    "thinking": t.decision.thinking_summary,
                    "speech": t.final_speech,
                }
                for t in engine.ai_traces
            ],
            "lie_scores": [
                {
                    "round": s["round_num"],
                    "player_id": s["player_id"],
                    "nickname": id_to_name.get(s["player_id"], s["player_id"]),
                    "mode": s["mode"],
                    "score": s["score"],
                    "level": s["level"],
                }
                for s in engine.lie_scores
            ],
            "turing_stats": turing_readable,
        }

    def _fallback_report(self, engine: GameEngine) -> dict[str, Any]:
        winner_text = "平民陣營獲勝" if engine.winner and engine.winner.value == "CIVILIAN_WIN" else "臥底陣營獲勝"
        turing = engine.compute_turing_stats()
        words = (
            f"平民詞「{engine.word_pair.civilian}」對決臥底詞「{engine.word_pair.undercover}」"
            if engine.word_pair
            else ""
        )
        mvp = engine.ordered_players[0].nickname if engine.ordered_players else "全體玩家"
        highlights = [
            {
                "player_id": p.id,
                "nickname": p.nickname,
                "summary": f"本局擔任{'臥底' if p.role and p.role.value == 'undercover' else '平民'}，共完成 {sum(1 for s in engine.speeches if s.player_id == p.id)} 次發言。",
            }
            for p in engine.ai_players
        ]
        return {
            "overview": f"本局 {words}，最終由{winner_text}！賽後全班猜 AI 共有 {turing['total_voters']} 人參與，完全命中率為 {turing['perfect_match_rate']}%。",
            "mvp_nickname": mvp,
            "mvp_reason": "關鍵輪次表現穩定，帶動全場推理節奏。",
            "ai_highlights": highlights,
        }

    async def analyze(self, engine: GameEngine) -> dict[str, Any]:
        transcript = self._build_compact_transcript(engine)
        transcript_json = json.dumps(transcript, ensure_ascii=False)
        system_prompt, user_prompt = build_post_game_analysis_prompts(transcript_json)
        try:
            report = await self.provider.generate_structured(
                system_prompt,
                user_prompt,
                PostGameReport,
                temperature=0.5,
                model_override=self.model_override,
            )
            id_to_name = {p.id: p.nickname for p in engine.players.values()}
            data = report.model_dump(mode="json")
            data["overview"] = replace_player_ids_with_nicknames(data["overview"], id_to_name)
            data["mvp_nickname"] = replace_player_ids_with_nicknames(
                data["mvp_nickname"], id_to_name
            )
            data["mvp_reason"] = replace_player_ids_with_nicknames(data["mvp_reason"], id_to_name)
            for h in data.get("ai_highlights", []):
                h["nickname"] = replace_player_ids_with_nicknames(h["nickname"], id_to_name)
                h["summary"] = replace_player_ids_with_nicknames(h["summary"], id_to_name)
            return data
        except Exception:  # noqa: BLE001
            return self._fallback_report(engine)
