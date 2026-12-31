# Show & Tell Co-Pilot — Build Breadcrumbs

Verified notes so anyone can replicate or customize this starter on top of an unmodified RAMDeck Hub.

## Why `http://localhost:8774` Works With Zero Cert Prompts

- Modern browsers restrict `getUserMedia` (camera and microphone) and `getDisplayMedia` (screen share) to Secure Contexts (`https://` or `http://localhost`).
- Serving this single HTML file locally with `python3 -m http.server 8774` satisfies Secure Context requirements immediately while talking straight to `http://ramdeck.local:8420` over CORS.
- Hub CORS already responds `HTTP 200 OK` to `OPTIONS /v1/chat/completions` from `http://localhost:8774`.

## Verified Frame & Prompt Tuning

- **Client-side resizing:** Frames are downscaled onto an offscreen `<canvas>` to a maximum `768 px` longest edge JPEG (`0.80` quality) before calling `/v1/chat/completions`.
- **Fast spoken turns:** Requests send `chat_template_kwargs: {"enable_thinking": false}` and `temperature: 0.2` for attached images so reasoning models answer briskly without hidden long pauses.
- **Text-only history:** The starter keeps only the last 6 text messages in rolling context so base64 image payloads never bloat follow-up turns.
- **Zero backend changes:** Verified directly against a live Hub serving `POST /v1/chat/completions` (`image_url`), `POST /v1/audio/speech`, `POST /v1/audio/transcriptions`, `GET /api/v1/cluster/status` and `POST /api/v1/kb/note`.

## Hardware Pairing Path (Phase 2)

This same browser pattern powers Phase 2 (`diy-desk-companion`), where a servo-mounted camera (`ramdeck-rover.local` or an ESP32-CAM pan servo) provides the live feed while the Hub supplies Vision, Voiceprints and Knowledge Vault recall.
