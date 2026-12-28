# Build Breadcrumbs — Fitness & Sleep Vault

1. **Single-file sandboxed UI (`index.html`):** Built with zero external CDNs so it runs cleanly inside RAMDeck Hub Add-ons (`window.RAMDeck`) and offline Preview Mode.
2. **Flexible local parsers:** Browser parses Apple Health XML, multi-vendor CSVs (Garmin, Oura, Whoop, Fitbit, Strava) and `daily_wellness.json` completely client-side. Large `export.zip` files (`>250 MB`) can be streamed locally with `sync_wearable_to_json.py` first.
3. **Deterministic math before AI:** Averages, Recovery Index (`0–100` weighted Sleep 40% + HRV 35% + Resting HR 25%) and Habit Impact deltas are computed directly in JavaScript so the local model summarizes verified numbers instead of guessing.
4. **Safe `Web: On` isolation:** Private logs are passed strictly inside the `system` message with `use_kb: false` and `temperature: 0.0` for structured extraction, keeping user questions safe if Web Search is enabled for general sports-science reading.
5. **Cloud-free sync helpers:** Included pure-stdlib `sync_wearable_to_json.py` (`--apple-health`, `--gadgetbridge`, `--csv`, `--merge`) plus `local_shortcut_receiver.py` and an iOS Shortcuts walkthrough for local LAN sync.
