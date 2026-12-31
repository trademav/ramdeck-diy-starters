# RAMDeck Living Encyclopedia (Pure Frontend DIY Starter)

Turn your home **RAMDeck Hardware Hub** into a model-independent, self-updating **Living Encyclopedia** on any subject you care about — engineering, art, science, medicine or your own public open feeds — in one plain HTML file with zero Python backend and zero Hub changes.

## Why It Matters

Models come and go. Home computers upgrade and retire. This starter stores compacted chapters and verified citations permanently inside your Hub's **Knowledge Vault** so swapping from one open-source model to another keeps **100% of your accumulated expertise and citations intact**.

Once synced to your Hub Vault, you can ask your living expert **anytime, anywhere** from the **RAMDeck mobile app** or **RAMDeck Dashboard over Tailscale** — and share private access with your team or family.

## Quickstart (60 Seconds)

```bash
cd diy-living-encyclopedia
python3 -m http.server 8778
```

Open `http://localhost:8778` in your browser, confirm your Hub URL (default `http://ramdeck.local:8420`), pick a field preset (or type any subject you care about) and click **Build Living Expert**.

## Built-In Open Primary Streams (Zero Keys Needed)

- **Any Topic:** OpenAlex, Wikipedia, CrossRef
- **Engineering & Tech:** OpenAlex, GitHub Repositories, Wikipedia, CrossRef
- **Medicine & Bio:** PubMed E-utilities, ClinicalTrials.gov v2, Wikipedia
- **Art & Humanities:** Art Institute of Chicago Open Access, Open Library, Wikipedia, OpenAlex
- **Your Own Public Sources:** Add, test and save custom public HTTPS APIs or CORS-enabled RSS/Atom feeds directly inside the **Custom Sources** tab (use `{query}` in the URL to make it searchable for any topic).

## Existing RAMDeck Hub Endpoints (Zero Backend Changes)

- `GET /api/v1/cluster/status` (tracks active model to verify Model-Swap Survival)
- `GET /api/v1/kb/status` & `POST /api/v1/kb/note` (persists compacted chapters + delta updates)
- `POST /v1/chat/completions` (compacts evidence & answers grounded questions)
- `POST /v1/audio/speech` (reads answers aloud with built-in local voice)

## Features

1. **Multi-Domain Presets (Fully Customizable):** Sample topics for Any Topic, Engineering & Tech, Medicine & Bio and Art & Humanities automatically adapt sources, chapter headings and starter questions. Type any topic you want.
2. **Custom Sources Tab with Live Tester:** Paste any official public HTTPS API or CORS-enabled RSS/Atom feed, click **Test Source** to confirm it is usable and searchable, then save it for automatic inclusion in future builds and delta checks.
3. **4-Stage Build From Scratch:** Fetch live primary sources -> extract citations -> compact 4 structured chapters -> save permanently to your Hub Knowledge Vault.
4. **Delta Self-Update (`Check for New Research`):** Scans enabled sources for unseen publications, compacts only the delta, appends a timestamped `Delta Log` entry and syncs to the Vault.
5. **Model-Swap Survival Banner:** Detects whenever your Hub switches to a different model family and proves every chapter, citation and Q&A answer remains intact.
6. **Ask Anywhere & Team Access:** Query synced Vault chapters from the RAMDeck mobile app or Dashboard over Tailscale, or grant private access to your team or family.
7. **Export Anywhere:** One-click `Export MD` or `Export JSON` keeps your encyclopedia portable forever.

— The TradeMAV Team
