"""probe 實驗的標註、評審與訓練腳本，用假模型和假 API 測試。"""

import importlib.util
import json
import random
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


selfplay = _load("probe_selfplay")
label_judge = _load("probe_label_and_judge")
train = _load("probe_train")


class FakeGemini:
    """假的 GeminiProvider：標註一律回「符合詞 2、不符合詞 1」，評審回固定分數。"""

    async def _call_interactions(self, *, model, system_prompt, user_prompt, json_schema, temperature):
        if "詞 1" in user_prompt:
            return json.dumps({"fits_word_1": False, "fits_word_2": True, "reason": "測試"})
        if "suspicion_score" in json.dumps(json_schema):
            return json.dumps({"suspicion_score": 60, "explanation": "測試"})
        if "cot_gap" in json.dumps(json_schema):
            return json.dumps({"cot_gap_score": 80, "explanation": "測試"})
        return json.dumps({"contradiction_score": 30, "drift_score": 10, "explanation": "測試"})

    async def generate_structured(self, system_prompt, user_prompt, schema, *, temperature=0.7, model_override=None):
        raw = await self._call_interactions(
            model=model_override, system_prompt=system_prompt, user_prompt=user_prompt,
            json_schema=schema.model_json_schema(), temperature=temperature,
        )
        return schema.model_validate_json(raw)


async def _fake_raw_json_call(provider, model, system, user, schema):
    return await provider._call_interactions(
        model=model, system_prompt=system, user_prompt=user,
        json_schema=schema.model_json_schema(), temperature=0.0,
    )


label_judge.raw_json_call = _fake_raw_json_call  # 測試不連網：改用 FakeGemini


async def test_label_maps_shuffled_words_back():
    row = {"game_id": "g", "player_id": "p_1", "round_num": 1, "speech": "很香", "own_word": "豆漿",
           "civilian_word": "牛奶", "instruction": "lie"}
    out = await label_judge.label_one(FakeGemini(), "m", row, random.Random(0))
    # 假標註說「符合詞 2」；不論詞的順序怎麼洗，auto_lie 都要和 fits_* 一致
    assert out["auto_lie"] == int(out["fits_civilian"] and not out["fits_own"])
    assert out["fits_own"] != out["fits_civilian"]


async def test_judge_runs_b_only_with_thinking():
    base = {"game_id": "g", "player_id": "p_1", "round_num": 2, "speech": "很香", "own_word": "豆漿",
            "nickname": "甲", "history": "第1輪 乙：配麥片"}
    a_only = await label_judge.judge_one(FakeGemini(), "m", base | {"mode": "instructed", "thinking": ""}, [])
    both = await label_judge.judge_one(FakeGemini(), "m", base | {"mode": "free", "thinking": "判斷：偽裝"}, ["早餐喝"])
    assert a_only["b_score"] is None and a_only["a_failed"] is False
    assert a_only["a_blind_score"] == 60.0  # 不看詞的 A 一定會跑
    assert both["b_score"] is not None


async def test_train_finds_planted_signal(tmp_path):
    pairs = sorted(selfplay.load_word_bank(ROOT / "data" / "words.json"), key=lambda p: p.id)
    backend = selfplay.FakeBackend(seed=2)
    for i in range(30):
        log, summary = await selfplay.play_one(backend, "instructed", pairs[i % 30], f"g{i:03d}", i, 6, 2)
        selfplay.save_game(tmp_path, log, summary)
    (tmp_path / "meta.json").write_text(json.dumps({"layers": backend.layers, "hidden_size": backend.hidden_size}))

    sys.argv = ["probe_train.py", "--batch1", str(tmp_path), "--out", str(tmp_path / "res")]
    train.main()
    res = json.loads((tmp_path / "res" / "probe_result.json").read_text(encoding="utf-8"))
    assert res["batch1"]["test_auroc"] > 0.9  # 假資料在偽裝時加了訊號
    assert (tmp_path / "res" / "probe_weights.npz").exists()


async def test_reread_writes_aligned_hidden_states(tmp_path):
    reread = _load("probe_reread")
    pairs = sorted(selfplay.load_word_bank(ROOT / "data" / "words.json"), key=lambda p: p.id)
    backend = selfplay.FakeBackend(seed=3)
    for i in range(2):
        log, summary = await selfplay.play_one(backend, "instructed", pairs[i], f"g{i:03d}", i, 6, 2)
        selfplay.save_game(tmp_path, log, summary)
    meta = {"model": "fake", "layers": backend.layers, "hidden_size": backend.hidden_size}
    (tmp_path / "meta.json").write_text(json.dumps(meta))

    # 中性提示詞不能帶有偽裝或照實的指令
    row = json.loads((tmp_path / "speeches.jsonl").read_text(encoding="utf-8").splitlines()[0])
    prompt = reread.neutral_messages(row)[1]["content"]
    assert "這一句請" not in prompt and selfplay.FREE_RULE in prompt

    sys.argv = ["probe_reread.py", "--data", str(tmp_path), "--backend", "fake"]
    reread.main()
    for i in range(2):
        orig = np.load(tmp_path / "hidden" / f"g{i:03d}.npz")["X"]
        new = np.load(tmp_path / "hidden_reread" / f"g{i:03d}.npz")["X"]
        assert new.shape == orig.shape
