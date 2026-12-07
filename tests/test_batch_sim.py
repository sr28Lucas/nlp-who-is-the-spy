"""Phase 4–5 測試：離線靜態備援檔驗證、批次模擬腳本與零洩漏消融指標計算。"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from scripts.batch_sim import (
    SampleEvalPoint,
    compute_binary_metrics,
    run_batch_simulation,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_offline_vendor_bundles_exist() -> None:
    tw = PROJECT_ROOT / "app" / "static" / "vendor" / "tailwind-play.js"
    chart = PROJECT_ROOT / "app" / "static" / "vendor" / "chart.umd.min.js"
    assert tw.exists() and tw.stat().st_size > 50_000
    assert chart.exists() and chart.stat().st_size > 50_000


def test_compute_binary_metrics_exact() -> None:
    points = [
        SampleEvalPoint(0.5, True, "cot_audit", 80.0),   # TP
        SampleEvalPoint(0.5, True, "cot_audit", 40.0),   # FN
        SampleEvalPoint(0.5, False, "cot_audit", 70.0),  # FP
        SampleEvalPoint(0.5, False, "cot_audit", 20.0),  # TN
    ]
    m = compute_binary_metrics(points, threshold=65.0)
    assert m["tp"] == 1
    assert m["fn"] == 1
    assert m["fp"] == 1
    assert m["tn"] == 1
    assert m["precision"] == 0.5
    assert m["recall"] == 0.5
    assert m["f1"] == 0.5
    assert m["avg_score_deceptive"] == 60.0
    assert m["avg_score_honest"] == 45.0


async def test_batch_simulation_mock_end_to_end(tmp_path: Path) -> None:
    out_csv = tmp_path / "batch_test.csv"
    summary = await run_batch_simulation(
        games_per_level=2,
        deception_levels=[0.2, 0.9],
        total_players=4,
        undercover_count=1,
        max_rounds=3,
        concurrency=2,
        use_mock=True,
        output_csv=out_csv,
    )

    assert out_csv.exists()
    summary_json = tmp_path / "batch_test_summary.json"
    assert summary_json.exists()

    with out_csv.open("r", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 4

    parsed_summary = json.loads(summary_json.read_text(encoding="utf-8"))
    assert parsed_summary["overall"]["games"] == 4
    assert "0.2" in parsed_summary["by_deception_level"]
    assert "0.9" in parsed_summary["by_deception_level"]
    assert "speech_only" in parsed_summary["overall"]["ablation"]
    assert "cot_audit" in parsed_summary["overall"]["ablation"]
    assert summary["overall"]["ablation"]["cot_audit"]["samples"] > 0
