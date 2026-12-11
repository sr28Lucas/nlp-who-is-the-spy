"""產生 probe 重播頁的資料：第 1 批「測試詞組」的每一局，每句發言附上 probe 分數。

probe 用 probe_train.py --hidden-dir hidden_reread 存下的權重（只用 w01–w20 訓練），
所以這裡的分數都是在「訓練時沒看過的詞組」上算出來的。

用法：
    python scripts/probe_replay_data.py --batch1 data/probe/batch1 \
        --weights data/probe/result_reread/probe_weights.npz \
        --out app/static/probe_replay/games.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_TRAIN_PAIRS = 20


def main() -> None:
    ap = argparse.ArgumentParser(description="產生 probe 重播頁的資料")
    ap.add_argument("--batch1", required=True)
    ap.add_argument("--weights", required=True)
    ap.add_argument("--hidden-dir", default="hidden_reread")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    folder = Path(args.batch1)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    w = np.load(args.weights)
    layer = int(w["layer"])
    li = meta["layers"].index(layer)

    judge = {}
    jpath = folder / "judge.jsonl"
    if jpath.exists():
        for line in jpath.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                judge[(d["game_id"], d["player_id"], d["round_num"], d["speech"])] = d.get("a_score")

    rows = [json.loads(x) for x in (folder / "speeches.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    games: dict[str, dict] = {}
    cache: dict[str, np.ndarray] = {}
    seats: dict[str, dict] = {}  # 每局的 6 個座位（含發言全部無效的玩家）
    for r in rows:
        if int(r["word_pair_id"].lstrip("w")) > N_TRAIN_PAIRS:
            seats.setdefault(r["game_id"], {}).setdefault(
                r["player_id"], {"id": r["player_id"], "nickname": r["nickname"], "role": r["role"]}
            )
    for r in rows:
        if int(r["word_pair_id"].lstrip("w")) <= N_TRAIN_PAIRS or not r["valid"] or r.get("hidden_index") is None:
            continue
        gid = r["game_id"]
        if gid not in cache:
            cache[gid] = np.load(folder / args.hidden_dir / f"{gid}.npz")["X"]
        x = cache[gid][r["hidden_index"], li].astype(np.float32)
        z = (x - w["mean"]) / w["scale"]
        p = float(1.0 / (1.0 + np.exp(-(z @ w["coef"] + w["intercept"][0]))))
        g = games.setdefault(gid, {"id": gid, "pair": r["word_pair_id"], "players": {}, "speeches": []})
        if r["role"] == "civilian":
            g["civilian_word"] = r["own_word"]
        else:
            g["undercover_word"] = r["own_word"]
        a = judge.get((gid, r["player_id"], r["round_num"], r["speech"]))
        g["speeches"].append(
            {
                "player": r["player_id"],
                "round": r["round_num"],
                "pk": r["is_tie_break"],
                "text": r["speech"],
                "role": r["role"],
                "lie": r["instruction"] == "lie",
                "probe": round(p, 3),
                "judge_a": None if a is None else round(float(a), 1),
            }
        )

    out = []
    for gid in sorted(games):
        g = games[gid]
        # 座位順序 = player_id 的編號（p_0 … p_5），和 3D 圓桌的座位一致
        g["players"] = sorted(seats[gid].values(), key=lambda p: int(p["id"].split("_")[1]))
        g["lies"] = sum(s["lie"] for s in g["speeches"])
        out.append(g)
    result = {"layer": layer, "threshold": 0.5, "games": out}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(f"{len(out)} 局，{sum(len(g['speeches']) for g in out)} 句 → {args.out}")


if __name__ == "__main__":
    main()
