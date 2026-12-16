# DIY Blueprint #6 — Private Household Receipt & Warranty Tracker

Build a private single-file household receipt, warranty, and home-office expense tracker using RAMDeck **Auto-Build** (or the VS Code extension) and run every extraction locally over `/v1/chat/completions`—with zero cloud receipts uploads and `$0.00` monthly fees.

## Included Files
- `index.html` — Single-file browser app (`http://ramdeck.local:8420`) with one-click sample receipts, local JSON extraction, live category spending bar chart, active warranty tracker, token counter, and one-click CSV export.
- `BUILD_BREADCRUMBS.md` — Observed model, cluster telemetry, generation tokens, and live receipt extraction token log (`$0.00` API cost).

## 3-Step Quickstart
1. Ensure a coding model (such as `Qwen3-Coder-30B-A3B-Instruct-Q4_K_M`) is active on your RAMDeck Hub (`http://ramdeck.local:8420/dashboard/`).
2. Run `python3 -m http.server 8090` inside this folder (or open with VS Code **Live Server**) and visit `http://localhost:8090` in Chrome, Safari, or Firefox (browsers block `file://` API requests by default).
3. Click **Sample 1: Hardware Store Receipt** or paste your own invoice, click **Extract Locally**, and export `household_receipts.csv` anytime.

— The TradeMAV Team
