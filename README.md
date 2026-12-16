# RAMDeck Private Home AI DIY Starters

Free, inspectable plain-text starter blueprints designed to run against your local [RAMDeck Hardware Hub](https://ramdeck.com/diy/) at `http://ramdeck.local:8420` with zero cloud subscriptions, zero per-token bills, and zero unsigned executables.

## Included Starter Kits

| Blueprint | Folder | What It Does | How Non-Technical & DIY Users Run It |
| :--- | :--- | :--- | :--- |
| **#1 — Voice Stand & Home Assistant Webhook** | [`diy-voice-stand/`](./diy-voice-stand/) | Push-to-talk local Whisper + Chat + Web Search + Kokoro voice + LAN Home Assistant trigger in one static HTML file | Built-in at `/dashboard/voice/` on your Hub, or serve via VS Code **Live Server** / `python3 -m http.server 8080` -> `http://localhost:8080` |
| **#4 — Kid-Safe Bedside Storyteller & Tutor** | [`diy-kid-tutor/`](./diy-kid-tutor/) | Ages 6–10 bedtime stories + science homework help with `use_web: false`, gentle system lock, optional `X-API-Key`, and local male Kokoro audio (`am_adam`) | Serve via VS Code **Live Server** or `python3 -m http.server 8090` -> `http://localhost:8090` |
| **#5 — Family House Manual & Appliance Q&A** | [`diy-house-manual/`](./diy-house-manual/) | 3 ready household PDFs (furnace manual, breaker schedule, warranties) + PDF generator | **100% built into your Hub Dashboard** (`Knowledge` -> upload PDFs -> `Chat` + `Speak`), zero extra code needed |
| **#6 — Household Receipt & Warranty Tracker** | [`diy-receipt-tracker/`](./diy-receipt-tracker/) | Extracts vendor, warranty dates, tax deductibility, live Canvas spending chart, and CSV export completely offline | Build or remix inside Dashboard **Auto-Build** / VS Code, or serve via `python3 -m http.server 8090` -> `http://localhost:8090` |
| **#7 — Illustrated Research Paper Starter** | [`research-paper-starter/`](./research-paper-starter/) | Private biomedical cohort CSV, 3 reference PDFs, Python stats/figure verifier, and HTML-to-PDF manuscript workflow | Connect folder in **Auto-Build** or VS Code (`pip install pandas scipy matplotlib`) with zero cloud data uploads |
| **#8 — Offline MIDI & Beat Composer** | [`midi-music-composer/`](./midi-music-composer/) | Composes multi-track Format 1 MIDI stems + stereo `.wav` locally (`FluidR3_GM.sf2` installed locally by you, tiny sample `.mid` stems included) | Connect folder in **Auto-Build** or VS Code, or open `.mid` stems in GarageBand / Logic Pro / FL Studio |

## Standalone Playable 3D Game Repo
- Looking for **Vice Drift 86**, the full 3D Three.js browser game iterated locally across `593` Auto-Build steps at `$0` API cost? Explore & play live at **[github.com/trademav/vice-drift-86](https://github.com/trademav/vice-drift-86)**.

## Signed Apps & Official Downloads
- Looking for code-signed desktop/mobile installers or the official VS Code Marketplace extension? Grab them exclusively from **[ramdeck.com/downloads/](https://ramdeck.com/downloads/)** (this repo stays 100% pure inspectable text, small stems/PDFs, and HTML/Python starters).
- More guides & 5-minute Hub setup: **[ramdeck.com/diy/](https://ramdeck.com/diy/)** · **[ramdeck.com/start/](https://ramdeck.com/start/)**

— The TradeMAV Team
