#!/usr/bin/env python3
"""Deterministic verification gate for the RAMDeck Illustrated Research Paper Starter."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON_BIN = ROOT / ".venv/bin/python"
if not PYTHON_BIN.exists():
    PYTHON_BIN = Path(sys.executable)

ANALYZE_SCRIPT = ROOT / "analyze_and_plot.py"
STATS_JSON = ROOT / "output/stats_summary.json"
FIG1 = ROOT / "figures/fig1_central_illustration.png"
FIG2 = ROOT / "figures/fig2_group_hrv.png"
FIG3 = ROOT / "figures/fig3_regularity_correlation.png"
MANUSCRIPT = ROOT / "output/manuscript.html"


def main() -> int:
    if not ANALYZE_SCRIPT.exists():
        print("FAIL: analyze_and_plot.py does not exist yet.")
        return 1

    # Install missing packages if needed
    try:
        import pandas as pd
        import numpy as np
        from scipy import stats
        import matplotlib.pyplot as plt
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pandas", "numpy", "scipy", "matplotlib"])

    res = subprocess.run(
        [str(PYTHON_BIN), str(ANALYZE_SCRIPT)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if res.returncode != 0:
        print(f"FAIL: analyze_and_plot.py exited {res.returncode}")
        print(res.stdout[-800:])
        print(res.stderr[-800:])
        return 1

    for path, min_bytes, label in [
        (STATS_JSON, 300, "output/stats_summary.json"),
        (FIG1, 30_000, "figures/fig1_central_illustration.png"),
        (FIG2, 30_000, "figures/fig2_group_hrv.png"),
        (FIG3, 30_000, "figures/fig3_regularity_correlation.png"),
        (MANUSCRIPT, 10_000, "output/manuscript.html"),
    ]:
        if not path.exists():
            print(f"FAIL: missing required artifact {label}")
            return 1
        size = path.stat().st_size
        if size < min_bytes:
            print(f"FAIL: {label} is too small ({size} bytes < {min_bytes})")
            return 1
        if path.suffix.lower() == ".png":
            hdr = path.read_bytes()[:8]
            if hdr != b"\x89PNG\r\n\x1a\n":
                print(f"FAIL: {label} is not a valid PNG image")
                return 1

    stats_data = json.loads(STATS_JSON.read_text(encoding="utf-8"))
    total_n = (
        stats_data.get("total_n")
        or stats_data.get("n_participants")
        or stats_data.get("n_total")
        or stats_data.get("n")
    )
    if int(total_n or 0) != 180:
        print(f"FAIL: stats_summary.json total_n={total_n}, expected 180")
        return 1

    html_raw = MANUSCRIPT.read_text(encoding="utf-8")
    html_text = re.sub(r"<[^>]+>", " ", html_raw)
    html_lower = html_text.lower()

    for required in ("key points", "abstract", "introduction", "methods", "results", "discussion", "limitations", "references", "table 1"):
        if required not in html_lower:
            print(f"FAIL: manuscript.html missing required section/element '{required}'")
            return 1

    if "fig1_graphical_abstract.png" in html_raw:
        print("FAIL: manuscript.html still references legacy fig1_graphical_abstract.png; must embed fig1_central_illustration.png")
        return 1

    for img_ref in ("fig1_central_illustration.png", "fig2_group_hrv.png", "fig3_regularity_correlation.png"):
        if img_ref not in html_raw:
            print(f"FAIL: manuscript.html does not embed '{img_ref}'")
            return 1

    for metric_tok in ("180", "155.1", "0.77"):
        if metric_tok not in html_text:
            print(f"FAIL: manuscript.html missing expected statistical metric '{metric_tok}'")
            return 1

    if re.search(r"\b[pP]\s*=\s*0\.000\b", html_text):
        print("FAIL: manuscript.html contains 'p = 0.000'; use 'P < 0.001'")
        return 1

    tr_count = len(re.findall(r"<tr\b", html_raw, flags=re.IGNORECASE))
    if tr_count < 7:
        print(f"FAIL: Table 1 only has {tr_count} rows; expected header + >= 6 baseline/outcome variables")
        return 1

    print("PASS: analyze_and_plot.py, stats_summary.json (N=180), Fig 1-3 PNGs, and JACC/JAMA IMRaD manuscript.html verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
