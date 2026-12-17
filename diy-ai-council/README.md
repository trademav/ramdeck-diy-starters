# RAMDeck DIY: 5 Offline AI Jurors (1 Secretly Bribed)

Put 5 offline AI jurors in one room where 1 secretly took a `$250,000` bribe, running 100% locally on your RAMDeck Hub to see if the other 4 catch the liar. Every turn displays hidden **Private Thought** beside spoken **Public Statement** voiced locally across 5 distinct built-in local voices.

```bash
python3 council_server.py --hub http://ramdeck.local:8420 --port 8765
```

## Step 1 — Get the Starter
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-ai-council
```
Or click **Code -> Download ZIP** on GitHub and unzip into a folder on your laptop.

## Step 2 — Prepare Your RAMDeck Hub
1. Open `http://ramdeck.local:8420/dashboard/` in your browser and confirm **Model healthy** is green.
2. In **Model Library**, load any `14B+` or `30B+` instruction GGUF model (tested live on `Qwen3.5-35B`) with built-in local voice active (`/v1/audio/speech`).
3. If `ramdeck.local` does not resolve on your PC or Mac, copy the Hub IP shown in your Dashboard top bar and pass it to `--hub`.

## Step 3 — Prerequisites
- Python 3.10+ (`0` extra `pip` packages required — uses Python standard library only).

## Step 4 — Run Locally
```bash
python3 council_server.py --hub http://ramdeck.local:8420 --run-match
python3 council_server.py --hub http://ramdeck.local:8420 --port 8765
```
Open `http://localhost:8765` in your browser and click **Run New Live Match**.

## Step 5 — Customize & Improve on Your Home Cluster
- **Change who got bribed or how much:** Edit `BRIBED_ID`, `BRIBE_AMOUNT`, and the evidence clues inside `council_server.py` to test social deduction across custom scenarios.
- **Pit different cluster models against each other:** Swap models in RAMDeck's **Model Library** (`14B` vs `35B` vs `Llama`/`Mistral`) to see which local model spots rehearsed alibis fastest.
- **Recast jury voices:** Swap any juror's voice ID (`am_michael`, `bf_emma`, `bm_george`, `am_fenrir`, `am_adam`) in `JURORS`.

## Troubleshooting
- **HTTP 503:** No model is active on your Hub. Open **Model Library** in the RAMDeck Dashboard, load an instruction model until **Model healthy** turns green, then rerun.
- **`ramdeck.local` cannot connect:** Replace `http://ramdeck.local:8420` with the Hub IP shown in the Dashboard header.
- **Smaller `7B–14B` models:** Smaller models may vote randomly or repeat accusations sooner — lower turn count or use a `14B+` instruction model for sharp bluff detection.
