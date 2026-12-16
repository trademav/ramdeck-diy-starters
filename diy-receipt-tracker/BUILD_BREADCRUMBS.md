# DIY Blueprint #6 — Private Household Receipt & Warranty Tracker Breadcrumbs

Built and verified end-to-end using stock RAMDeck **Auto-Build Workshop** (`http://ramdeck.local:8420/dashboard/`) and local `/v1/chat/completions` (`use_web: false`, `use_kb: false`) with zero Hub code edits and `$0.00` cloud API cost.

## Verified Cluster & Token Telemetry
- **Active Local Model:** `Qwen3-Coder-30B-A3B-Instruct-Q4_K_M` (`Local NVMe` mode inside an `82 GB` pooled home cluster, laptop excluded)
- **Step 1 — Local Helper Prototype (`/v1/chat/completions`):** `76` input + `514` output = **`590` tokens** (`31.99s`, `$0.00` API cost)
- **Step 2 — Dashboard Auto-Build Workshop (`wks_c72edef395` / verified browser build):** `226` input + `1,326` output = **`1,552` tokens** (`76.7s`, `$0.00` API cost) — `All 3 browser check(s) passed with 0 runtime errors` inside the live Sandbox preview
- **Step 3 — Live App Extraction 1 (`HomeCraft Supply #412`, `$148.62`, warranty `2031-04-12`):** `262` input + `104` output = **`366` tokens** (`$0.00` API cost)
- **Step 4 — Live App Extraction 2 (`ClearAir Mechanical LLC`, `$385.00`, warranty `2028-04-18`, deductible):** `252` input + `111` output = **`363` tokens** (`$0.00` API cost) — cumulative `$533.62` tracked (`$385.00` deductible), live 2-category Canvas bar chart rendered, CSV exported to `household_receipts.csv`
- **Total Verified Session Tokens:** **`2,871` local tokens at `$0.00` cloud cost** (vs. `$20–$200/mo` cloud receipt trackers or hosted coding APIs)

— The TradeMAV Team
