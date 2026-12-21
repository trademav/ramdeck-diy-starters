# Private AI Deal, RAM, Stock & News Scout

Screen **any** RSS, Atom, JSON feed, or public webpage with your own plain-English rules using your home **RAMDeck** Hub at **$0/month**—no cloud API bills, no brokerage logins, and no private watchlists leaving your network.

## What Comes Ready Out of the Box
- **DDR5 RAM & GPU Restock Hunter** — filters Slickdeals, Google News, and DealNews feeds for real desktop DDR5 RAM kit deals, RTX 5080/5090 MSRP restocks, and Mac mini discounts while silently rejecting laptops, cables, monitors, and scalper chatter.
- **Stock Catalyst & SEC 8-K Filing Scout** — reads Yahoo Finance, Google News, and live SEC EDGAR 8-K Atom filings against your private notes/thesis on your home LAN.
- **AI & Local Model Release Tracker** — cuts through Hacker News noise to flag major open-source AI model releases and local developer launches.
- **Custom Watches** — click **+ Custom Watch** to monitor any RSS feed, Atom feed, JSON endpoint, or webpage with your own plain-English alert rule.

## Quick Start (Zero `pip install` Required)
Requires **Python 3.9+** and a running RAMDeck Hardware Hub on your local network (defaults to `http://ramdeck.local:8420`).

1. Start the local scout dashboard:
   ```bash
   python3 scout_server.py
   ```
2. Open `http://localhost:8787` in your browser.
3. Click **Scan All Active Now** to watch real items get sorted into **Real Alerts** and **Filtered Noise** (with the AI's plain-English rejection reason for every blocked item).

## Optional Phone & Desktop Alerts
Click **Hub & Alerts Settings** in the top bar to enable any combination of:
- **Free iOS/Android push (`ntfy.sh`)** — enter any unique topic name and subscribe in the free ntfy app.
- **Discord webhook** — paste a private channel webhook URL.
- **Telegram bot** — enter your bot token and chat ID.
- **macOS desktop notifications** — enable local popup alerts.

## Run From `cron` or Task Scheduler
Use `--once` to run a single headless check and exit:
```bash
python3 scout_server.py --once --watch ddr5-ram-gpu-hunter --max-items 5
```

Pass `--hub http://your-hub:8420` (or set `RAMDECK_HUB_URL`) if your Hub uses a custom address.

— The TradeMAV Team
