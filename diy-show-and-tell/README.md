# Show & Tell Co-Pilot — RAMDeck DIY Starter

A single static HTML file that fuses live **Camera**, **Screen Share** or **Photo** input with hands-free **Voice** and your home **RAMDeck Hub**. Zero build tools, zero npm packages, zero backend changes and zero cloud subscriptions.

## 60-Second Quickstart

1. Start a tiny local web server inside this folder (browsers automatically enable camera, screen and microphone access on `http://localhost`):

   ```bash
   cd examples/diy-show-and-tell
   python3 -m http.server 8774
   ```

2. Open **`http://localhost:8774`** in Chrome, Edge or Safari.
3. Confirm your Hub URL (defaults to `http://ramdeck.local:8420`) and click **Connect**. You should see **Vision Ready**.
4. Pick **Camera**, **Screen** or drop a **Photo**, then click a quick prompt, tap **Talk & Ask** or type a question.

## What You Need

- A **RAMDeck Hardware Hub** on your home network with a Vision-capable model loaded in the Dashboard.
- Optional: **Voice Input** and **Natural Voice Replies** enabled in Dashboard Settings if you want spoken questions and spoken replies.

## Endpoints Used

This starter calls strictly standard endpoints your Hub already exposes:

| Step | Endpoint | Purpose |
| :--- | :--- | :--- |
| Hub Check | `GET /api/v1/cluster/status` | Confirms the Hub is online and checks if the active model supports Vision. |
| Speech to Text | `POST /v1/audio/transcriptions` | Converts your `16 kHz` microphone clip into text. |
| Vision + Chat | `POST /v1/chat/completions` | Sends your question plus a resized `768 px` JPEG frame. |
| Spoken Reply | `POST /v1/audio/speech` | Renders spoken audio for the answer playback button. |
| Save Memory | `POST /api/v1/kb/note` | Saves any Q&A card directly to your Knowledge Vault. |

## Privacy Notes

- Images, audio and transcripts stay inside your home network.
- Turning **Web: On** performs only a read-only public text lookup without uploading your attached image or photo.
- Conversation history keeps text only so image frames never pile up across follow-up turns.

## Weekend Remix Ideas

1. **Circuit & Wiring Helper:** Mount a webcam above your soldering bench and tap **Pause** on a board layout to ask follow-up pin questions hands-free.
2. **Screen Debugging Buddy:** Share a second monitor showing a build error and ask **Spot any issue** without copy-pasting logs.
3. **Garage & Car Dashboard Reader:** Snap a warning light photo and tap **Save to Vault** to keep a searchable maintenance record.
