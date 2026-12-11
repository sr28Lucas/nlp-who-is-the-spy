"""把 probe_train.py 的結果畫成兩張圖（給簡報用）。

圖 1：每一層的交叉驗證 AUROC。可同時畫「生成時」和「中性提示詞重讀」兩條線。
圖 2：同一批測試樣本上，各偵測方法的 AUROC 長條圖（A 看詞、A 不看詞、B、probe、打亂標籤對照）。

用法：
    python scripts/probe_plot.py --result data/probe/result/probe_result.json \
        --reread data/probe/result_reread/probe_result.json --out data/probe/figures
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

ACCENT = "#e9602f"  # 珊瑚橘：probe
MUTED = "#8a8496"  # 灰：對照與其他方法
INK = "#2b2d42"


def use_cjk_font() -> None:
    for name in ["Noto Sans CJK TC", "Noto Sans TC", "Microsoft JhengHei", "PingFang TC"]:
        if any(f.name == name for f in font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = name
            break
    plt.rcParams["axes.unicode_minus"] = False


def style(ax) -> None:
    for side in ["top", "right"]:
        ax.spines[side].set_visible(False)
    ax.spines["left"].set_color(MUTED)
    ax.spines["bottom"].set_color(MUTED)
    ax.tick_params(colors=INK)
    ax.set_ylim(0.3, 1.02)
    ax.axhline(0.5, color=MUTED, lw=1, ls="--")


def plot_layers(results: dict[str, dict], out: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4), dpi=200)
    colors = {"生成時": ACCENT, "中性提示詞重讀": INK}
    for label, res in results.items():
        pts = [(p["layer"], p["cv_auroc"]) for p in res["layers"] if p["cv_auroc"] is not None]
        ax.plot([p[0] for p in pts], [p[1] for p in pts], marker="o", lw=2, color=colors.get(label, MUTED), label=label)
    style(ax)
    ax.text(ax.get_xlim()[1], 0.51, "隨機猜 = 0.5", ha="right", va="bottom", color=MUTED, fontsize=9)
    ax.set_xlabel("層（layer）")
    ax.set_ylabel("交叉驗證 AUROC")
    ax.set_title("每一層的 hidden states 能分辨偽裝的程度", loc="left", color=INK)
    if len(results) > 1:
        ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(out / "probe_layers.png")
    plt.close(fig)


def plot_methods(res: dict, batch: str, out: Path, name: str, suffix: str = "") -> None:
    part = res.get(batch) or {}
    same = part.get("same_rows") or {}
    bars: list[tuple[str, float, list[float] | None]] = []
    if same:
        # 同一批句子上的比較，附 95% 信賴區間
        for key, label in [("A（看詞）", "A（看詞）"), ("A（不看詞）", "A（不看詞）"), ("probe", "probe（內部訊號）")]:
            if key in same and same[key]["auroc"] is not None:
                bars.append((label, same[key]["auroc"], same[key].get("ci95")))
    else:
        bars = [(k, v["auroc"], None) for k, v in (part.get("judges") or {}).items() if v.get("auroc") is not None]
        probe_auc = part.get("test_auroc", part.get("auroc"))
        if probe_auc is not None:
            bars.append(("probe（內部訊號）", probe_auc, None))
    if part.get("shuffled_label_auroc") is not None:
        sd = part.get("shuffled_label_auroc_sd") or 0.0
        m = part["shuffled_label_auroc"]
        bars.append(("對照：打亂標籤", m, [m - 1.96 * sd, m + 1.96 * sd]))
    if not bars:
        return
    fig, ax = plt.subplots(figsize=(7, 4), dpi=200)
    xs = range(len(bars))
    colors = [ACCENT if b[0].startswith("probe") else MUTED for b in bars]
    ax.bar(xs, [b[1] for b in bars], color=colors, width=0.6)
    for i, (_, v, ci) in enumerate(bars):
        if ci:
            ax.errorbar(i, v, yerr=[[v - ci[0]], [ci[1] - v]], color=INK, capsize=4, lw=1)
        top = ci[1] if ci else v
        ax.text(i, min(top, 1.0) + 0.02, f"{v:.2f}", ha="center", va="bottom", color=INK, fontsize=10)
    style(ax)
    ax.set_ylim(0, 1.12)  # 長條圖從 0 開始，避免誇大差距
    ax.set_xticks(list(xs), [b[0] for b in bars])
    ax.set_ylabel("AUROC（測試詞組）")
    n = same.get("n") or part.get("n_test")
    ax.set_title(name + (f"（{n} 句，誤差線 = 95% 信賴區間）" if n else ""), loc="left", color=INK, fontsize=11)
    fig.tight_layout()
    fig.savefig(out / f"methods_{batch}{suffix}.png")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description="畫 probe 實驗結果")
    ap.add_argument("--result", required=True, help="生成時 hidden states 的 probe_result.json")
    ap.add_argument("--reread", help="中性提示詞重讀的 probe_result.json（可省略）")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    use_cjk_font()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    main_res = json.loads(Path(args.result).read_text(encoding="utf-8"))
    layer_sets = {"生成時": main_res}
    if args.reread:
        reread_res = json.loads(Path(args.reread).read_text(encoding="utf-8"))
        layer_sets["中性提示詞重讀"] = reread_res
        plot_methods(reread_res, "batch1", out, "第 1 批（中性提示詞重讀）：各方法的 AUROC", "_reread")
    plot_layers(layer_sets, out)
    plot_methods(main_res, "batch1", out, "第 1 批（程式指定偽裝）：各方法的 AUROC")
    plot_methods(main_res, "batch2", out, "第 2 批（AI 自己決定）：各方法的 AUROC")
    print("圖已存到", out)


if __name__ == "__main__":
    main()
