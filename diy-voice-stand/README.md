# Build Your Own Private Voice Assistant on RAMDeck (`~200` Lines, Zero Cloud)

> **Want to see how simple it is to build hardware-like smart-home experiences on RAMDeck?**
> This starter is **one static HTML file** with **zero build tools, zero npm packages, and zero API bills** — talking straight to your local RAMDeck Hub over your home network.

If you just want hands-free wake words (`"Hey Jarvis"` or `"Hey RAMDeck"`) out of the box, open `/dashboard/voice/` directly on your Hub. If you love tinkering, this starter gives you the raw 3-endpoint blueprint you can fork in an afternoon.

---

## 60-Second Quickstart

Run a tiny local static web server on any laptop, Mac, PC, or Raspberry Pi in your home (browsers allow microphone access automatically on `http://localhost`):

```bash
cd examples/diy-voice-stand
python3 -m http.server 8080
```

Then open **`http://localhost:8080`** in Chrome, Safari, or Edge (or use VS Code **Live Server** — browsers block `file://` API requests by default), enter your Hub URL (default `http://ramdeck.local:8420`), and start talking or typing.

> **Note:** Make sure a model is loaded in your RAMDeck Dashboard, and toggle on **Voice Input** + **Natural Voice Replies** in **Settings → Web Search** when you want spoken speech-to-text and voice replies.

---

## How It Works (3 Standard Local Endpoints)

Every custom app built on top of RAMDeck only needs three OpenAI-compatible HTTP calls:

| Step | Endpoint | What It Does |
| :--- | :--- | :--- |
| **1. Listen** | `POST /v1/audio/transcriptions` | Converts your `16 kHz` microphone clip into clean text locally. |
| **2. Think** | `POST /v1/chat/completions` | Runs any open-source local model your pooled hardware supports (set `"use_web": true` for live news & current facts). |
| **3. Speak** | `POST /v1/audio/speech` | Renders natural spoken WAV audio to play through any speaker or Bluetooth soundbar. |

---

## 4 Weekend Remix Ideas for Your Homelab

1. **Private Home Assistant Control:** Paste a Home Assistant LAN webhook inside the collapsed *Home Assistant Webhook Action* drawer and speak commands like *"Turn off the living room lights"* — your local AI replies and triggers your automation with zero cloud voice logs.
2. **7 AM Kitchen Morning Briefing:** Add a `setInterval` alarm that fetches local calendar ICS + weather + RAMDeck `use_web: true` headlines at 7:00 AM and plays a 60-second morning summary aloud.
3. **Doorbell & Frigate Camera Narrator:** Have a 10-line Python script send camera snapshot descriptions into `/v1/chat/completions` and play *"Package delivered on the front porch"* through `/v1/audio/speech`.
4. **Kid-Safe Storyteller or Homework Helper:** Swap `SYSTEM_PROMPT` to make a bedtime story stand for an old drawer iPad with a calm UK/US voice and zero internet dependency.

Built something fun with RAMDeck? Share your fork in the **RAMDeck Discord** (`#show-your-cluster`) or on **r/trademav**!

— The TradeMAV Team
