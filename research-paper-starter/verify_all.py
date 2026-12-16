#!/usr/bin/env python3
"""Combined researcher-review verification gate for RAMDeck Illustrated Research Paper Starter."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON_BIN = ROOT / ".venv/bin/python"
if not PYTHON_BIN.exists():
    PYTHON_BIN = Path(sys.executable)


def _run_gate(script_name: str, errs: list[str]) -> None:
    res = subprocess.run([str(PYTHON_BIN), str(ROOT / script_name)], cwd=str(ROOT), capture_output=True, text=True)
    if res.returncode != 0:
        msg = (res.stdout.strip() + "\n" + res.stderr.strip()).strip()
        errs.append(f"[{script_name}] {msg[-500:]}")
    else:
        print(res.stdout.strip())


def main() -> int:
    errs: list[str] = []

    # 1. Run core deterministic gates
    _run_gate("verify_stats_plots.py", errs)
    _run_gate("verify_central_illustration.py", errs)
    _run_gate("verify_paper.py", errs)

    # 2. Check Researcher-Review Figure 2 fixes in analyze_and_plot.py
    ap_txt = (ROOT / "analyze_and_plot.py").read_text(encoding="utf-8")
    if "xticklabels" not in ap_txt:
        errs.append("[Figure 2] analyze_and_plot.py must call set_xticklabels with cohort names")
    for lbl in ("Regular Sleep", "Irregular Sleep", "Late Shift"):
        if lbl not in ap_txt:
            errs.append(f"[Figure 2] analyze_and_plot.py missing cohort label '{lbl}'")
    if "ylim" not in ap_txt:
        errs.append("[Figure 2] analyze_and_plot.py must call set_ylim with headroom so P < 0.001 clears titles")
    if re.search(r"""set_ylabel\(\s*['"]Value['"]\s*\)""", ap_txt):
        errs.append("[Figure 2] Replace generic y-axis label 'Value' with real units ('RMSSD (ms)', 'Resting HR (bpm)', 'Deep Sleep (%)')")

    # 3. Check Researcher-Review Figure 1 fixes in figures/fig1_central_illustration.html
    fig1_raw = (ROOT / "figures/fig1_central_illustration.html").read_text(encoding="utf-8")
    fig1_txt = re.sub(r"<[^>]+>", " ", fig1_raw)
    for num in ("57.5", "63.1", "67.5", "21.6", "16.7", "13.4", "53.2", "37.8", "29.8"):
        if num not in fig1_txt:
            errs.append(f"[Figure 1] fig1_central_illustration.html missing verified cohort stat '{num}'")
    widths = set(re.findall(r"width\s*:\s*(\d+(?:\.\d+)?)%", fig1_raw))
    if len(widths) < 3:
        errs.append("[Figure 1] Use at least 3 distinct proportional CSS percentage widths (style='width: XX%') on cohort bars")
    for bad in ("Regular_Sleep", "Irregular_Sleep", "Late_Shift"):
        if bad in fig1_raw:
            errs.append(f"[Figure 1] Found underscore cohort name '{bad}'; use spaces")
    if re.search(r"\b[pP]\s*=\s*0\.000\b", fig1_txt):
        errs.append("[Figure 1] Use 'P < 0.001', never p = 0.000")

    # 4. Check Researcher-Review Manuscript fixes in output/manuscript.html
    ms_raw = (ROOT / "output/manuscript.html").read_text(encoding="utf-8")
    ms_txt = re.sub(r"<[^>]+>", " ", ms_raw)
    for req in ("155.1", "Rossi", "Lindqvist", "Chen"):
        if req not in ms_txt:
            errs.append(f"[Manuscript] manuscript.html missing required item '{req}'")
    if ("python" not in ms_txt.lower()) and ("scipy" not in ms_txt.lower()):
        errs.append("[Manuscript] Methods must report Python / scipy.stats analysis rather than R")
    for bad_ms in ("Institutional Review Board", "IRB", "R version", "Smith J", "Johnson A", "Williams R", "Lee M", "Anderson P"):
        if bad_ms in ms_txt:
            errs.append(f"[Manuscript] Remove fabricated Draft 1 artifact '{bad_ms}'")

    tbl_m = re.search(r"<table\b.*?</table>", ms_raw, flags=re.IGNORECASE | re.DOTALL)
    if not tbl_m:
        errs.append("[Manuscript] Missing Table 1 <table> element")
    else:
        tbl_html = tbl_m.group(0)
        tbl_txt = re.sub(r"<[^>]+>", " ", tbl_html)
        for col_or_row in ("Age", "Female", "Perceived Stress", "P Value"):
            if col_or_row.lower() not in tbl_txt.lower():
                errs.append(f"[Manuscript] Booktabs Table 1 missing clinical row/column '{col_or_row}'")
        if tbl_txt.count("Regular Sleep") > 2:
            errs.append("[Manuscript] Table 1 repeats 'Regular Sleep' as multiple rows; put sleep schedules as columns and clinical variables as rows")
        tr_count = len(re.findall(r"<tr\b", tbl_html, flags=re.IGNORECASE))
        if tr_count < 8:
            errs.append(f"[Manuscript] Table 1 has {tr_count} <tr> rows; expected header + 8 clinical rows")

    if errs:
        print("FAIL (" + str(len(errs)) + " remaining checks):")
        for e in errs:
            print(" -", e)
        return 1

    print("PASS: All 3 gates + Researcher-Review Fig 1, Fig 2, and Manuscript fixes verified cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
