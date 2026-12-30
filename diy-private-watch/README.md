# Private Home Watch — LAN Cameras & Video Clips

Turn existing RTSP IP cameras, HTTP snapshot cameras, USB webcams or saved MP4/MOV clips into a private local camera monitor powered by your **RAMDeck** Hub at **$0/month**. No cloud camera subscriptions, no monthly storage plans and no video footage leaving your home network.

## What It Does
- **Fast local motion filter** — uses an `8×5` localized grid on CPU so small cars, people or doorway movement trigger reliably even on wide night scenes without reacting to a ticking timestamp corner.
- **1-click scene presets** — choose **Front Porch**, **Driveway**, **Nanny / Nursery**, **Playroom / Sitter** or **Pet Cam** inside **Add Camera** to fill plain-English rules, sensitivity and optional audio alerts in one click.
- **Optional RTSP sound spike alerts** — check **Sound / crying / barking spike alerts** to sample your RTSP camera's microphone track locally (`High -34 dB`, `Medium -28 dB`, `Low -20 dB`) so loud sounds still notify you even when visual motion is subtle. General activity awareness only — not a medical or breathing monitor.
- **Plain-English watch rules** — type rules like `Person at door`, `Package delivered`, `Vehicle in driveway`, `Adult entered room` or `Pet on couch or counter` per camera.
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

## Troubleshooting & Real-World Setup Tips
- **RTSP port & viewer-only account:** Many PoE NVRs serve RTSP on port `8554` instead of `554` (for example `/Streaming/Channels/101`, `201`, `301`, `401`). Create a dedicated read-only camera user for Watch streams instead of putting your NVR admin password in stream URLs.
- **Wiring a PoE NVR through a Wi-Fi range extender (proxy-MAC gotcha):** Many Wi-Fi extenders with an Ethernet port rewrite Layer-2 MAC addresses so your main router shows the extender's MAC for both the extender and the NVR. **Never reserve that shared proxy MAC to the NVR's IP** or the two devices will collide. Instead, either set a static IP directly on the NVR outside your router's DHCP range (for example `.50` when the pool is `.100–.249`) or add a DHCP reservation using the NVR's printed hardware MAC address. Note that if an extender also swaps the MAC inside DHCP requests after a reboot, check your LAN for port `8554` / `554` and update the camera IP if it changed.
- **Running 24/7 on a Windows or Linux Worker Node:** Make sure `ffmpeg` is on the background service's `PATH` (add `ffprobe` too if you scan uploaded MP4/MOV clips) and allow inbound TCP port `8768` in your host firewall so your RAMDeck Hub can proxy `/vision/watch/` over home Wi-Fi and Tailscale.
- **Enabling instant phone alerts:** Open **Edit Camera → Alert Notifications (Optional)** on any camera, paste a Discord webhook (includes snapshot photo), `ntfy.sh` topic URL, Slack webhook or Telegram bot URL and click **Send Test Alert** to confirm delivery.

## Have Wired Ring Cameras?
Ring cameras do not expose a native local RTSP stream, so footage still originates from Ring's cloud before local AI analysis on your Hub. Use the companion [`ring-bridge/`](./ring-bridge/README.md) Node.js helper to authenticate once with your Ring 2FA login and expose local `http://127.0.0.1:8769/snapshot/<id>.jpg` URLs that plug straight into **Private Home Watch** alongside your LAN RTSP cameras—with plain-English carrier/delivery rules (such as `USPS, UPS, FedEx, or Amazon delivery truck or mail carrier`) and Knowledge Vault Q&A. Wired Ring cameras work reliably while battery Ring models block snapshots during active motion clips.

— The TradeMAV Team
