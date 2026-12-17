# RAMDeck DIY: Dead Internet in a Box (Offline Newsroom & Bot Swarm)

Feed one boring civic sentence into your RAMDeck Hub and watch 7 offline AI personas manufacture a sensational radio alert, voice a breaking clip via built-in local speech, and fight each other in a threaded comment war while zero humans participate. Toggle **Show Bot Strings: ON / OFF** to switch between a realistic fake social thread and the hidden bot directives driving every post.

```bash
python3 dead_internet_server.py --hub http://ramdeck.local:8420 --port 8766
```

## Step 1 — Get the Starter
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-dead-internet
```
Or click **Code -> Download ZIP** on GitHub and unzip into a folder on your laptop.

## Step 2 — Prepare Your RAMDeck Hub
1. Open `http://ramdeck.local:8420/dashboard/` in your browser (make sure the Hub pill reads **Model healthy**).
2. In **Model Library**, load any `14B+` or `30B+` instruction GGUF model (tested live on `Qwen3.5-35B`) with built-in local speech active (`/v1/audio/speech`).
3. If `ramdeck.local` does not resolve on your PC or Mac, copy the Hub IP shown in the Dashboard top bar and pass it to `--hub`.

## Step 3 — Prerequisites
- Python 3.10+ (`0` extra `pip` packages required — uses Python standard library only).

## Step 4 — Run Locally
```bash
python3 dead_internet_server.py --hub http://ramdeck.local:8420 --run-sim
python3 dead_internet_server.py --hub http://ramdeck.local:8420 --port 8766
```
Open `http://localhost:8766` in your browser and click **Generate Offline Feed**.

## Step 5 — Customize & Improve on Your Home Cluster
- **Test any topic in 1 click:** Type your own mundane civic or product sentence in the top bar (such as `"HOA updates mailbox paint rules"`) and hit **Generate Offline Feed**.
- **Re-cast bot archetypes:** Edit the `BOT_PERSONAS` list in `dead_internet_server.py` to change each bot's handle, voice (`am_michael`, `bf_emma`, `bm_george`), or escalation bias.
- **Benchmark cluster models:** Switch models inside **Model Library** on your RAMDeck Hub (`8B` vs `35B`) and compare how subtle vs obvious the Wave 2 bot accusations become.

## Troubleshooting
- **HTTP 503:** No active model is loaded on your Hub. Open **Model Library** in the RAMDeck Dashboard, load an instruction model until **Model healthy** is green, then rerun.
- **`ramdeck.local` cannot connect:** Replace `http://ramdeck.local:8420` with the exact `http://<hub-ip>:8420` shown in your Dashboard top bar.
- **Smaller `7B–14B` models:** Still work out of the box, though bots may repeat phrases sooner or take slightly longer per Wave 2 reply.
