# Private Home Watch — LAN Cameras & Video Clips

Turn existing RTSP IP cameras, HTTP snapshot cameras, USB webcams or saved MP4/MOV clips into a private local camera monitor powered by your **RAMDeck** Hub at **$0/month**. No cloud camera subscriptions, no monthly storage plans and no video footage leaving your home network.

## What It Does
- **Fast local motion filter** — ignores quiet frames on CPU so your vision model only checks moments with real movement.
- **Plain-English watch rules** — type rules like `Person at door`, `Package delivered` or `Vehicle in driveway` per camera.
- **Ask Your Cameras** — ask natural-language questions across recent snapshots and events (for example, *"Was a delivery box left on the porch today?"*).
- **One-click Knowledge Vault save** — send important camera events straight into your Hub Knowledge Vault for later lookup from chat or voice.
- **Optional outgoing alerts** — paste a Discord webhook (includes snapshot photo), `ntfy.sh` topic URL, Slack webhook, Telegram bot URL or any HTTP JSON endpoint inside **Add / Edit Camera → Alert Notifications**.

## Quick Start
Requires **Python 3.9+** and a running RAMDeck Hardware Hub on your local network (defaults to `http://ramdeck.local:8420`) with a vision-capable open-source model loaded (such as Qwen-VL). Install `ffmpeg` on your `PATH` to capture live RTSP streams, USB webcams or local video clips.

1. Install the optional image helper:
   ```bash
   pip install -r requirements.txt
   ```
2. Start Private Home Watch on your Worker Node or home computer:
   ```bash
   python3 watch_server.py --host 0.0.0.0 --port 8768 --hub http://ramdeck.local:8420
   ```
3. Open `http://127.0.0.1:8768` in your browser, click **+ Add Camera**, choose RTSP, HTTP snapshot, USB webcam or a local clip folder, enter your plain-English rules and start monitoring.

When `--hub` points directly at a Worker Node model server, pass `--register-hub http://ramdeck.local:8420` so your Hub mounts the monitor automatically at `/vision/watch/`.

## Local Storage & Privacy
- Event records, thumbnails and saved clips stay strictly on your local computer under `~/.ramdeck/vision_watch` (or your selected storage directory).
- Camera URLs with embedded passwords and outgoing webhook tokens are masked in API responses and logs.
- Use **Send Test Alert** in the camera modal to verify Discord, `ntfy.sh`, Slack, Telegram or generic webhook notifications before relying on them.

— The TradeMAV Team
