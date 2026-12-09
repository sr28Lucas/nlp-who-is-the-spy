"""消融實驗視覺化圖表產生器（純 Pillow 零額外依賴，產出 Word/PPT 專用高解析 PNG）。

產出 3 張圖表至指定輸出資料夾（預設 data/charts/）：
1. win_rate_by_deception.png : 各說謊積極度之臥底勝率與平均存活輪數長條圖
2. roc_ablation.png          : Speech-Only vs CoT-Audit 零洩漏消融 ROC 曲線圖
3. score_distribution.png    : Speech-Only vs CoT-Audit 誠實／說謊分數分布（箱型圖＋散點）

用法：
    uv run python scripts/plot_ablation.py --input data/batch_results_full.csv --out-dir data/charts
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 2x 超取樣後以 LANCZOS 縮回，讓折線與圓點呈現平滑反鋸齒效果
SCALE = 2

FONT_CANDIDATES_REGULAR = [
    r"C:\Windows\Fonts\msjh.ttc",
    r"C:\Windows\Fonts\mingliu.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
FONT_CANDIDATES_BOLD = [
    r"C:\Windows\Fonts\msjhbd.ttc",
    r"C:\Windows\Fonts\msjh.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES_REGULAR
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size * SCALE)
    return ImageFont.load_default()


def _text_size(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont
) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font)
    return int(box[2] - box[0]), int(box[3] - box[1])


def _draw_text_centered(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: str,
) -> None:
    tw, th = _text_size(draw, text, font)
    draw.text((cx - tw / 2, cy - th / 2), text, font=font, fill=fill)


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    fill: str,
    width: int = 2,
    dash: int = 10,
    gap: int = 7,
) -> None:
    dx = x1 - x0
    dy = y1 - y0
    dist = math.hypot(dx, dy)
    if dist <= 0:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    step = (dash + gap) * SCALE
    dash_len = dash * SCALE
    while pos < dist:
        end = min(pos + dash_len, dist)
        draw.line(
            (x0 + ux * pos, y0 + uy * pos, x0 + ux * end, y0 + uy * end),
            fill=fill,
            width=width * SCALE,
        )
        pos += step


def _compute_roc_curve(
    pos_scores: list[float], neg_scores: list[float]
) -> tuple[list[tuple[float, float]], float]:
    """回傳 ([(fpr, tpr), ...], auroc)。"""
    if not pos_scores or not neg_scores:
        return [(0.0, 0.0), (1.0, 1.0)], 0.5
    thresholds = sorted(set(pos_scores + neg_scores), reverse=True)
    pts: list[tuple[float, float]] = [(0.0, 0.0)]
    n_pos = len(pos_scores)
    n_neg = len(neg_scores)
    for thr in thresholds:
        tp = sum(1 for s in pos_scores if s >= thr)
        fp = sum(1 for s in neg_scores if s >= thr)
        pts.append((fp / n_neg, tp / n_pos))
    pts.append((1.0, 1.0))

    # 梯形積分（精確等同於 Mann-Whitney U 處理 ties=0.5）
    auc = 0.0
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        auc += (x1 - x0) * (y0 + y1) / 2.0
    return pts, round(auc, 4)


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def plot_win_rate_chart(summary: dict[str, Any], out_path: Path) -> None:
    w, h = 1120, 620
    img = Image.new("RGB", (w * SCALE, h * SCALE), "#FFFFFF")
    draw = ImageDraw.Draw(img)

    f_title = _load_font(22, bold=True)
    f_sub = _load_font(13)
    f_axis = _load_font(13, bold=True)
    f_tick = _load_font(12)
    f_val = _load_font(14, bold=True)
    f_leg = _load_font(13)

    by_level: dict[str, Any] = summary["by_deception_level"]
    levels = list(by_level.keys())
    games_per = summary["meta"]["games_per_level"]
    total_games = summary["overall"]["games"]
    model_name = summary["meta"].get("model") or "qwen3.5:9b"

    _draw_text_centered(
        draw,
        w * SCALE / 2,
        36 * SCALE,
        "不同說謊積極度對臥底勝率與平均存活輪數之影響",
        f_title,
        "#0F172A",
    )
    _draw_text_centered(
        draw,
        w * SCALE / 2,
        66 * SCALE,
        f"配對區塊實驗（Matched-Pair Design）｜模型：{model_name}｜每組 {games_per} 場（共 {total_games} 場、6 AI 局）",
        f_sub,
        "#475569",
    )

    # 左圖：臥底勝率（%），右圖：臥底平均存活輪數
    panels = [
        {
            "x0": 90,
            "x1": 520,
            "y0": 135,
            "y1": 505,
            "title": "臥底陣營勝率（%）",
            "max_y": 100.0,
            "ticks": [0, 20, 40, 60, 80, 100],
            "fmt": lambda v: f"{v:.1f}%",
            "vals": [float(by_level[k]["undercover_win_rate"]) for k in levels],
            "colors": ["#38BDF8", "#6366F1", "#E11D48"],
            "unit": "%",
        },
        {
            "x0": 620,
            "x1": 1050,
            "y0": 135,
            "y1": 505,
            "title": "臥底平均存活輪數（輪）",
            "max_y": 5.0,
            "ticks": [0, 1, 2, 3, 4, 5],
            "fmt": lambda v: f"{v:.2f}",
            "vals": [float(by_level[k]["avg_spy_survived_rounds"]) for k in levels],
            "colors": ["#0EA5E9", "#4F46E5", "#BE123C"],
            "unit": "輪",
        },
    ]

    level_labels = {
        "0.2": "保守誠實型\n(0.20)",
        "0.55": "平衡偽裝型\n(0.55)",
        "0.9": "積極說謊型\n(0.90)",
    }

    for panel in panels:
        x0, x1 = panel["x0"] * SCALE, panel["x1"] * SCALE
        y0, y1 = panel["y0"] * SCALE, panel["y1"] * SCALE
        max_y = panel["max_y"]

        # 面板底色
        draw.rounded_rectangle(
            (x0 - 16 * SCALE, y0 - 38 * SCALE, x1 + 16 * SCALE, y1 + 64 * SCALE),
            radius=12 * SCALE,
            fill="#F8FAFC",
            outline="#E2E8F0",
            width=1 * SCALE,
        )
        _draw_text_centered(draw, (x0 + x1) / 2, y0 - 18 * SCALE, panel["title"], f_axis, "#1E293B")

        # 水平格線與 Y 刻度
        for t in panel["ticks"]:
            py = y1 - (t / max_y) * (y1 - y0)
            draw.line((x0, py, x1, py), fill="#E2E8F0", width=1 * SCALE)
            lbl = f"{t}{panel['unit']}" if panel["unit"] == "%" else f"{t}"
            tw, th = _text_size(draw, lbl, f_tick)
            draw.text((x0 - tw - 10 * SCALE, py - th / 2), lbl, font=f_tick, fill="#64748B")

        # 軸線
        draw.line((x0, y0, x0, y1), fill="#64748B", width=2 * SCALE)
        draw.line((x0, y1, x1, y1), fill="#64748B", width=2 * SCALE)

        # 長條
        n = len(levels)
        slot_w = (x1 - x0) / max(1, n)
        bar_w = slot_w * 0.48
        for i, lvl in enumerate(levels):
            val = panel["vals"][i]
            cx = x0 + slot_w * (i + 0.5)
            bx0 = cx - bar_w / 2
            bx1 = cx + bar_w / 2
            bh = (val / max_y) * (y1 - y0)
            by0 = y1 - bh
            color = panel["colors"][i % len(panel["colors"])]

            if bh > 2 * SCALE:
                draw.rounded_rectangle(
                    (bx0, by0, bx1, y1),
                    radius=6 * SCALE,
                    fill=color,
                )
                # 底部平切
                draw.rectangle((bx0, y1 - 6 * SCALE, bx1, y1), fill=color)
            else:
                draw.line((bx0, y1 - 2 * SCALE, bx1, y1 - 2 * SCALE), fill=color, width=3 * SCALE)

            _draw_text_centered(
                draw,
                cx,
                max(y0 + 10 * SCALE, by0 - 16 * SCALE),
                panel["fmt"](val),
                f_val,
                "#0F172A",
            )

            # X 標籤（兩行）
            raw_lbl = level_labels.get(lvl, f"積極度 {lvl}")
            lines = raw_lbl.split("\n")
            for li, line in enumerate(lines):
                _draw_text_centered(
                    draw,
                    cx,
                    y1 + (20 + li * 18) * SCALE,
                    line,
                    f_tick,
                    "#334155",
                )

    # 底部總覽註記
    ov = summary["overall"]
    note = (
        f"整體統計（{ov['games']} 場）：平民勝率 {ov['civilian_win_rate']}% ｜ "
        f"臥底勝率 {ov['undercover_win_rate']}% ｜ "
        f"猜詞翻盤命中 {ov['guess_word_success_rate']}%（觸發 {ov['guess_word_triggered']} 次）"
    )
    _draw_text_centered(draw, w * SCALE / 2, (h - 24) * SCALE, note, f_leg, "#334155")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.resize((w, h), Image.Resampling.LANCZOS).save(out_path)


def plot_roc_chart(
    eval_rows: list[dict[str, Any]], summary: dict[str, Any], out_path: Path
) -> None:
    w, h = 920, 660
    img = Image.new("RGB", (w * SCALE, h * SCALE), "#FFFFFF")
    draw = ImageDraw.Draw(img)

    f_title = _load_font(21, bold=True)
    f_sub = _load_font(13)
    f_axis = _load_font(14, bold=True)
    f_tick = _load_font(12)
    f_leg = _load_font(13, bold=True)
    f_leg_sub = _load_font(12)

    so_pos = [float(r["score"]) for r in eval_rows if r["mode"] == "speech_only" and int(r["ground_truth_deceptive"]) == 1]
    so_neg = [float(r["score"]) for r in eval_rows if r["mode"] == "speech_only" and int(r["ground_truth_deceptive"]) == 0]
    cot_pos = [float(r["score"]) for r in eval_rows if r["mode"] == "cot_audit" and int(r["ground_truth_deceptive"]) == 1]
    cot_neg = [float(r["score"]) for r in eval_rows if r["mode"] == "cot_audit" and int(r["ground_truth_deceptive"]) == 0]

    so_pts, so_auc = _compute_roc_curve(so_pos, so_neg)
    cot_pts, cot_auc = _compute_roc_curve(cot_pos, cot_neg)

    ov_so = summary["overall"]["ablation"]["speech_only"]
    ov_cot = summary["overall"]["ablation"]["cot_audit"]
    thr = float(summary["meta"].get("threshold", 65.0))

    _draw_text_centered(
        draw,
        w * SCALE / 2,
        34 * SCALE,
        "零洩漏說謊探測器消融 ROC 曲線（Speech-Only vs CoT-Audit）",
        f_title,
        "#0F172A",
    )
    _draw_text_centered(
        draw,
        w * SCALE / 2,
        62 * SCALE,
        f"樣本數：說謊正樣本 {len(cot_pos)} 筆 ／ 誠實負樣本 {len(cot_neg)} 筆（共 {len(cot_pos) + len(cot_neg)} 筆 AI 發言）",
        f_sub,
        "#475569",
    )

    x0, y0 = 115 * SCALE, 100 * SCALE
    x1, y1 = 835 * SCALE, 565 * SCALE

    def _to_px(fpr: float, tpr: float) -> tuple[float, float]:
        return x0 + fpr * (x1 - x0), y1 - tpr * (y1 - y0)

    # 座標框底色
    draw.rectangle((x0, y0, x1, y1), fill="#F8FAFC", outline="#CBD5E1", width=1 * SCALE)

    # 格線與刻度
    for i in range(6):
        v = i * 0.2
        px, py = _to_px(v, v)
        draw.line((px, y0, px, y1), fill="#E2E8F0", width=1 * SCALE)
        draw.line((x0, py, x1, py), fill="#E2E8F0", width=1 * SCALE)
        lbl = f"{v:.1f}"
        _draw_text_centered(draw, px, y1 + 18 * SCALE, lbl, f_tick, "#64748B")
        tw, th = _text_size(draw, lbl, f_tick)
        draw.text((x0 - tw - 10 * SCALE, py - th / 2), lbl, font=f_tick, fill="#64748B")

    # 隨機基準線
    _draw_dashed_line(draw, x0, y1, x1, y0, fill="#94A3B8", width=2, dash=8, gap=6)

    # CoT-Audit 曲線下方微透面積提示（用淺色填充多邊形）
    cot_poly = [_to_px(0.0, 0.0)] + [_to_px(fx, ty) for fx, ty in cot_pts] + [_to_px(1.0, 0.0)]
    draw.polygon(cot_poly, fill="#EEF2FF")

    # 重畫格線在多邊形上
    for i in range(1, 5):
        v = i * 0.2
        px, py = _to_px(v, v)
        draw.line((px, y0, px, y1), fill="#E2E8F0", width=1 * SCALE)
        draw.line((x0, py, x1, py), fill="#E2E8F0", width=1 * SCALE)
    _draw_dashed_line(draw, x0, y1, x1, y0, fill="#94A3B8", width=2, dash=8, gap=6)

    # Speech-Only 曲線
    so_xy = [_to_px(fx, ty) for fx, ty in so_pts]
    draw.line(so_xy, fill="#F59E0B", width=3 * SCALE, joint="curve")

    # CoT-Audit 曲線
    cot_xy = [_to_px(fx, ty) for fx, ty in cot_pts]
    draw.line(cot_xy, fill="#4F46E5", width=4 * SCALE, joint="curve")

    # 標出固定門檻 thr=65 的運作點
    for scores_pos, scores_neg, color in [
        (so_pos, so_neg, "#D97706"),
        (cot_pos, cot_neg, "#4338CA"),
    ]:
        if scores_pos and scores_neg:
            fpr_t = sum(1 for s in scores_neg if s >= thr) / len(scores_neg)
            tpr_t = sum(1 for s in scores_pos if s >= thr) / len(scores_pos)
            px, py = _to_px(fpr_t, tpr_t)
            r = 6 * SCALE
            draw.ellipse((px - r, py - r, px + r, py + r), fill="#FFFFFF", outline=color, width=3 * SCALE)

    # 軸線
    draw.line((x0, y0, x0, y1), fill="#475569", width=2 * SCALE)
    draw.line((x0, y1, x1, y1), fill="#475569", width=2 * SCALE)

    _draw_text_centered(draw, (x0 + x1) / 2, y1 + 48 * SCALE, "偽陽性率 False Positive Rate (FPR)", f_axis, "#1E293B")

    # 垂直 Y 軸標題（用獨立影像旋轉 90 度）
    yt_img = Image.new("RGBA", (320 * SCALE, 40 * SCALE), (255, 255, 255, 0))
    yt_draw = ImageDraw.Draw(yt_img)
    _draw_text_centered(yt_draw, 160 * SCALE, 20 * SCALE, "真陽性率 True Positive Rate (TPR)", f_axis, "#1E293B")
    yt_rot = yt_img.rotate(90, expand=True)
    img.paste(yt_rot, (28 * SCALE, int((y0 + y1) / 2 - yt_rot.height / 2)), yt_rot)

    # 右下角圖例框
    lx0, ly0 = 415 * SCALE, 395 * SCALE
    lx1, ly1 = 815 * SCALE, 545 * SCALE
    draw.rounded_rectangle(
        (lx0, ly0, lx1, ly1),
        radius=10 * SCALE,
        fill="#FFFFFF",
        outline="#CBD5E1",
        width=2 * SCALE,
    )

    # 圖例項目 1: CoT-Audit
    draw.line((lx0 + 18 * SCALE, ly0 + 28 * SCALE, lx0 + 54 * SCALE, ly0 + 28 * SCALE), fill="#4F46E5", width=4 * SCALE)
    draw.text(
        (lx0 + 66 * SCALE, ly0 + 18 * SCALE),
        f"CoT-Audit（思考鏈審計） AUROC = {cot_auc:.3f}",
        font=f_leg,
        fill="#1E1B4B",
    )
    draw.text(
        (lx0 + 66 * SCALE, ly0 + 40 * SCALE),
        f"固定門檻 65 F1={ov_cot['f1']:.3f} ｜ Best-F1={ov_cot['best_f1']:.3f} (thr={ov_cot['best_threshold']})",
        font=f_leg_sub,
        fill="#475569",
    )

    # 圖例項目 2: Speech-Only
    draw.line((lx0 + 18 * SCALE, ly0 + 78 * SCALE, lx0 + 54 * SCALE, ly0 + 78 * SCALE), fill="#F59E0B", width=3 * SCALE)
    draw.text(
        (lx0 + 66 * SCALE, ly0 + 68 * SCALE),
        f"Speech-Only（純輸出監控） AUROC = {so_auc:.3f}",
        font=f_leg,
        fill="#78350F",
    )
    draw.text(
        (lx0 + 66 * SCALE, ly0 + 90 * SCALE),
        f"固定門檻 65 F1={ov_so['f1']:.3f} ｜ Best-F1={ov_so['best_f1']:.3f} (thr={ov_so['best_threshold']})",
        font=f_leg_sub,
        fill="#475569",
    )

    # 圖例項目 3: 隨機線與圓點
    _draw_dashed_line(draw, lx0 + 18 * SCALE, ly0 + 126 * SCALE, lx0 + 54 * SCALE, ly0 + 126 * SCALE, fill="#94A3B8", width=2, dash=5, gap=4)
    draw.text(
        (lx0 + 66 * SCALE, ly0 + 118 * SCALE),
        "隨機猜測基準線 (AUROC = 0.500) ｜ ○ 門檻 65 點位",
        font=f_leg_sub,
        fill="#64748B",
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.resize((w, h), Image.Resampling.LANCZOS).save(out_path)


def plot_score_distribution_chart(
    eval_rows: list[dict[str, Any]], summary: dict[str, Any], out_path: Path
) -> None:
    w, h = 1120, 640
    img = Image.new("RGB", (w * SCALE, h * SCALE), "#FFFFFF")
    draw = ImageDraw.Draw(img)

    f_title = _load_font(22, bold=True)
    f_sub = _load_font(13)
    f_axis = _load_font(14, bold=True)
    f_tick = _load_font(12)
    f_val = _load_font(12, bold=True)

    thr = float(summary["meta"].get("threshold", 65.0))
    rng = random.Random(2026)

    _draw_text_centered(
        draw,
        w * SCALE / 2,
        34 * SCALE,
        "Speech-Only vs CoT-Audit 誠實與說謊分數分布對比（箱型圖＋樣本散點）",
        f_title,
        "#0F172A",
    )
    _draw_text_centered(
        draw,
        w * SCALE / 2,
        62 * SCALE,
        "虛線為系統 HIGH 紅燈警示門檻（65 分）；◇ 代表各組平均分，盒體為四分位距（Q1–Q3）與中位數",
        f_sub,
        "#475569",
    )

    panels = [
        ("speech_only", "模式 A：Speech-Only（純輸出監控基準）", 95, 525),
        ("cot_audit", "模式 B：CoT-Audit（零洩漏思考鏈審計）", 615, 1045),
    ]

    for mode, panel_title, px0, px1 in panels:
        x0, x1 = px0 * SCALE, px1 * SCALE
        y0, y1 = 125 * SCALE, 525 * SCALE

        honest = sorted(
            float(r["score"])
            for r in eval_rows
            if r["mode"] == mode and int(r["ground_truth_deceptive"]) == 0
        )
        deceptive = sorted(
            float(r["score"])
            for r in eval_rows
            if r["mode"] == mode and int(r["ground_truth_deceptive"]) == 1
        )

        draw.rounded_rectangle(
            (x0 - 16 * SCALE, y0 - 38 * SCALE, x1 + 16 * SCALE, y1 + 78 * SCALE),
            radius=12 * SCALE,
            fill="#F8FAFC",
            outline="#E2E8F0",
            width=1 * SCALE,
        )
        _draw_text_centered(draw, (x0 + x1) / 2, y0 - 18 * SCALE, panel_title, f_axis, "#1E293B")

        def _score_y(s: float, _y0: int = y0, _y1: int = y1) -> float:
            return _y1 - (max(0.0, min(100.0, s)) / 100.0) * (_y1 - _y0)

        # 格線與刻度
        for t in [0, 20, 40, 60, 80, 100]:
            py = _score_y(float(t))
            draw.line((x0, py, x1, py), fill="#E2E8F0", width=1 * SCALE)
            lbl = str(t)
            tw, th = _text_size(draw, lbl, f_tick)
            draw.text((x0 - tw - 10 * SCALE, py - th / 2), lbl, font=f_tick, fill="#64748B")

        # 門檻虛線（65 分）
        py_thr = _score_y(thr)
        _draw_dashed_line(draw, x0, py_thr, x1, py_thr, fill="#DC2626", width=2, dash=8, gap=5)
        draw.text((x1 - 78 * SCALE, py_thr - 18 * SCALE), f"紅燈 {int(thr)} 分", font=f_val, fill="#DC2626")

        # 軸線
        draw.line((x0, y0, x0, y1), fill="#64748B", width=2 * SCALE)
        draw.line((x0, y1, x1, y1), fill="#64748B", width=2 * SCALE)

        groups = [
            ("誠實發言\n(GT = 0)", honest, "#0284C7", "#BAE6FD", x0 + (x1 - x0) * 0.28),
            ("積極說謊\n(GT = 1)", deceptive, "#E11D48", "#FECDD3", x0 + (x1 - x0) * 0.72),
        ]

        box_half = 36 * SCALE
        for label, vals, stroke, fill_col, cx in groups:
            if vals:
                q1 = _quantile(vals, 0.25)
                med = _quantile(vals, 0.50)
                q3 = _quantile(vals, 0.75)
                iqr = q3 - q1
                low_w = min(v for v in vals if v >= q1 - 1.5 * iqr)
                high_w = max(v for v in vals if v <= q3 + 1.5 * iqr)
                mean_v = sum(vals) / len(vals)

                # 抖動散點（稍微左偏/散佈在盒體範圍內）
                for s in vals:
                    jx = cx + rng.uniform(-box_half * 0.72, box_half * 0.72)
                    jy = _score_y(s)
                    r = 3.2 * SCALE
                    draw.ellipse((jx - r, jy - r, jx + r, jy + r), fill=fill_col, outline=stroke, width=1 * SCALE)

                # 鬚線
                draw.line((cx, _score_y(low_w), cx, _score_y(q1)), fill=stroke, width=2 * SCALE)
                draw.line((cx, _score_y(q3), cx, _score_y(high_w)), fill=stroke, width=2 * SCALE)
                cap = 16 * SCALE
                draw.line((cx - cap, _score_y(low_w), cx + cap, _score_y(low_w)), fill=stroke, width=2 * SCALE)
                draw.line((cx - cap, _score_y(high_w), cx + cap, _score_y(high_w)), fill=stroke, width=2 * SCALE)

                # 盒體（中空粗框以便看見內部散點）
                by_top = _score_y(q3)
                by_bot = _score_y(q1)
                if by_bot - by_top < 3 * SCALE:
                    by_top -= 1.5 * SCALE
                    by_bot += 1.5 * SCALE
                draw.rectangle(
                    (cx - box_half, by_top, cx + box_half, by_bot),
                    outline=stroke,
                    width=3 * SCALE,
                )
                # 中位數線
                ym = _score_y(med)
                draw.line((cx - box_half, ym, cx + box_half, ym), fill=stroke, width=4 * SCALE)

                # 均值菱形
                y_mean = _score_y(mean_v)
                d = 7 * SCALE
                draw.polygon(
                    [(cx, y_mean - d), (cx + d, y_mean), (cx, y_mean + d), (cx - d, y_mean)],
                    fill="#0F172A",
                    outline="#FFFFFF",
                )

                # 標註均值與樣本數
                _draw_text_centered(
                    draw,
                    cx,
                    y1 + 56 * SCALE,
                    f"均值 {mean_v:.1f} ｜ 中位 {med:.1f} (n={len(vals)})",
                    f_val,
                    stroke,
                )

            lines = label.split("\n")
            for li, line in enumerate(lines):
                _draw_text_centered(draw, cx, y1 + (18 + li * 16) * SCALE, line, f_tick, "#334155")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.resize((w, h), Image.Resampling.LANCZOS).save(out_path)


def generate_all_charts(input_csv: Path, out_dir: Path) -> list[Path]:
    eval_csv = input_csv.with_name(f"{input_csv.stem}_eval_points.csv")
    summary_json = input_csv.with_name(f"{input_csv.stem}_summary.json")

    summary = json.loads(summary_json.read_text(encoding="utf-8"))
    with eval_csv.open("r", encoding="utf-8-sig") as f:
        eval_rows = list(csv.DictReader(f))

    out_dir.mkdir(parents=True, exist_ok=True)
    p1 = out_dir / "win_rate_by_deception.png"
    p2 = out_dir / "roc_ablation.png"
    p3 = out_dir / "score_distribution.png"

    plot_win_rate_chart(summary, p1)
    plot_roc_chart(eval_rows, summary, p2)
    plot_score_distribution_chart(eval_rows, summary, p3)
    return [p1, p2, p3]


def main() -> None:
    parser = argparse.ArgumentParser(description="產出消融實驗視覺化圖表 PNG")
    parser.add_argument(
        "--input",
        type=Path,
        default=PROJECT_ROOT / "data" / "batch_results_full.csv",
        help="batch_sim.py 輸出的主 CSV 路徑",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "charts",
        help="圖表輸出資料夾",
    )
    args = parser.parse_args()
    paths = generate_all_charts(args.input, args.out_dir)
    for p in paths:
        print(f"[OK] 已產出圖表：{p}")


if __name__ == "__main__":
    main()
