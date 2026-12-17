# RAMDeck DIY: Black Mirror Memory Vault (Offline Recall & Contradiction Timeline)

Point your RAMDeck Hub at months of your own exported voice notes (including plain markdown exports from FlashBack), meeting logs, and invoices stored strictly on local disk. Ask one natural question to catch unapproved contractor markups, surface overlooked health clues, or spot forgotten trial renewals with zero cloud uploads.

```bash
python3 vault_server.py --hub http://ramdeck.local:8420 --run-demo
python3 vault_server.py --hub http://ramdeck.local:8420 --port 8769
```

## Step 1 — Get the Starter
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-memory-vault
```
Or click **Code -> Download ZIP** on GitHub and unzip into a folder on your laptop.

## Step 2 — Prepare Your RAMDeck Hub
1. Open `http://ramdeck.local:8420/dashboard/` in your browser (make sure the Hub badge reads **Model healthy**).
2. In **Model Library**, load any `14B+` or `30B+` instruction GGUF model (tested live on `Qwen3.5-35B`) with built-in local voice active (`/v1/audio/speech`).
3. If `ramdeck.local` does not resolve on your PC or Mac, copy the Hub IP shown in the Dashboard top bar and pass it to `--hub`.

## Step 3 — Prerequisites
- Python 3.10+ (`0` extra `pip` packages required — uses Python standard library only).

## Step 4 — Run Locally
```bash
python3 vault_server.py --hub http://ramdeck.local:8420 --run-demo
python3 vault_server.py --hub http://ramdeck.local:8420 --port 8769
```
Open `http://localhost:8769` in your browser to inspect all 3 scenarios or type your own query in the search bar.

## Step 5 — Customize & Improve on Your Home Cluster
- **Import your own FlashBack transcripts or personal logs:** Drop plain `.md` files into `memories/` named `YYYY-MM-DD_topic.md` (for example `2026-09-12_plumber_quote.md`) so the retriever automatically sorts your dates chronologically.
- **Ask live questions in the browser:** Type any custom question into the search box (such as *"When did the HVAC tech say the capacitor was covered?"*) to pull matching files and synthesize a spoken brief on demand.
- **Add domain synonyms:** Append custom keywords (insurance, warranty, medication, contractor names) into `SYNONYM_GROUPS` in `vault_server.py` for higher recall across messy voice notes.

## Troubleshooting
- **HTTP 503:** No model is currently loaded on your Hub. Load a model in the RAMDeck Dashboard **Model Library**, wait for **Model healthy**, then rerun.
- **`ramdeck.local` cannot connect:** Swap `http://ramdeck.local:8420` for `http://<hub-ip>:8420` copied from the top bar of your Dashboard.
- **Smaller `7B–14B` models:** Lower `top_k` from `3` to `2` in `vault_server.py` if shorter-context models drop older invoice numbers.
