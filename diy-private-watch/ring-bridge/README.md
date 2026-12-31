# Ring Camera Local Snapshot Bridge (for Private Home Watch)

Connect your existing **wired Ring cameras** directly to [Private Home Watch](../README.md) so your **RAMDeck** Hub can apply plain-English detection rules, name delivery carriers, combine Ring and local RTSP cameras in one dashboard, run **Real-Time** or **Batch When Idle** GPU-saving modes, inspect saved alerts with **Ask AI** follow-up questions and answer queries like *"Did a USPS, UPS, FedEx, or Amazon truck come today?"* from your Knowledge Vault.

## Honest Scope & Privacy Notes
- **Ring cloud origin:** Ring hardware does not expose a local LAN RTSP stream. Snapshots still originate from Ring's cloud via your own Ring account login before **RAMDeck** analyzes them privately on your home hardware and stores alerts in your local Knowledge Vault. For 100% offline, zero-cloud monitoring, use native RTSP/ONVIF cameras in the parent `diy-private-watch` starter.
- **Wired vs. battery cameras:** Wired Ring cameras (Doorbell Wired/Pro, Floodlight, Spotlight, Plug-In) allow fresh snapshots even while recording motion. Battery Ring cameras block snapshot requests during active motion clips and return older cached images.
- **Selective camera privacy:** The bridge serves snapshots on `127.0.0.1` only. Register only the outdoor cameras you want monitored inside Private Home Watch and leave indoor or nursery cameras unregistered.
- **Third-party library:** Uses the open-source [`ring-client-api`](https://github.com/dgreif/ring) package (not affiliated with or endorsed by Ring or Amazon).

## Prerequisites
- **Node.js 20+** (works on macOS, Linux, and Windows)
- A running **RAMDeck Private Home Watch** instance (`watch_server.py`) on the same computer (or reachable on your LAN)
- Your Ring account login and 2FA code (entered privately in your own terminal)

## Step-by-Step Setup

### 1. Install dependencies
```bash
cd diy-private-watch/ring-bridge
npm install --omit=dev
```

### 2. Sign in once (private interactive 2FA)
```bash
npm run auth
```
Enter your Ring email, password (masked in terminal), and 2FA code. Your password and 2FA code are sent straight to Ring and never saved. Only Ring's refresh token is written to `token.json` (already excluded by `.gitignore`).

When sign-in finishes, the script prints a ready-to-paste local URL for each camera:
```text
- Garage (Floodlight Cam Plus) -> http://127.0.0.1:8769/snapshot/<camera_id>.jpg
```

### 3. Start the local bridge
```bash
npm start
```
Verify it is connected:
```bash
curl http://127.0.0.1:8769/health
```
You should see `"ok": true, "authenticated": true` along with your discovered camera list.

### 4. Add your Ring cameras to Private Home Watch
Open Private Home Watch (`http://127.0.0.1:8768` or `/vision/watch/` on your RAMDeck Hub), click **+ Add Camera**, and enter:
- **Camera Name:** for example `Ring Garage` or `Ring Front`
- **Source Type:** `HTTP Snapshot`
- **Source URL:** `http://127.0.0.1:8769/snapshot/<camera_id>.jpg`
- **Check Interval:** `5` seconds (recommended for wired Ring cams — pause temporarily offline cameras so they do not log repeated errors)
- **AI Analysis Mode:** Choose **`Batch When Idle`** for Ring and secondary yard cameras (caches motion frames on disk at zero immediate GPU usage, collapses 20-second bursts to the peak-motion frame and drains automatically every 15 minutes when your Hub is idle — click **Analyze Now** or **Run Batch Now** anytime for immediate review). Keep priority NVR cameras like `Front Door` and `Driveway` on **`Real-Time`**.
- **Auto-save to Knowledge Vault:** Enabled (so RAMDeck Chat and Voice can search past alerts)
- **Sample plain-English rules (paste one per line):**
  ```text
  Vehicle in driveway or garage
  Garage door open
  Person near front door
  Package left on porch
  USPS, UPS, FedEx, or Amazon delivery truck or mail carrier
  ```

Adding the carrier names inside your rules prompts the vision model to identify the delivery carrier rather than logging only *"a vehicle"*.

### Follow-Up Inspection & Per-Rule Cooldown
- **Ask AI about any saved alert:** Open any alert photo or recorded clip in **Event Timeline** and use **Ask AI about this alert** to ask follow-up questions (for example clothing colors, headwear, carried items, vehicle details or readable logos) and optionally click **Save Answer to KB** so Chat remembers what you found.
- **Per-rule cooldown:** Cooldowns are tracked per rule on each camera rather than blocking the whole camera. A vehicle pulling into view will not suppress a separate person alert stepping out seconds later.

## Optional Environment Variables
| Variable | Default | Purpose |
|---|---|---|
| `RING_BRIDGE_HOST` | `127.0.0.1` | Bind interface (keep on `127.0.0.1` when Watch runs on the same machine) |
| `RING_BRIDGE_PORT` | `8769` | Local HTTP port for `/health`, `/cameras`, and `/snapshot/<id>.jpg` |
| `RING_BRIDGE_CACHE_MS` | `4000` | In-memory per-camera snapshot cache TTL in milliseconds |
| `RING_BRIDGE_SNAP_TIMEOUT_MS` | `9000` | Hard timeout per Ring snapshot so one slow camera cannot stall other cameras |
| `RING_BRIDGE_STALE_FALLBACK_MS` | `30000` | Serves a recent cached frame on non-forced polls if Ring briefly times out |
| `RING_BRIDGE_TOKEN_PATH` | `./token.json` | Custom path for the Ring refresh token file |

## Optional 24/7 Background Service Breadcrumbs
- **Linux (`systemd`):** Create a unit running `node server.mjs` with `WorkingDirectory` set to your `ring-bridge` folder and `Restart=always`.
- **macOS (`launchd`):** Add a LaunchAgent plist in `~/Library/LaunchAgents/` running `node server.mjs` with `KeepAlive` enabled.
- **Windows (`nssm`):** Run `nssm install RAMDeckRingBridge "<path-to-node.exe>" "<path-to-ring-bridge>\server.mjs"`, set `AppDirectory` to your `ring-bridge` folder, and run `nssm start RAMDeckRingBridge`.

## Troubleshooting
- **Token rotation:** The bridge automatically updates `token.json` whenever Ring rotates your refresh token. If you ever revoke access in the Ring app, run `npm run auth` again — a running bridge detects the updated `token.json` within 5 seconds.
- **Offline camera (`HTTP 502`):** Ring returns an offline error when a doorbell or camera loses power or Wi-Fi. Keep it at a longer interval (`30s`) or pause it until it reconnects.
- **Keep `token.json` private:** Never commit, share, or upload `token.json`.

— The TradeMAV Team
