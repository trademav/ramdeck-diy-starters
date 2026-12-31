# Always-On Desktop AI Companion — RAMDeck DIY Starter

A standalone, zero-backend-change desktop companion unifying four native RAMDeck Hub capabilities inside one calm desk interface: **Vision + Pan-Servo Head Tracking**, **Hub Voiceprint Speaker Recognition**, **Shared Knowledge Vault Memory** and **Built-in Local Voice**.

## 60-Second Quickstart

Choose whichever setup fits your desk today:

- **No hardware yet (Simulator mode):**
  ```bash
  cd examples/diy-desk-companion
  python3 companion_server.py --driver sim --port 8776 --hub http://ramdeck.local:8420
  ```
- **Laptop or USB webcam:**
  ```bash
  python3 companion_server.py --driver webcam --port 8776 --hub http://ramdeck.local:8420
  ```
- **ELEGOO Smart Robot Car V4.0 parked on a desk (pan-servo camera, wheels strictly locked off):**
  ```bash
  python3 companion_server.py --driver elegoo --elegoo-host ramdeck-rover.local --port 8776 --hub http://ramdeck.local:8420
  ```

Open **`http://localhost:8776`** in Chrome, Safari or Edge.

## Desk Safety Design

In `--driver elegoo` mode, `companion_server.py` sends an emergency stop lock (`N=100`) on connect and never exposes or sends wheel drive commands (`N=2`). Your robot car stays parked on your desk and moves only its pan servo camera head.

## Hub Endpoints Used

| Capability | Endpoint | Purpose |
| :--- | :--- | :--- |
| Hub Status & Vision Check | `GET /api/v1/cluster/status` | Confirms Hub health and active Vision model |
| Voiceprints | `GET /api/v1/voiceprints` | Shows enrolled household speaker profiles |
| Speech + Speaker ID | `POST /v1/audio/transcriptions` | Transcribes `16 kHz` WAV with optional `diarize=true` |
| Vision + Shared Memory | `POST /v1/chat/completions` | Answers with attached camera frame and `use_kb: true` |
| Spoken Reply | `POST /v1/audio/speech` | Generates natural local spoken WAV audio |
| Save Memory | `POST /api/v1/kb/note` | Stores notes into your shared Knowledge Vault |
| Vault Status | `GET /api/v1/kb/status` | Displays total indexed Vault memory chunks |
