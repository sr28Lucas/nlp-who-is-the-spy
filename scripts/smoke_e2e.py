"""獨立端到端自動測試腳本（供 Antigravity 或開發者一鍵驗證全流程無卡死）。

用法：
    # 1. 內建快速離線冒煙測試（免啟動伺服器、免呼叫真實模型，<2 秒驗完所有 API + WS + 狀態機）
    uv run python scripts/smoke_e2e.py --mock

    # 2. 針對本機真實 Ollama (qwen3.5:9b) 進行暖機 + 真實推論延遲與一局完整對戰測試
    uv run python scripts/smoke_e2e.py --live-ollama
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ai.agent import AIPlayerAgent
from app.ai.llm_provider import LLMRouter
from app.config import get_settings
from app.core.game_engine import GameEngine
from app.core.room_manager import load_word_bank
from app.models.schemas import CampMode, GamePhase, RoomConfig, WordPair
from scripts.batch_sim import DryRunMockProvider


async def run_smoke(*, live_ollama: bool, players: int, max_rounds: int) -> int:
    settings = get_settings()
    router = LLMRouter(settings)
    word_bank = load_word_bank(settings.resolved_words_path)
    pair = word_bank[0] if word_bank else WordPair(id="w01", civilian="牛奶", undercover="豆漿")

    if live_ollama:
        print(f"[1/3] 預熱 Ollama 模型：{settings.ollama_model} (num_ctx={settings.ollama_num_ctx}) ...")
        warm = await router.warmup_ollama(settings.ollama_model)
        if warm["status"] != "ready":
            print(f"[FAIL] Ollama 暖機失敗：{warm}")
            return 1
        print(f"[OK] 暖機完成，耗時 {warm['elapsed_sec']}s")
        mock_provider = None
    else:
        print("[1/3] 使用 Mock 後端執行快速全流程冒煙驗證...")
        mock_provider = DryRunMockProvider(seed=101)

    print(f"[2/3] 啟動 {players} 人局（詞組：{pair.civilian} vs {pair.undercover}，最多 {max_rounds} 輪）...")
    t0 = time.monotonic()
    engine = GameEngine(
        room_code="SMOK",
        host_token="smoke_host",
        projector_token="smoke_proj",
        config=RoomConfig(
            total_players=players,
            ai_count=players,
            undercover_count=1,
            camp_mode=CampMode.ALL_AI,
            deception_level=0.75,
            enable_guess_word=True,
            max_rounds=max_rounds,
            llm_provider="ollama",
            llm_model=settings.ollama_model,
            analyzer_provider="ollama",
            analyzer_model=settings.ollama_analyzer_model,
        ),
        word_bank=[pair],
        headless=True,
    )
    agent = AIPlayerAgent(
        llm_router=router,
        settings=settings,
        player_provider_override=mock_provider,
        analyzer_provider_override=mock_provider,
    )
    agent.attach_to_engine(engine, enable_lie_detector=True, enable_post_game_analyzer=True)

    await engine.start_game(pair)
    elapsed = round(time.monotonic() - t0, 2)

    print(f"[3/3] 對局結束！總耗時：{elapsed}s")
    print(f"  最終階段：{engine.phase.value}｜勝方：{engine.winner}")
    print(f"  總發言數：{len(engine.speeches)}｜AI 思考鏈：{len(engine.ai_traces)}｜探測分數：{len(engine.lie_scores)}")
    for sp in engine.speeches:
        p = engine.players[sp.player_id]
        role_tag = "臥底" if p.role and p.role.value == "undercover" else "平民"
        print(f"    [第{sp.round_num}輪][{role_tag}] {sp.nickname}: {sp.content}")

    if engine.phase != GamePhase.ANALYSIS_REVEAL:
        print(f"[FAIL] 預期最終階段為 ANALYSIS_REVEAL，實際為 {engine.phase}")
        return 1
    print("[PASS] 端到端冒煙驗證通過！")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="誰是臥底 × AI 獨立端到端冒煙測試工具")
    parser.add_argument("--live-ollama", action="store_true", help="使用本機真實 Ollama 模型實測")
    parser.add_argument("--mock", action="store_true", help="使用 Mock 模型快速驗證（預設）")
    parser.add_argument("--players", type=int, default=4, help="測試玩家人數（預設 4）")
    parser.add_argument("--max-rounds", type=int, default=2, help="最大回合數（預設 2）")
    args = parser.parse_args()

    code = asyncio.run(
        run_smoke(
            live_ollama=args.live_ollama,
            players=args.players,
            max_rounds=args.max_rounds,
        )
    )
    sys.exit(code)


if __name__ == "__main__":
    main()
