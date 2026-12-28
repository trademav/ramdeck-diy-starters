# RAMDeck Private Home AI DIY Starters

Free, inspectable plain-text starter blueprints designed to run against your local [RAMDeck Hardware Hub](https://ramdeck.com/diy/) at `http://ramdeck.local:8420` with zero cloud subscriptions, zero per-token bills, and zero unsigned executables.

## Included Starter Kits

| Blueprint | Folder | What It Does | How Non-Technical & DIY Users Run It |
| :--- | :--- | :--- | :--- |
| **#1 — Voice Stand & Home Assistant Webhook** | [`diy-voice-stand/`](./diy-voice-stand/) | Push-to-talk local Whisper + Chat + Web Search + built-in local voice + LAN Home Assistant trigger in one static HTML file | Built-in at `/dashboard/voice/` on your Hub, or serve via VS Code **Live Server** / `python3 -m http.server 8080` -> `http://localhost:8080` |
| **#4 — Kid-Safe Bedside Storyteller & Tutor** | [`diy-kid-tutor/`](./diy-kid-tutor/) | Ages 6–10 bedtime stories + science homework help with `use_web: false`, gentle system lock, optional `X-API-Key`, and built-in local male voice (`am_adam`) | Serve via VS Code **Live Server** or `python3 -m http.server 8090` -> `http://localhost:8090` |
| **#5 — Family House Manual & Appliance Q&A** | [`diy-house-manual/`](./diy-house-manual/) | 3 ready household PDFs (furnace manual, breaker schedule, warranties) + PDF generator | **100% built into your Hub Dashboard** (`Knowledge` -> upload PDFs -> `Chat` + `Speak`), zero extra code needed |
| **#6 — Household Receipt & Warranty Tracker** | [`diy-receipt-tracker/`](./diy-receipt-tracker/) | Extracts vendor, warranty dates, tax deductibility, live Canvas spending chart, and CSV export completely offline | Build or remix inside Dashboard **Auto-Build** / VS Code, or serve via `python3 -m http.server 8090` -> `http://localhost:8090` |
| **#7 — Illustrated Research Paper Starter** | [`research-paper-starter/`](./research-paper-starter/) | Private biomedical cohort CSV, 3 reference PDFs, Python stats/figure verifier, and HTML-to-PDF manuscript workflow | Connect folder in **Auto-Build** or VS Code (`pip install pandas scipy matplotlib`) with zero cloud data uploads |
| **#8 — Offline MIDI & Beat Composer** | [`midi-music-composer/`](./midi-music-composer/) | Composes multi-track Format 1 MIDI stems + stereo `.wav` locally (`FluidR3_GM.sf2` installed locally by you, tiny sample `.mid` stems included) | Connect folder in **Auto-Build** or VS Code, or open `.mid` stems in GarageBand / Logic Pro / FL Studio |
| **#9 — Fake Internet Bot Simulator** | [`diy-dead-internet/`](./diy-dead-internet/) | Feeds one calm local sentence to 7 offline AI personas + built-in local voices that spiral into a fake comment war until bots accuse other bots | `python3 dead_internet_server.py --hub http://ramdeck.local:8420 --port 8766` -> `http://127.0.0.1:8766` |
| **#10 — Private Voice Note & Bill Fact-Checker** | [`diy-memory-vault/`](./diy-memory-vault/) | Cross-checks months of local markdown notes, medical logs, and invoices offline to flag contradictions, overcharges, and forgotten trials | `python3 vault_server.py --hub http://ramdeck.local:8420 --port 8769` -> `http://127.0.0.1:8769` |
| **#11 — Teach a Tiny AI Your Private Rules** | [`diy-ai-replacement/`](./diy-ai-replacement/) | Large Hub model generates training examples from private rules and updates a tiny `0.5B` student model locally in 25s (`Apple Silicon Mac + Hub`) | `python3 distill_server.py --hub http://ramdeck.local:8420 --port 8767` -> `http://127.0.0.1:8767` |
| **#12 — 5 Offline AI Jurors (Catch the Bribed Liar)** | [`diy-ai-council/`](./diy-ai-council/) | 5 offline AI personas with hidden private thoughts and 5 built-in local voices try to catch 1 secretly bribed juror across 15 rounds | `python3 council_server.py --hub http://ramdeck.local:8420 --port 8765` -> `http://127.0.0.1:8765` |
| **#13 — Zero-Internet Emergency Field Guide** | [`diy-blackout-bunker/`](./diy-blackout-bunker/) | Airplane-mode emergency field guide that verifies answers strictly against local markdown manuals and speaks step-by-step instructions aloud | `python3 bunker_server.py --hub http://ramdeck.local:8420 --port 8768` -> `http://127.0.0.1:8768` |
| **#14 — Private AI Deal, RAM, Stock & News Scout** | [`diy-private-scout/`](./diy-private-scout/) | Screens RSS, Atom (including live SEC EDGAR 8-K filings), JSON feeds, and public webpages against plain-English rules and private notes at `$0/mo` with optional ntfy/Discord/Telegram/desktop alerts | `python3 scout_server.py --hub http://ramdeck.local:8420 --port 8787` -> `http://127.0.0.1:8787` |
| **#15 — Private Tax Prep Vault (Customizable Add-on)** | [`diy-tax-prep-vault/`](./diy-tax-prep-vault/) | Organize W-2s, 1099s and receipts, model federal estimate scenarios with exact browser math, draft CPA questions and export a filing-prep packet privately (`$0/mo`, planning only — not tax or legal advice) | Hub **Add-ons** tab or `python3 -m http.server 8090` -> `http://localhost:8090` |
| **#16 — Private Home Watch (LAN Cameras & Clips)** | [`diy-private-watch/`](./diy-private-watch/) | Monitors RTSP IP cameras, HTTP snapshot cams, USB webcams or saved MP4/MOV clips locally with plain-English rules, Ask Your Cameras Q&A, Knowledge Vault save and optional Discord/ntfy/Slack/Telegram alerts at `$0/mo` | `python3 watch_server.py --host 0.0.0.0 --port 8768 --hub http://ramdeck.local:8420` -> `http://127.0.0.1:8768` |

## Standalone Playable 3D Game Repo
- Looking for **Vice Drift 86**, the full 3D Three.js browser game iterated locally across `593` Auto-Build steps at `$0` API cost? Explore & play live at **[github.com/trademav/vice-drift-86](https://github.com/trademav/vice-drift-86)**.

## Signed Apps & Official Downloads
- Looking for code-signed desktop/mobile installers or the official VS Code Marketplace extension? Grab them exclusively from **[ramdeck.com/downloads/](https://ramdeck.com/downloads/)** (this repo stays 100% pure inspectable text, small stems/PDFs, and HTML/Python starters).
- More guides & 5-minute Hub setup: **[ramdeck.com/diy/](https://ramdeck.com/diy/)** · **[ramdeck.com/start/](https://ramdeck.com/start/)**

— The TradeMAV Team
