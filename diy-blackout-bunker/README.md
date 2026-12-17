# RAMDeck DIY: Blackout Bunker Oracle (Zero-Internet Emergency Field Guide)

Run an air-gapped emergency manual assistant over your RAMDeck Hub during grid or cell outages — retrieving exact steps strictly from local markdown manuals on disk and speaking hands-free guidance locally via built-in offline speech with zero external internet requests. Informational reference only — always call `911` or emergency services whenever reachable.

```bash
python3 bunker_server.py --hub http://ramdeck.local:8420 --run-demo
python3 bunker_server.py --hub http://ramdeck.local:8420 --port 8768
```

## Step 1 — Get the Starter
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-blackout-bunker
```
Or click **Code -> Download ZIP** on GitHub and unzip into a folder on your laptop.

## Step 2 — Prepare Your RAMDeck Hub
1. Open `http://ramdeck.local:8420/dashboard/` on your local LAN and confirm **Model healthy** is green.
2. In **Model Library**, download and load any `14B+` or `30B+` instruction GGUF model (tested live on `Qwen3.5-35B`) while you still have power and internet, with built-in local voice active.
3. Plug your Hub, primary inference machine, and Wi-Fi router into a battery backup or UPS, or copy the Hub IP shown in the Dashboard header if `ramdeck.local` does not resolve.

## Step 3 — Prerequisites
- Python 3.10+ (`0` extra `pip` packages required — uses Python standard library only).

## Step 4 — Run Locally
```bash
python3 bunker_server.py --hub http://ramdeck.local:8420 --run-demo
python3 bunker_server.py --hub http://ramdeck.local:8420 --port 8768
```
Open `http://localhost:8768` in your browser to test the 3 saved scenarios or ask custom questions from your home manuals.

## Step 5 — Customize & Improve on Your Home Cluster
- **Add your home emergency binder:** Drop your own `.md` files into `manuals/` (main water shutoff valve, electrical breaker panel map, generator transfer-switch steps, family emergency contacts).
- **Test offline resilience:** Turn off WAN/internet on your router while keeping LAN up — `_assert_private_hub` blocks non-private hosts cleanly and `WAN Calls` stays `0`.
- **Switch voices for noisy environments:** Change `"am_fenrir"` in `bunker_server.py` if you prefer another clear built-in local voice.

## Troubleshooting
- **HTTP 503:** Load a model in the RAMDeck Dashboard **Model Library** before running `bunker_server.py`.
- **`ramdeck.local` cannot connect:** Pass `--hub http://<hub-ip>:8420` using the IP displayed in the Dashboard top bar.
- **Smaller `7B–14B` models:** Work well on focused manual chunks — split giant multi-page manuals into shorter `.md` sections (`# Heading`) for higher precision.
