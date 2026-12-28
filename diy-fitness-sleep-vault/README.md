# Fitness & Sleep Vault — Private Wearable & Recovery Analysis

Analyze your sleep, HRV, resting heart rate, steps and daily habits right inside your home network — zero cloud AI uploads and zero monthly coaching fees.

## Honest Cloud Boundary (What Is Local vs. Vendor Sync)

- **Closed wearables (Oura, Whoop, Fitbit, most Garmin apps)** sync over proprietary Bluetooth directly to the vendor's app and cloud first. This starter does not bypass vendor Bluetooth apps — it stops the **second** cloud leak where people paste exported biometric logs into cloud AI chatbots.
- **Cloud-free wearable paths:**
  - **iPhone Apple Health** (with iCloud Health turned off) via `apple_health_shortcut_guide.md`
  - **Android Health Connect** CSV exports
  - **Android Gadgetbridge** (`Gadgetbridge.db` local SQLite — supports Garmin, Amazfit, Pebble, Bangle.js and Mi Band with zero vendor cloud)

## 2-Minute Quickstart

1. **Try it right in the browser:** Open `index.html` inside your **RAMDeck Hub Dashboard → Add-ons** (or double-click `index.html` for standalone Preview Mode) and click **Load 21-Day Sample**.
2. **Import your own export:** Drag-and-drop an **Apple Health `export.xml`**, a **Garmin / Oura / Whoop / Fitbit / Strava CSV**, or a `daily_wellness.json` file created by `sync_wearable_to_json.py`.
3. **Tag daily habits & ask questions:** Mark days with `Late Caffeine`, `Late Workout`, `Travel`, `Alcohol`, `Good Hydration` or `Early Bedtime` to see exact Sleep, HRV and Resting HR deltas versus untagged days, then click **Analyze Trends** or **Draft 7-Day Plan**.

## CLI Converter (`sync_wearable_to_json.py`)

Pure Python 3 standard library — no `pip install` needed:

```bash
python3 sync_wearable_to_json.py --apple-health export.zip --merge
python3 sync_wearable_to_json.py --gadgetbridge Gadgetbridge.db --merge
python3 sync_wearable_to_json.py --csv my_wearable_export.csv --merge
```

By default, rows merge cleanly into `~/RAMDeck/fitness_vault/daily_wellness.json` without wiping your manual habit tags or notes. Add `--brief --hub-url http://ramdeck.local:8420` to print a short morning recovery recap straight from your local RAMDeck Hub.

## Disclaimer

For personal **fitness, sleep and habit organization only** — not medical advice. Never use this tool to diagnose, treat or replace guidance from a qualified healthcare professional.

*Trademark Notice: TradeMAV™ is a trademark of TradeMAV LLC. All third-party product names belong to their respective owners and are not affiliated with TradeMAV LLC.*

— The TradeMAV Team
