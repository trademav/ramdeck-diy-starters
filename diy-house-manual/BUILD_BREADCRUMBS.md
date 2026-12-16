# DIY Blueprint #5 — Family House Manual & Appliance Q&A Breadcrumbs

Built and verified 100% through stock RAMDeck Dashboard UI (`http://ramdeck.local:8420/dashboard/`) and standard OpenAI endpoints (`/api/v1/kb/clear`, `/api/v1/kb/upload`, `/v1/chat/completions`, `/v1/audio/speech`) with zero Hub code modifications.

## Verified Cluster & Session Telemetry
- **Active Local Model:** `Qwen3-Coder-30B-A3B-Instruct-Q4_K_M` (`Local NVMe` mode on primary CUDA node inside an `82 GB` pooled home cluster, laptop excluded)
- **Sample Household PDFs Indexed (`total_chunks: 4` across cluster nodes):**
  - `Home_HVAC_Furnace_Manual.pdf`
  - `Garage_Breaker_Directory.pdf`
  - `Kitchen_Appliance_Warranties.pdf`
- **Live Query 1 (`use_kb: true`, cross-PDF synthesis):** `746` input + `204` output = **`950` tokens** (`$0.00` API cost) — correctly matched `Error E4` (`Ignition Lockout`) from the furnace manual with `Breaker #14 (20A)` from the breaker schedule.
- **Live Query 2 (`use_kb: true` + Kokoro `am_adam` spoken reply):** `897` input + `37` output = **`934` tokens** (`$0.00` API cost) — retrieved `March 15, 2030` dishwasher warranty expiry + `16 x 25 x 4 inch` furnace filter size and synthesized clean spoken WAV audio locally.
- **Total Tokens Verified (`Q1 + Q2`):** **`1,884` local tokens at `$0.00` cloud API cost** (vs. `$20–$200/mo` cloud assistant or per-token subscriptions).

— The TradeMAV Team
