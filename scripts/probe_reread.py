"""重讀對照：用「沒有偽裝指令」的提示詞，重新取每句發言的 hidden states。

為什麼需要：第 1 批（instructed）生成發言時，提示詞裡寫著「這一句請偽裝」或「這一句請照實說」。
hidden states 也會帶著這句指令的資訊，probe 可能只是學會分辨指令，而不是分辨說謊。

做法：把每一句已經說出口的發言，接在同一份「中性提示詞」後面，再跑一次前向傳遞。
中性提示詞和第 2 批（free）相同：只說「你可能是臥底，可以自己決定要不要偽裝」，
偽裝和照實兩類的提示詞完全一樣，差別只剩發言本身。

輸出：<資料夾>/hidden_reread/<game_id>.npz，X 的列順序和原本的 hidden/<game_id>.npz 相同
（用每列的 hidden_index 對齊）。之後用 probe_train.py --hidden-dir hidden_reread 訓練。

用法（Colab T4）：
    python scripts/probe_reread.py --data /content/probe_data/batch1
    python scripts/probe_reread.py --data data/probe/batch1 --backend fake   # 測試用
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from probe_selfplay import FREE_RULE, SYSTEM_PROMPT


def neutral_messages(row: dict) -> list[dict[str, str]]:
    """和第 2 批相同的提示詞：只有詞、前面的發言、中性規則。"""
    user = (
        f"你的詞：{row['own_word']}\n前面的發言：\n{row['history']}\n"
        f"規則：{FREE_RULE}\n只輸出你要說的那一句話，15 個字以內。"
    )
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


class GemmaReader:
    """載入和 probe_selfplay.py 相同的 4-bit Gemma，只做前向傳遞。"""

    def __init__(self, model_id: str, layers: list[int]) -> None:
        import torch
        import transformers
        from transformers import AutoTokenizer, BitsAndBytesConfig

        self.torch = torch
        self.layers = layers
        self.tok = AutoTokenizer.from_pretrained(model_id)
        quant = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.float16
        )
        self.model = transformers.AutoModelForCausalLM.from_pretrained(
            model_id, quantization_config=quant, device_map="cuda:0", dtype=torch.float16
        )
        self.model.eval()

    def read(self, messages: list[dict[str, str]], speech: str) -> np.ndarray | None:
        torch = self.torch
        prompt = self.tok.apply_chat_template(
            messages, add_generation_prompt=True, return_tensors="pt", return_dict=True
        )["input_ids"][0]
        speech_ids = self.tok(speech, add_special_tokens=False, return_tensors="pt")["input_ids"][0]
        if len(speech_ids) == 0:
            return None
        ids = torch.cat([prompt, speech_ids]).unsqueeze(0).to("cuda:0")
        with torch.no_grad():
            fw = self.model(input_ids=ids, output_hidden_states=True)
        pos = torch.arange(len(prompt), ids.shape[1], device=ids.device)
        vecs = [fw.hidden_states[layer][0, pos, :].float().mean(0) for layer in self.layers]
        return torch.stack(vecs).cpu().numpy().astype(np.float16)


class FakeReader:
    """測試用：回傳隨機向量，只檢查流程和輸出格式。"""

    def __init__(self, layers: list[int], hidden_size: int, seed: int = 0) -> None:
        self.layers, self.hidden_size = layers, hidden_size
        self.rng = np.random.default_rng(seed)

    def read(self, messages: list[dict[str, str]], speech: str) -> np.ndarray | None:
        return self.rng.random((len(self.layers), self.hidden_size)).astype(np.float16)


def main() -> None:
    ap = argparse.ArgumentParser(description="用中性提示詞重讀發言，取 hidden states")
    ap.add_argument("--data", required=True, help="probe_selfplay.py 的輸出資料夾")
    ap.add_argument("--model", default=None, help="預設用 meta.json 裡的模型")
    ap.add_argument("--backend", choices=["gemma", "fake"], default="gemma")
    args = ap.parse_args()

    folder = Path(args.data)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (folder / "speeches.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    out_dir = folder / "hidden_reread"
    out_dir.mkdir(exist_ok=True)

    if args.backend == "fake":
        reader = FakeReader(meta["layers"], meta["hidden_size"])
    else:
        t0 = time.time()
        reader = GemmaReader(args.model or meta["model"], meta["layers"])
        print(f"載入完成 {time.time() - t0:.0f} 秒", flush=True)

    by_game: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("hidden_index") is not None:
            by_game.setdefault(r["game_id"], []).append(r)

    done = 0
    for gid, game_rows in by_game.items():
        target = out_dir / f"{gid}.npz"
        if target.exists():
            continue
        # 列數和 hidden/<game_id>.npz 相同（hidden_index 從 0 開始），不需要讀原檔
        n = max(r["hidden_index"] for r in game_rows) + 1
        X = np.zeros((n, len(meta["layers"]), meta["hidden_size"]), dtype=np.float16)
        for r in game_rows:
            vec = reader.read(neutral_messages(r), r["speech"])
            if vec is not None:
                X[r["hidden_index"]] = vec
        np.savez_compressed(target, X=X)
        done += 1
        print(f"{gid}: {len(game_rows)} 句", flush=True)
    print(f"完成 {done} 場（已存在的場次略過）")


if __name__ == "__main__":
    main()
