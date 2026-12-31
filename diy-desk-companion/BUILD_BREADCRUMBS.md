# Always-On Desktop AI Companion — Build Breadcrumbs

Verified design notes so anyone can replicate this starter on top of an unmodified RAMDeck Hub.

## Why Desk Mode Beats Floor Roaming

- A parked pan-servo camera stays plugged into wall power with zero battery dropoffs and zero floor obstacle resets.
- `ElegooDeskDriver` omits all motor movement commands (`N=2`) and sends `{"N":100}` on connect and disconnect so wheels stay locked on a desk.

## Zero-Backend Integration Notes

- `companion_server.py` polls `/api/v1/cluster/status`, `/api/v1/voiceprints` and `/api/v1/kb/status` server-side so browser CORS never blocks initial Hub status discovery.
- Direct browser requests from `http://localhost:8776` handle `/v1/audio/transcriptions` (`diarize=true` for speaker matching via `enrolled_matched`), `/v1/chat/completions` (`image_url`, `use_kb: true`, `enable_thinking: false`), `/v1/audio/speech` and `/api/v1/kb/note`.
- `POST /api/scan-track` sweeps `140°` (Left), `90°` (Center) and `40°` (Right), passes all three frames in one Vision call and smoothly turns the servo head toward the chosen side.

## Cold-User Hardware Options

1. **Simulator (`--driver sim`):** Virtual desk scenes shift dynamically with pan angle (requires optional `Pillow`).
2. **Stationary Webcam (`--driver webcam`):** Click **Use Webcam** in the browser for instant zero-hardware camera + mic interaction.
3. **ELEGOO V4.0 Servo Head (`--driver elegoo`):** Uses the same `TCP:100` + `HTTP:80/capture` home Wi-Fi protocol documented in `diy-home-rover`.
