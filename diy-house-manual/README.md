# DIY Blueprint #5 — Family House Manual & Appliance Q&A

Index household PDFs (furnace manuals, electrical breaker schedules, and appliance warranties) privately inside your RAMDeck Knowledge Vault and ask aloud or in chat from any room—with zero cloud uploads.

## Included Files
- `sample_pdfs/Home_HVAC_Furnace_Manual.pdf` — Air filter specs (`16x25x4 MERV 11`), `E4` ignition lockout troubleshooting, and safety notices
- `sample_pdfs/Garage_Breaker_Directory.pdf` — 200-Amp electrical panel schedule mapping `Breaker 14` (Upstairs HVAC) and kitchen circuits
- `sample_pdfs/Kitchen_Appliance_Warranties.pdf` — Model, serial, and 5-year extended warranty coverage details
- `generate_sample_pdfs.py` — Regenerates all three sample PDFs cleanly using headless Chrome

## 3-Step Setup (Zero Cloud Fees)
1. Open `http://ramdeck.local:8420/dashboard/` -> **Knowledge** and upload all three PDFs (`POST /api/v1/kb/upload`).
2. Switch to **Chat**, turn on **Knowledge Base** (`use_kb: true`) and optionally **Speak** for hands-free Kokoro audio replies.
3. Ask questions that span multiple manuals, such as:
   - *"What does Error E4 on our furnace mean and which breaker shuts it off?"*
   - *"When does our dishwasher warranty expire and what filter size does the upstairs furnace take?"*

— The TradeMAV Team
