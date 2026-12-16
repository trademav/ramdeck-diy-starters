#!/usr/bin/env python3
"""Verify that Auto-Build Step 3A generated analyze_and_plot.py, output/stats_summary.json,
figures/fig2_group_hrv.png, and figures/fig3_regularity_correlation.png cleanly."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent


def _check_png(path: Path, min_bytes: int = 30_000, min_width: int = 1400) -> None:
    assert path.exists(), f"Missing image: {path}"
    sz = path.stat().st_size
    assert sz >= min_bytes, f"Image too small ({sz} < {min_bytes}): {path}"
    assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", f"Not a valid PNG: {path}"
    with Image.open(path) as im:
        w, h = im.size
        assert w >= min_width, f"{path.name} width {w}px < {min_width}px"


def main() -> int:
    script = ROOT / "analyze_and_plot.py"
    assert script.exists(), f"Missing {script}"
    script_txt = script.read_text(encoding="utf-8")
    assert not re.search(r'["\'][pP]\s*=\s*0\.000', script_txt), "Do not hardcode p = 0.000; format as P < 0.001"
    assert "replace(" in script_txt or "Regular Sleep" in script_txt, "Display clean group labels without raw underscores"

    subprocess.run([sys.executable, str(script)], cwd=str(ROOT), check=True)

    summary_path = ROOT / "output/stats_summary.json"
    assert summary_path.exists(), f"Missing {summary_path}"
    raw_summary = summary_path.read_text(encoding="utf-8")
    data = json.loads(raw_summary)
    assert "180" in raw_summary, f"Expected N=180 cohort stats in {summary_path}"
    low_sum = raw_summary.lower()
    assert any(k in low_sum for k in ("anova", "pearson", "f_stat", "p_value", "rmssd")), (
        f"Expected ANOVA / Pearson metrics in {summary_path}"
    )
    for var_tok in ("age", "sleep_hours", "sleep_regularity_index", "rmssd_ms", "resting_hr_bpm", "deep_sleep_pct", "perceived_stress_score"):
        assert var_tok in low_sum, f"Missing cohort variable '{var_tok}' in stats_summary.json"

    _check_png(ROOT / "figures/fig2_group_hrv.png", min_bytes=30_000, min_width=1400)
    _check_png(ROOT / "figures/fig3_regularity_correlation.png", min_bytes=30_000, min_width=1400)

    print("PASS: stats_summary.json, Fig 2 (3-panel HRV), and Fig 3 (SRI regression) verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
