# RAMDeck Living Encyclopedia (Pure Frontend DIY Starter)

Turn your home **RAMDeck Hardware Hub** into a model-independent, self-updating **Living Encyclopedia** on any subject — from **Cardiac Amyloidosis** to **Solid-State Batteries** — in one plain HTML file with zero Python backend and zero Hub changes.

## Why It Matters

Models come and go. Home computers upgrade and retire. This starter stores compacted chapters and verified citations permanently inside your Hub's **Knowledge Vault** so swapping from one open-source model to another keeps **100% of your accumulated expertise and citations intact**.

## Quickstart (60 Seconds)

```bash
cd diy-living-encyclopedia
python3 -m http.server 8778
```

Open `http://localhost:8778` in your browser, confirm your Hub URL (default `http://ramdeck.local:8420`) and click **Build Living Expert**.

## What It Connects To

- **Open Primary Research APIs (direct browser CORS, zero keys needed):**
  - PubMed E-utilities (`esearch.fcgi` + `efetch.fcgi`)
  - ClinicalTrials.gov API v2 (`/api/v2/studies`)
  - Wikipedia REST & Search API (`origin=*`)
  - CrossRef Works API (`/works`)
- **Existing RAMDeck Hub Endpoints (zero backend modifications):**
  - `GET /api/v1/cluster/status` (tracks active model to prove Model-Swap Survival)
  - `GET /api/v1/kb/status` & `POST /api/v1/kb/note` (persists compacted chapters + delta updates)
  - `POST /v1/chat/completions` (compacts evidence & answers grounded questions)
  - `POST /v1/audio/speech` (reads answers aloud with built-in local voice)

## Features

1. **4-Stage Build From Scratch:** Fetch live primary sources -> extract citations -> compact 4 structured chapters (`Foundations`, `Diagnostics`, `Trials`, `Latest & Debates`) -> save permanently to your Hub Knowledge Vault.
2. **Delta Self-Update (`Check for New Research`):** Scans newest publications, filters strictly to unseen `PMID` / `NCT` citations, compacts only the delta, appends a timestamped `Delta Log` entry and syncs to the Vault.
3. **Model-Swap Survival Banner:** Detects whenever your Hub switches to a different model family and proves every chapter, citation and Q&A answer remains intact.
4. **Export Anywhere:** One-click `Export MD` or `Export JSON` keeps your encyclopedia portable forever.

— The TradeMAV Team
