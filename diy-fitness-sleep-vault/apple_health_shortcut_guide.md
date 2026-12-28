# Apple Health Local Shortcut Guide (No Cloud Needed)

This iOS Shortcut reads yesterday's **Sleep**, **Steps**, **Resting Heart Rate** and **HRV** straight from Apple Health on your iPhone and sends a compact JSON snapshot over home Wi-Fi to `local_shortcut_receiver.py` (or saves it to the Files app for drag-and-drop import into **Fitness & Sleep Vault**).

## Option A — Direct LAN Sync (Home Wi-Fi)

1. On your Mac, Linux PC or mini-PC inside your home network, start the receiver:
   ```bash
   python3 local_shortcut_receiver.py --bind 0.0.0.0 --port 8765 --token YOUR_LOCAL_TOKEN
   ```
2. On your iPhone, open **Shortcuts** and tap **+** to create **Sync Fitness Vault**.
3. Add these actions in order:
   1. **Current Date** → **Adjust Date**: Subtract `1 day` → **Format Date** (`yyyy-MM-dd`) → save as `DayStr`.
   2. **Find Health Samples** (Type: `Steps`, Start Date: `is yesterday`) → **Calculate Statistics** (`Sum`) → `StepsVal`.
   3. **Find Health Samples** (Type: `Resting Heart Rate`, Start Date: `is yesterday`) → **Calculate Statistics** (`Average`) → `RhrVal`.
   4. **Find Health Samples** (Type: `Heart Rate Variability`, Start Date: `is yesterday`) → **Calculate Statistics** (`Average`) → `HrvVal`.
   5. **Find Health Samples** (Type: `Sleep`, Start Date: `is yesterday`, Filter: `Value is not In Bed`) → **Get Details of Health Sample** (`Duration` summed into hours) → `SleepHrs`.
   6. **Dictionary** with keys:
      - `date` → `DayStr`
      - `sleep_hrs` → `SleepHrs`
      - `hrv_ms` → `HrvVal`
      - `rhr_bpm` → `RhrVal`
      - `steps` → `StepsVal`
   7. **Get Contents of URL**:
      - URL: `http://<your-computer-lan-ip>:8765/sync`
      - Method: `POST`
      - Header: `Authorization` = `Bearer YOUR_LOCAL_TOKEN`
      - Request Body: **JSON** (`Dictionary` above)
4. Optional: open **Automation** → **Create Personal Automation** → **Time of Day** (`7:30 AM`) → **Run Immediately** → select **Sync Fitness Vault**.

## Option B — Zero-Server Files Export

Replace step 7 (**Get Contents of URL**) with **Save File** → `iCloud Drive/RAMDeck/daily_wellness.json` (or **On My iPhone**), then drop that file right into **Fitness & Sleep Vault**.

> Tip: If you turn off **iCloud Health** in iPhone Settings, your Apple Health database stays strictly on your phone and home computer.
