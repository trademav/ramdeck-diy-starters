# Build Breadcrumbs — RAMDeck Living Encyclopedia

Verified end-to-end engineering notes so any RAMDeck owner can replicate or fork this starter.

## Design Choices Verified Against Live APIs
1. **Zero Backend Proxy Needed:** All four open research endpoints (`eutils.ncbi.nlm.nih.gov`, `clinicaltrials.gov/api/v2`, `en.wikipedia.org`, `api.crossref.org`) return `Access-Control-Allow-Origin: *`, allowing pure browser execution from `http://localhost:8778`.
2. **Compact Context Budgeting:** Each chapter compaction and Q&A turn caps source context to stay reliably under `2048`-token Hub windows so both large MoE models (`Qwen4-35B-A3B`) and compact 3B models (`Llama-3.2-3B-Instruct`) answer cleanly at `HTTP 200`.
3. **Model-Independent Persistence:** Chapters and verified citations live in BOTH your Hub Knowledge Vault (`POST /api/v1/kb/note` with deterministic `living-enc-<slug>-<chapter>` note IDs) AND browser `localStorage`, surviving page reloads and Hub model swaps seamlessly.
4. **Zero Hallucinated Citations:** Citation badges (`[PMID:...]`, `[NCT...]`, `[DOI]`) are regex-linked exclusively from bracketed IDs matching real fetched records, while raw HTML is strictly escaped before rendering.
5. **Responsive Mobile Polish:** `.topbar { position: relative; z-index: 40; }` keeps the optional Access Key popover stacked cleanly above cards with `0px` horizontal overflow on `390×844`.

## Replicating Locally
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-living-encyclopedia
python3 -m http.server 8778
```
Then visit `http://localhost:8778` (or `http://localhost:8778/?hub=http://ramdeck.local:8420`).

— The TradeMAV Team
