# RAMDeck Illustrated Research Paper Starter (Private Biomedical Cohort)

Reproduce the full local research workflow shown in our video demo on your own **RAMDeck Hardware Hub** with zero cloud AI uploads and `$0/month` recurring fees (`research-paper-starter/`):

### Prerequisites
- Python 3 (`python3 -m venv .venv && source .venv/bin/activate && pip install pandas scipy matplotlib`)
- Google Chrome or Chromium for printing illustrated PDFs

### 5-Step Workflow

1. **Step 1 — Index Private Reference PDFs (`Dashboard -> Knowledge`):** Upload the 3 PDFs in `references/` into RAMDeck's private Knowledge Vault.
2. **Step 2 — Synthesize PDFs + Live Literature (`Dashboard -> Chat`):** Turn **both Knowledge and Web Search ON** in RAMDeck Chat to combine your uploaded PDFs with live internet citations, and save the synthesis to `notes/literature_brief.md`.
3. **Step 3 — Compute Real Stats, Plots & IMRaD Manuscript (`Dashboard -> Auto-Build Workshop` or VS Code Extension):** Connect this folder (`research-paper-starter/`), enter `verify_command` = `.venv/bin/python verify_paper.py`, and let RAMDeck build `analyze_and_plot.py`, generate 300-DPI matplotlib charts (`figures/fig2_group_hrv.png`, `figures/fig3_regularity_correlation.png`), and draft `output/manuscript.html` grounded strictly in computed stats (`output/stats_summary.json`).
4. **Step 4 — Local Editorial Graphical Abstract (`Dashboard -> Studio (Beta)`):** Unload the text model cleanly and render `figures/fig1_graphical_abstract.png` locally on your GPU node.
5. **Step 5 — Print Journal PDF (`output/manuscript.pdf`):** Open `output/manuscript.html` in any browser and print/save cleanly as PDF.

— The TradeMAV Team
