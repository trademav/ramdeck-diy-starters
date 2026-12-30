# RAMDeck Autonomous Home Rover — Zero to FSD

Turn an assembled **ELEGOO Smart Robot Car Kit V4.0 (with Camera)** — or the built-in **Room Simulator** — into a self-driving local robot powered by your **RAMDeck Hub**. Everything runs privately on your home network at `$0/month` with zero cloud APIs.

---

## Where & How Both Models Load

The rover uses a **Teacher → Student** split running in **two separate places**, which is why you can explore and grade at the same time with zero model swapping:

| Role | Model | Where It Runs | How It Is Loaded | Typical Speed |
| :--- | :--- | :--- | :--- | :---: |
| **Teacher** (Grades mistakes & checks Patrol prompts) | Any Vision GGUF + `mmproj` loaded on your Hub | **RAMDeck Cluster** (`Local NVMe` on 1 GPU, or pooled via `Cluster Waterfill`) | Loaded once from the **RAMDeck Dashboard** (`http://ramdeck.local:8420`). The rover scripts call `POST /v1/chat/completions` — they never load the GGUF directly. | `~5–6s` / frame (`8B`) |
| **Student** (Drives the rover live) | Compact `MobileNetV3-Small` + ultrasonic distance fusion (`~6 MB` `.pt`) | **Workstation running `rover_server.py`** (`MPS`, `CUDA`, or `CPU`) | Trained by `03_train_student.py` (or Dashboard UI) into `data/models/rover_student.pt` and loaded directly inside `rover_server.py`. | `~5 ms` / frame |

### Teacher Model Options

| Vision Model | Disk Size | RAMDeck Mode | Notes |
| :--- | :---: | :--- | :--- |
| **`Qwen3-VL-8B-Instruct` (`Q4_K_M` + `mmproj-F16`)** | `~6.2 GB` | `Local NVMe` (single `8 GB+` GPU) | Fastest single-GPU setup (`~5–7s/frame`). Uses `LEFT / CENTER / RIGHT` lane-by-lane perception + pan sonar override to eliminate left-bias. |
| **`Qwen4-35B-A3B` (`UD-IQ4_XS` 2 shards + `mmproj-F16`)** | `~32.9 GB` | `Cluster Waterfill` (Beta `b13598`, `1.1.0-beta.2+`) | Frontier pooled Vision Teacher. Exceeds a single `24–29 GB` node alone; all participating Worker Nodes **must share the same engine channel/RPC protocol** (`proto 12`). |

### Verified 6-Frame Spatial Grading Benchmark (Real Box-Room Rover Frames)

| Metric | `Qwen3-VL-8B-Instruct` (Single GPU) | `Qwen4-35B-A3B` (2-Node `Cluster Waterfill`, `1.1.0-beta.2`) |
| :--- | :---: | :---: |
| **Mirror-Flip Symmetry** (`orig` vs `mirror` left/right) | `1 / 2` pairs (`00200` flipped; `00350` both `backward`) | **`2 / 2` pairs** (`00200` `left`/`right` + `00350` `right`/`left`) |
| **OCR & Obstacle Detail** | Read `"AVOCADOS"` box; general obstacles | Read `"Limes"` + `"AVOCADOS"`, spotted table leg, hanging wires, blue cylinder, chair & white crate |
| **Grading Latency (6 frames)** | `~5–7s` / frame | `9.2–19.4s` / frame (`p50 = 18.2s`, `avg = 15.6s`) |
| **Home Patrol Verdict (`00200.jpg`)** | — | **`ALERT` (`15.6s`)** — counted 3 cardboard boxes blocking path |
| **Trained Student Drive Speed (After)** | `~5.1 ms` / frame | **`~5.1 ms` / frame** (same `~6 MB` local Student!) |

---

## How Simultaneous Load Works

When you enable **Simultaneous Teacher Grading** (`--simultaneous` in Step 2 or the checkbox in the UI):

1. **Fast local loop (`< 20 ms`, workstation CPU/sensors):** Drives the rover safely using ultrasonic hard-braking, visual stuck detection, and pan-scan rescues, logging camera frames and measured `L / C / R` clearances into `data/episodes/frames.jsonl`.
2. **Slow background Teacher loop (RAMDeck Hub GPU via HTTP):** Every `2.5s`, a background worker thread grabs newly logged obstacle or rescue frames and posts them to the Hub's `/v1/chat/completions` endpoint.
3. Because the Student/Explore loop runs locally and the Teacher stays resident on your Hub GPU cluster, **neither process blocks the wheels or triggers a model unload**. On a single modest laptop, leave simultaneous grading off to roam first and grade right after.

---

## Quick Start

### 1. Start the Bridge Server

**Zero-hardware simulator:**
```bash
pip install -r requirements.txt
python3 rover_server.py --hub http://ramdeck.local:8420 --port 8772
```

**Stock ELEGOO V4.0 (zero firmware flashing required):**
1. Power on the assembled car with the upload switch set to `Cam`.
2. Join the car's Wi-Fi hotspot (`ELEGOO-XXXXXXXXXXXX`) on your computer's Wi-Fi adapter (keep Ethernet connected for your home LAN and RAMDeck Hub).
3. Start the bridge:
```bash
python3 rover_server.py --driver elegoo --elegoo-host 192.168.4.1 --hub http://ramdeck.local:8420 --port 8772
```

Open **`http://127.0.0.1:8772/`** (or **Dashboard → Apps → Autonomous Home Rover**) to drive all 4 steps from the web UI, or run the numbered scripts below.

---

## The 4-Step Zero-to-FSD Roadmap

| Step | Script | What It Does |
| :---: | :--- | :--- |
| **1** | `python3 01_onboard_calibrate.py --floor hardwood` | Checks Hub Vision readiness, verifies TCP/camera/sonar/pan sweep, runs bounded basic maneuvers (`--skip-motors` for desk check), and saves `data/calibration.json`. |
| **2** | `python3 02_explore_and_grade.py --simultaneous --seconds 150` | Free-roams safely while logging measured `L/C/R` pan clearances on rescues and grading obstacle frames via the Hub Teacher (`LEFT/CENTER/RIGHT` lane analysis + sonar verification). Prints real Teacher corrections as they finish. |
| **3** | `python3 03_train_student.py --epochs 20` | Trains the compact local `MobileNetV3-Small` + sonar driver on `CUDA` / `MPS` / `CPU`. Prints Before → After holdout accuracy, per-action accuracy, inference speed, and real frames that flipped from **WRONG → CORRECT**. |
| **4** | `python3 04_fsd_benchmark.py --phase before --seconds 30`<br>`python3 04_fsd_benchmark.py --phase after --seconds 30`<br>`python3 04_fsd_benchmark.py --phase patrol`<br>`python3 04_fsd_benchmark.py --phase summary` | Runs a controlled Starting-Line timed comparison between Raw Hub Vision (`before`) and Trained Student FSD (`after`), saves receipts for the UI, and runs an on-demand Home Patrol check with optional Knowledge Vault saving. |

---

## Step 5 — Zero-Shot Semantic Hunt & 360° Room Audit (`05_semantic_hunt.py`)

Go beyond ultrasonic obstacle dodging by commanding the rover with plain-English targets or running a local 8-sector room inventory (`$0/mo`, zero retraining, zero cloud uploads):

```bash
# 360° offline visual room audit -> saves audit_log.json + 1920x1080 room_audit_radar.png
python3 05_semantic_hunt.py --mode audit --hub http://ramdeck.local:8420 --out-dir ./audit_out

# Zero-shot target-seeking ("Go Find [Anything]") -> saves mission_log.jsonl + confirmation.jpg
python3 05_semantic_hunt.py --mode hunt \
  --target "green cardboard box labeled Limes" \
  --max-steps 20 --hub http://ramdeck.local:8420 --out-dir ./hunt_out
```

**Verified Live Results (`Qwen4-35B-A3B` pooled offline across 2 nodes):**
- **360° Room Audit:** Read printed box labels upside-down at `1 cm` (`"Brevi"`), spotted `"FARM FRESH"` across the room, closed vs. open doors, keyboard + stand, slippers, rolled mat and floor hazards (`0` errors).
- **2-for-2 Zero-Shot Object Hunts:**
  - Located **`"Limes"`** in `12` steps (`95–100%` lock, closed `150 cm → 55 cm`, dead-center confirmation photo).
  - Rejected decoy **`"POMEGRANATES"`**, **`"Breville"`** and **`"Limes"`** boxes when told to find **`"AVOCADOS"`**, held a `12`-step cross-room lock (`90–100%`, `w=15% → 36%`) and parked directly in front of the crate.

---

## Step 6 — Private Home Patrol & Knowledge Vault Memory (`06_home_patrol_kb.py`)

Turn the rover into an on-demand private room inspector that saves structured checklists straight into your **RAMDeck Knowledge Vault** (`POST /api/v1/kb/note`) so you can query findings later from **RAMDeck Chat** or **RAMDeck AI Voice** — without fixed cameras or cloud uploads:

```bash
# 6-sector patrol -> patrol_report.md + patrol_report_card.png -> KB sync -> text-only recall check
python3 06_home_patrol_kb.py --hub http://ramdeck.local:8420 --sectors 6 --out-dir ./patrol_out

# Custom homeowner checklist + optional Discord/ntfy/Slack/Home Assistant webhook on ALERT
python3 06_home_patrol_kb.py --hub http://ramdeck.local:8420 \
  --check "Is the back door closed?" \
  --check "Any water leaks near the heater?" \
  --webhook-url "https://ntfy.sh/your-private-topic" \
  --out-dir ./patrol_out
```

**Verified Live Results (6-sector Patrol → Knowledge Vault → Voice/Chat Recall):**
- Evaluated all `6/6` viewpoints cleanly (spotted `AVOCADOS` box blocking center path, hanging keyboard/outlet/table cables, closed white doors and lowered window blinds, zero water leaks).
- Indexed into Knowledge Vault via `POST /api/v1/kb/note` (`21 → 28` chunks, `+7` searchable chunks, `note_id: rover_patrol_*`).
- Text-only `use_kb: true` follow-ups (zero images attached) accurately recalled closed door status, floor hazards and `"no water leaks or spills detected"` directly from the saved patrol note.

*Note on privacy vs. cloud vacuums:* This rover does not replace a LiDAR vacuum for millimeter SLAM floorplans. Instead, it gives you **zero-cloud visual reasoning, label reading and searchable Knowledge Vault memory** on a `$57–$70` open kit.

---

## Optional: Direct Home 2.4 GHz Wi-Fi Firmware

Want to stop switching your computer's Wi-Fi to `ELEGOO-XXXXXXXXXXXX` (and dispatch patrols over Tailscale from anywhere)? Flash our dual-board **ESP32-S3 / ESP32-WROVER** home Wi-Fi firmware with automatic AP fallback and stock flash backup:

- See [firmware/elegoo_v4_home_wifi/README.md](firmware/elegoo_v4_home_wifi/README.md) (`./flash_home_wifi.sh` -> `ramdeck-rover.local`).
- On the newer `ESP32-S3` module, pass `--elegoo-vflip` to keep the OV2640 sensor upright without reflashing (`rover_server.py --driver elegoo --elegoo-host ramdeck-rover.local --elegoo-vflip --hub http://ramdeck.local:8420 --port 8772`), or flash our latest firmware where `vflip=1, hmirror=0` is baked in.
- Once running, open **`http://ramdeck.local:8420/vision/rover/`** from any phone or laptop on your home LAN or Tailscale network.

---

## Step 7 — On-Chip `ESP32-S3` Distilled INT8 TinyCNN (`Step 5` UI / `07_distill_onchip_tinyml.py`)

Everything runs right from the **Step 5 — On-Chip Brain (Wi-Fi OFF)** card in the browser UI (`http://127.0.0.1:8772/` or `/vision/rover/`): **`Distill On-Chip Brain`**, **`Benchmark Chip`**, **`Run 20s Untrained (Wi-Fi OFF)`**, and **`Run 20s Trained (Wi-Fi OFF)`** — or from the terminal if you prefer:

```bash
# Train + quantize + export firmware/elegoo_v4_home_wifi/tinyml_student_weights.h
python3 07_distill_onchip_tinyml.py --epochs 60 --lr 0.002
```

Then flash `firmware/elegoo_v4_home_wifi/` (`./flash_home_wifi.sh`) and run the live on-chip benchmark or autonomous Wi-Fi-OFF session (Before vs. After with zero reflashing):

```bash
# Measure on-chip JPG_SCALE_8X decode + INT8 CNN latency over 5 live frames
curl http://ramdeck-rover.local/tinyml/benchmark

# Start a 20s autonomous drive with Wi-Fi completely OFF (mode=untrained or mode=trained)
curl "http://ramdeck-rover.local/tinyml/start?seconds=20&wifi_off=1&mode=trained"

# Fetch the step-by-step on-chip telemetry log after reconnection
curl http://ramdeck-rover.local/tinyml/log
```

### 3-Tier Distillation Benchmark Summary

| Tier | Where It Runs | Model | Footprint | Holdout / Role | Latency |
| :--- | :--- | :--- | :---: | :---: | :---: |
| **1 — Cluster Teacher** | RAMDeck Hub Cluster | Any Vision GGUF (`Qwen4-35B-A3B` / `Qwen3-VL-8B`) | `6–33 GB` | Grades mistakes, reads labels, runs Patrol | `~5,314 ms` (`p50`) |
| **2 — Worker Student** | PC / Mac over Wi-Fi | `MobileNetV3-Small` FP32 | `3.9 MB` | `78.6%` holdout (`139` frames) | **`4.48 ms` neural / `22 ms` e2e** |
| **3 — On-Chip TinyML** | `ESP32-S3` (**Wi-Fi OFF**) | `TinyRoverCNN` INT8 (`3-col` spatial pool) | **`17.7 KB`** | **`80.9%` holdout** (`339` frames, `5/5` parity) | **`39.0 ms` CNN** (`JPG_SCALE_8X` ready) |

## Safety Guardrails

- Bounded timed motor pulses (`50–1200 ms`, hardware stop timer) with speed cap (`50–200`).
- Ultrasonic hard-brake blocks `forward` moves closer than `brake_cm`.
- **Stale-frame safety halt:** `student_drive` stops motors immediately if the camera feed ages past `2.5s`.
- Pressing `Space` or clicking **EMERGENCY STOP** sends `N=100` immediately and returns to `manual`.

---

## Step 8 — Topological Landmark Map & Multi-Stop Delivery (`Step 6` UI / `08_spatial_memory_map.py`)

Build a polar visual map of your room once, then drive chained multi-stop delivery routes using remembered landmark headings instead of blind searching:

```bash
# Scan 6 sectors (saves data/spatial_map.json + Knowledge Vault note) and drive 3 stops
python3 08_spatial_memory_map.py --map --sectors 6 \
  --stops "POMEGRANATE box" "Breville box" "green and white Limes box" \
  --max-steps 16 --stop-cm 48
```

Or click **`Build 360° Landmark Map`** and **`Run Multi-Stop Route`** inside the **Step 6** web card (`http://127.0.0.1:8772/` or `/vision/rover/`). API endpoints: `POST /api/map/build`, `GET /api/map/status`, `POST /api/route/start`, `GET /api/route/status`, `POST /api/route/stop`.

**Verified Live Results (Home Wi-Fi, 3-camera proof):**
- **6-sector 360° map scan:** Mapped **20 deduplicated landmarks** (`POMEGRANATE` @ `110°`, `Breville` @ `195°`, `green and white Limes` @ `245°`, doors, furniture) and indexed straight into Knowledge Vault (`37` chunks).
- **3/3 close-up verified arrivals:** `POMEGRANATE` (`10` steps, `46 cm`, `100%`), `Breville` (`7` steps, `45 cm`, `98%`), and `Limes` (`14` steps, `42 cm`, `100%` — reacquired after losing line of sight), route saved to Knowledge Vault (`39` chunks).

---

## Step 9 — Dual-Brain FSD: Fast Reflex + Async Vision (`Step 7` UI / `09_dual_system_fsd.py`)

Eliminate the robotics "loop conflict" where waiting for Vision AI freezes the wheels. System 1 keeps the rover gliding smoothly at `~33 ms` with hard ultrasonic safety vetoes while System 2 plans asynchronously in the background and logs DAgger disagreement frames automatically:

```bash
# Slow baseline (stop-and-wait Vision AI every move)
python3 09_dual_system_fsd.py --mode vlm_only --goal "Navigate smoothly around boxes to the dark AVOCADOS crate" --seconds 50

# Dual-Brain FSD (33 ms Student reflexes + async Vision steering + DAgger logging)
python3 09_dual_system_fsd.py --mode dual_brain --goal "Navigate smoothly around boxes to the green Limes box" --seconds 48
```

Or click **`Run System 2 Only (Slow)`** and **`Run Dual-Brain FSD`** inside the **Step 7** web card. API endpoints: `POST /api/dual_brain/start`, `GET /api/dual_brain/status`, `POST /api/dual_brain/stop`, `GET /api/dual_brain/receipts`.

**Verified Head-to-Head Live Race:**

| Metric | System 2 Only (Stop-and-Wait) | Dual-Brain FSD |
| :--- | :---: | :---: |
| **Decision Speed (median)** | `8,895 ms` | **`33 ms` (`269×` faster)** |
| **Active Motion Continuity** | `3.6%` moving | **`31.9%` moving (`8.9×` smoother)** |
| **Moves & Duration** | `6` moves in `58.7s` | **`17` moves in `11.15s`** |
| **Outcome** | Did not arrive | **Arrived: `Limes` box (`1` DAgger frame saved)** |

---

## Step 10 — Natural-Language Mission Commander (`Step 8` UI / `10_mission_commander.py`)

Type ONE plain-English mission and let your RAMDeck Hub decompose it into safe whitelisted primitives (`patrol_sweep`, `map_room`, `dual_brain_goto`, `multistop_route`, `auto_retrain_student`, `save_mission_kb`), execute them hands-free, and file a debrief straight into your Knowledge Vault:

```bash
python3 10_mission_commander.py \
  --prompt "First run a 4-sector safety check, then drive smoothly with Dual-Brain FSD to the green Limes box, then retrain your Student model, and finally save a full mission debrief to my Knowledge Vault."
```

Or use the **Step 8** web card (**`Preview Plan`**, **`Plan & Run Mission`**, **`Stop`**). API endpoints: `POST /api/mission/plan`, `POST /api/mission/execute`, `GET /api/mission/status`, `POST /api/mission/stop`. Unknown primitives are rejected before execution.

**Verified Live 4-Stage Autonomous Mission (`2m 31s`):**
1. **`patrol_sweep` (`54.3s`):** `ALERT · 4/4 flagged`.
2. **`dual_brain_goto` (`46.3s`):** `72` steps, `34.5%` active motion across both room cameras.
3. **`auto_retrain_student` (`33.2s`):** Retrained `12` epochs and honestly flagged holdout shift **`78.6% → 64.7%`** rather than hiding a regression.
4. **`save_mission_kb` (`4.3s`):** Indexed debrief into Knowledge Vault (`40` chunks) and verified exact text-only RAMDeck Chat recall (`KB On`, `Web Off`).

## Stock ELEGOO V4.0 Protocol Summary

Verified against `elegooofficial/ELEGOO-Smart-Robot-Car-Kit-V4.0-New`:
- **TCP Control (`:100`):** `{Heartbeat}` every 1s · `N=2` timed drive (`D1`: `1=left, 2=right, 3=forward, 4=backward`, `D2=speed`, `T=ms`) · `N=5` pan servo (`20..160°`) · `N=21 D1=2` ultrasonic cm · `N=23` lift/ground (`false`=on ground) · `N=100` E-stop.
- **MJPEG Stream:** `http://192.168.4.1/Test` (with `:81/stream` and `/capture` fallback).

— The TradeMAV Team
