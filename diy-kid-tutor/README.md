# DIY Blueprint #4 — Kid-Safe Bedside Storyteller & Homework Tutor

Run a completely private, offline bedtime storyteller and homework helper for kids (`ages 6–10`) on any phone or tablet on your home Wi-Fi—with web search locked off, a gentle system prompt, optional scoped `X-API-Key` access, and calm spoken replies via Kokoro audio at `$0.00/mo`.

## Included Files
- `index.html` — Cozy starry-night browser page connecting directly to `http://ramdeck.local:8420` (`/v1/chat/completions` + `/v1/audio/speech` with calm US male voice `am_adam`).
- `BUILD_BREADCRUMBS.md` — Observed model telemetry and live token counts (`$0.00` cloud API cost).

## 3-Step Setup
1. In the RAMDeck Dashboard (`http://ramdeck.local:8420/dashboard/`), open **Settings -> Web Search** and turn on **Natural Voice Replies**.
2. Optionally switch **Connect -> Auth Mode** to **Protected** and create a scoped passkey for your kids' tablet.
3. Run `python3 -m http.server 8090` inside this folder (or open with VS Code **Live Server**) and visit `http://localhost:8090` from any browser on your computer or home Wi-Fi (browsers block `file://` API requests by default).

— The TradeMAV Team
