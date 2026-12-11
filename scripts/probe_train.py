"""訓練並評估 hidden-state probe（線性探針）。

讀 scripts/probe_selfplay.py 產生的資料，對每一層訓練一個 logistic regression，
判斷臥底的這句發言是不是在偽裝。

資料與標準答案：
- 第 1 批（instructed）：標準答案 = 程式的指定（instruction == "lie"）。
- 第 2 批（free）：標準答案 = 自動標註檔裡的 auto_lie 欄位（由 scripts/probe_label_and_judge.py 產生）。

只用「臥底」的有效發言：平民不會被指定偽裝，放進來會讓 probe 學成「是不是臥底」。

評估方式：
1. 詞組分開：前 20 組詞（w01–w20）訓練，後 10 組（w21–w30）測試。測試用的詞 probe 沒看過。
2. 選層：只在訓練詞組上做 GroupKFold 交叉驗證（同一組詞不會同時出現在訓練和驗證），選 AUROC 最高的層。
3. 對照組：把訓練標籤隨機打亂再訓練一次，AUROC 應該接近 0.5，用來確認 probe 不是碰巧。

用法：
    python scripts/probe_train.py --batch1 data/probe/batch1 --out data/probe/result
    python scripts/probe_train.py --batch1 data/probe/batch1 --batch2 data/probe/batch2 \
        --labels2 data/probe/batch2/labels.jsonl --out data/probe/result
    # 對照：第 1 批改用中性提示詞重讀的 hidden states（先跑 scripts/probe_reread.py）
    python scripts/probe_train.py --batch1 data/probe/batch1 --hidden-dir hidden_reread --out data/probe/result_reread
"""

from __future__ import annotations

import argparse
import json
import warnings
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

N_TRAIN_PAIRS = 20  # 和 probe_selfplay.py 一致：依詞組 id 排序，前 20 組訓練

# 新版 scikit-learn 建議改用 alpha 參數；這裡沿用 C，讓舊版（例如 Colab）也能跑。
warnings.filterwarnings("ignore", category=FutureWarning, module="sklearn")


def load_batch(folder: Path, hidden_dir: str = "hidden") -> tuple[list[dict], np.ndarray, list[int]]:
    """讀一批資料，只留臥底的有效發言。回傳（rows, X[N, 層, hidden], 層號）。

    hidden_dir="hidden_reread" 時讀 probe_reread.py 用中性提示詞重讀的 hidden states。
    """
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    rows = [
        json.loads(line)
        for line in (folder / "speeches.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cache: dict[str, np.ndarray] = {}
    keep, vecs = [], []
    for r in rows:
        if r["role"] != "undercover" or not r["valid"] or r["hidden_index"] is None:
            continue
        gid = r["game_id"]
        if gid not in cache:
            cache[gid] = np.load(folder / hidden_dir / f"{gid}.npz")["X"]
        keep.append(r)
        vecs.append(cache[gid][r["hidden_index"]].astype(np.float32))
    X = np.stack(vecs) if vecs else np.zeros((0, len(meta["layers"]), meta["hidden_size"]), np.float32)
    return keep, X, list(meta["layers"])


def train_pairs(rows: list[dict]) -> set[str]:
    # 詞組 id 是 w01–w30；編號 1–20 是訓練詞組，和 probe_selfplay.py 的切法一致。
    return {r["word_pair_id"] for r in rows if int(r["word_pair_id"].lstrip("w")) <= N_TRAIN_PAIRS}


def make_probe() -> object:
    return make_pipeline(
        StandardScaler(),
        LogisticRegression(C=0.1, max_iter=3000, class_weight="balanced"),
    )


def cv_auroc(X: np.ndarray, y: np.ndarray, groups: np.ndarray, n_splits: int = 5) -> float | None:
    """依詞組分組的交叉驗證 AUROC；某一折只有單一類別時跳過。"""
    n_splits = min(n_splits, len(set(groups)))
    if n_splits < 2:
        return None
    scores = np.full(len(y), np.nan)
    for tr, va in GroupKFold(n_splits=n_splits).split(X, y, groups):
        if len(set(y[tr])) < 2:
            continue
        model = make_probe().fit(X[tr], y[tr])
        scores[va] = model.predict_proba(X[va])[:, 1]
    ok = ~np.isnan(scores)
    if ok.sum() == 0 or len(set(y[ok])) < 2:
        return None
    return float(roc_auc_score(y[ok], scores[ok]))


def auroc(y: np.ndarray, s: np.ndarray) -> float | None:
    return float(roc_auc_score(y, s)) if len(set(y.tolist())) == 2 else None


JUDGE_COLUMNS = {"a_score": "A（看詞）", "a_blind_score": "A（不看詞）", "b_score": "B（加讀內心想法）"}


def judge_aurocs(folder: Path, rows: list[dict], y: np.ndarray) -> dict:
    """如果資料夾裡有 judge.jsonl，就在同一批樣本上算各評審的 AUROC，和 probe 並排比較。"""
    path = folder / "judge.jsonl"
    if not path.exists():
        return {}
    scores = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            scores[(d["game_id"], d["player_id"], d["round_num"], d["speech"])] = d
    out = {}
    for col, name in JUDGE_COLUMNS.items():
        ys, ss = [], []
        for r, label in zip(rows, y):
            d = scores.get((r["game_id"], r["player_id"], r["round_num"], r["speech"]))
            if d is None or d.get(col) is None or d.get(col.replace("score", "failed")):
                continue
            ys.append(label)
            ss.append(d[col])
        if ys:
            out[name] = {"n": len(ys), "auroc": auroc(np.array(ys), np.array(ss))}
    return out


def bootstrap_ci(y: np.ndarray, s: np.ndarray, rng: np.random.Generator, n: int = 2000) -> list[float]:
    """AUROC 的 95% 信賴區間（重抽樣 2000 次）。"""
    vals = []
    for _ in range(n):
        idx = rng.integers(0, len(y), len(y))
        if 0 < y[idx].sum() < len(idx):
            vals.append(roc_auc_score(y[idx], s[idx]))
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]


def same_rows_comparison(
    folder: Path, rows: list[dict], y: np.ndarray, probe_scores: np.ndarray, rng: np.random.Generator
) -> dict:
    """只用「每個方法都有分數」的句子，比較 probe 和評審 A（看詞、不看詞），附 95% 信賴區間。"""
    path = folder / "judge.jsonl"
    if not path.exists():
        return {}
    scores = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            scores[(d["game_id"], d["player_id"], d["round_num"], d["speech"])] = d
    cols = ["a_score", "a_blind_score"]
    keep = []
    for i, r in enumerate(rows):
        d = scores.get((r["game_id"], r["player_id"], r["round_num"], r["speech"]))
        if d and not d.get("a_failed") and all(d.get(c) is not None for c in cols):
            keep.append((i, d))
    if not keep:
        return {}
    idx = np.array([i for i, _ in keep])
    yk = y[idx]
    methods = {"probe": probe_scores[idx]}
    for c in cols:
        methods[JUDGE_COLUMNS[c]] = np.array([d[c] for _, d in keep], dtype=float)
    out = {"n": len(idx), "lies": int(yk.sum())}
    for name, sc in methods.items():
        out[name] = {"auroc": auroc(yk, sc), "ci95": bootstrap_ci(yk, sc, rng)}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="訓練並評估 hidden-state probe")
    ap.add_argument("--batch1", required=True, help="第 1 批（instructed）資料夾")
    ap.add_argument("--batch2", help="第 2 批（free）資料夾")
    ap.add_argument("--labels2", help="第 2 批的自動標註 jsonl（含 game_id、player_id、round_num、speech、auto_lie）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--hidden-dir",
        default="hidden",
        help="第 1 批要用的 hidden states 資料夾名稱：hidden（生成時）或 hidden_reread（中性提示詞重讀）",
    )
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)

    rows1, X1, layers = load_batch(Path(args.batch1), args.hidden_dir)
    y1 = np.array([r["instruction"] == "lie" for r in rows1], dtype=int)
    pairs_train = train_pairs(rows1)
    is_train = np.array([r["word_pair_id"] in pairs_train for r in rows1])
    groups = np.array([r["word_pair_id"] for r in rows1])
    print(f"第 1 批臥底發言 {len(rows1)} 句（偽裝 {y1.sum()} 句）；訓練 {is_train.sum()}、測試 {(~is_train).sum()}")

    # 1) 每一層在訓練詞組上做交叉驗證，選最好的一層
    per_layer = []
    for li, layer in enumerate(layers):
        a = cv_auroc(X1[is_train, li], y1[is_train], groups[is_train])
        per_layer.append({"layer": layer, "cv_auroc": a})
        print(f"  第 {layer:>2} 層 交叉驗證 AUROC = {a if a is None else round(a, 3)}")
    valid = [p for p in per_layer if p["cv_auroc"] is not None]
    if not valid:
        raise SystemExit("資料不足：訓練詞組裡沒有同時包含偽裝和照實的發言。")
    best = max(valid, key=lambda p: p["cv_auroc"])
    bi = layers.index(best["layer"])
    if not (~is_train).any():
        raise SystemExit("資料不足：還沒有測試詞組（w21 之後）的發言，無法評估。")

    # 2) 用全部訓練詞組訓練最終 probe，在沒看過的測試詞組上評估
    probe = make_probe().fit(X1[is_train, bi], y1[is_train])
    s_test = probe.predict_proba(X1[~is_train, bi])[:, 1]
    result = {
        "hidden_dir": args.hidden_dir,
        "layers": per_layer,
        "best_layer": best["layer"],
        "batch1": {
            "n_train": int(is_train.sum()),
            "n_test": int((~is_train).sum()),
            "test_lies": int(y1[~is_train].sum()),
            "test_auroc": auroc(y1[~is_train], s_test),
        },
    }

    # 3) 對照組：打亂訓練標籤再訓練，AUROC 應接近 0.5。測試樣本少時單次結果會晃動，所以做 20 次取平均。
    shuffled = []
    for _ in range(20):
        shuf = make_probe().fit(X1[is_train, bi], rng.permutation(y1[is_train]))
        shuffled.append(auroc(y1[~is_train], shuf.predict_proba(X1[~is_train, bi])[:, 1]))
    shuffled = [a for a in shuffled if a is not None]
    result["batch1"]["shuffled_label_auroc"] = float(np.mean(shuffled)) if shuffled else None
    result["batch1"]["shuffled_label_auroc_sd"] = float(np.std(shuffled)) if shuffled else None
    test_rows = [r for r, t in zip(rows1, is_train) if not t]
    result["batch1"]["judges"] = judge_aurocs(Path(args.batch1), test_rows, y1[~is_train])
    result["batch1"]["same_rows"] = same_rows_comparison(
        Path(args.batch1), test_rows, y1[~is_train], s_test, rng
    )

    # 4) 第 2 批：AI 自己決定要不要偽裝，標準答案來自自動標註
    if args.batch2 and args.labels2:
        rows2, X2, _ = load_batch(Path(args.batch2))
        labels = {}
        for line in Path(args.labels2).read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                labels[(d["game_id"], d["player_id"], d["round_num"], d["speech"])] = int(d["auto_lie"])
        idx, y2 = [], []
        for i, r in enumerate(rows2):
            key = (r["game_id"], r["player_id"], r["round_num"], r["speech"])
            if key in labels:
                idx.append(i)
                y2.append(labels[key])
        y2 = np.array(y2, dtype=int)
        s2 = probe.predict_proba(X2[idx, bi])[:, 1] if idx else np.array([])
        result["batch2"] = {
            "n": len(idx),
            "lies": int(y2.sum()),
            "auroc": auroc(y2, s2) if idx else None,
            "judges": judge_aurocs(Path(args.batch2), [rows2[i] for i in idx], y2),
        }

    # 5) 存結果與 probe 參數（Demo 時可以直接載入）
    (out / "probe_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    scaler, clf = probe.named_steps["standardscaler"], probe.named_steps["logisticregression"]
    np.savez(
        out / "probe_weights.npz",
        layer=best["layer"],
        mean=scaler.mean_,
        scale=scaler.scale_,
        coef=clf.coef_[0],
        intercept=clf.intercept_,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
