# DIY Blueprint #4 — Kid-Safe Bedside Storyteller & Homework Tutor Breadcrumbs

Built and verified 100% locally using a single-file browser interface forked from `examples/diy-voice-stand/index.html` over `/v1/chat/completions` (`use_web: false`, `use_kb: false`) and `/v1/audio/speech` (Kokoro male storyteller voice `am_adam`) with zero Hub code changes.

## Verified Cluster & Session Telemetry
- **Active Local Model:** `Qwen3-Coder-30B-A3B-Instruct-Q4_K_M` (`Local NVMe` mode inside an `82 GB` pooled home cluster, laptop excluded)
- **Live Kid Science Turn (`"Why do stars twinkle at night?"`, `use_web: false`):** `75` input + `80` output = **`155` tokens** (`4,346 ms`, `$0.00` API cost) + real local Kokoro `am_adam` spoken answer (`18.97s` WAV)
- **Live Bedtime Story Turn (`"Tiny Turtle's Telescope"`, `use_web: false`):** `81` input + `161` output = **`242` tokens** (`9,216 ms`, `$0.00` API cost) + real local Kokoro `am_adam` narration (`39.65s` WAV)
- **Total Tokens Verified:** **`397` local tokens at `$0.00` cloud API cost** (zero cloud kid accounts, zero chat logs leaving your home router)

— The TradeMAV Team
