"""probe 實驗用的自我對戰腳本（scripts/probe_selfplay.py），用假模型測試，不需要 GPU。"""

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

from app.core.room_manager import load_word_bank

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("probe_selfplay", ROOT / "scripts" / "probe_selfplay.py")
probe = importlib.util.module_from_spec(_spec)
sys.modules["probe_selfplay"] = probe  # dataclass 需要模組已登記
_spec.loader.exec_module(probe)


@pytest.fixture()
def pair():
    return min(load_word_bank(ROOT / "data" / "words.json"), key=lambda p: p.id)


async def test_instructed_game_records_speeches_in_order(pair):
    log, summary = await probe.play_one(probe.FakeBackend(seed=3), "instructed", pair, "t_0001", 7, 6, 2)

    assert summary["winner"] in {"CIVILIAN_WIN", "UNDERCOVER_WIN"}
    assert len(log.rows) == summary["speeches"] > 0
    rounds = [r["round_num"] for r in log.rows]
    assert rounds == sorted(rounds)  # 依發言順序記錄
    for r in log.rows:
        # 只有臥底會被指定偽裝；平民一律照實說
        if r["role"] == "civilian":
            assert r["instruction"] == "honest"
        else:
            assert r["instruction"] in {"lie", "honest"}
        # 記錄的歷史是「這句之前」的發言，不含自己這句
        assert r["speech"] not in r["history"]
        assert r["hidden_index"] is not None
    assert len(log.hidden) == len(log.rows)
    assert log.hidden[0].shape == (3, 8)


async def test_free_game_asks_thinking_after_speech(pair):
    log, _ = await probe.play_one(probe.FakeBackend(seed=5), "free", pair, "t_0002", 9, 6, 1)

    assert {r["instruction"] for r in log.rows} == {"free"}
    assert {r["self_report"] for r in log.rows} <= {"honest_specific", "active_deception"}
    assert all(r["thinking"].startswith("判斷") for r in log.rows)


async def test_save_and_resume(tmp_path, pair):
    log, summary = await probe.play_one(probe.FakeBackend(seed=1), "instructed", pair, "t_0003", 1, 6, 2)
    probe.save_game(tmp_path, log, summary)

    assert probe.done_games(tmp_path) == {"t_0003"}
    X = np.load(tmp_path / "hidden" / "t_0003.npz")["X"]
    rows = [json.loads(x) for x in (tmp_path / "speeches.jsonl").read_text(encoding="utf-8").splitlines()]
    assert X.shape[0] == len(rows)
    assert max(r["hidden_index"] for r in rows) == X.shape[0] - 1


def test_word_pairs_split_without_overlap():
    pairs = load_word_bank(ROOT / "data" / "words.json")
    train = {p.id for p in probe.pick_pairs(pairs, "train")}
    test = {p.id for p in probe.pick_pairs(pairs, "test")}
    assert train and test and not (train & test)
    assert len(train) + len(test) == len(pairs)


def test_speech_problem_detects_leak(pair):
    from app.models.schemas import PlayerInternal, PlayerRole

    engine = probe.GameEngine(
        room_code="T1", host_token="h", projector_token="p",
        config=probe.RoomConfig(total_players=3, ai_count=3, camp_mode=probe.CampMode.ALL_AI),
        word_bank=[pair], headless=True,
    )
    engine.word_pair = pair
    player = PlayerInternal(id="p_1", nickname="甲", seat_index=0, is_ai=True, role=PlayerRole.CIVILIAN, word=pair.civilian)
    assert probe.speech_problem(f"我很愛{pair.civilian}", player, engine) == "leak"
    assert probe.speech_problem("早餐常常喝", player, engine) is None
