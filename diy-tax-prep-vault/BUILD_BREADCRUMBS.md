# Tax Prep Vault — Build & Verification Notes

Verified end-to-end inside the RAMDeck Hub **Add-ons** privacy sandbox (`Web: Off`, `Knowledge: Off`) at `$0.00` cloud cost.

## Verified E2E Test Summary (Fictional Sample Packet)
- **Model tested:** `Qwen4-35B-A3B-UD-IQ4_XS` (home cluster, `$0.00` cloud API cost)
- **Deterministic calculator check:** Fictional MFJ sample (`$118,500` W-2 + `$24,600` 1099-NEC + `$16,200` withheld) calculated `$17,804` baseline tax -> `$13,616` after `$15,000` 401(k), `$4,200` HSA and `$1,750` Schedule C estimate (`Save $4,188` per yr vs. baseline, Standard `$30,000` vs. Itemized `$28,000`).
- **Live Categorize Packet:** Grouped all `8/8` fictional items (`Business $1,783.00`, `Itemized $3,200.00`, `Total $6,411.50`) with `3` missing-document reminders (`1,518` tokens, `57.8s`, `$0.00` cloud cost).
- **Live Draft Questions & Ask Q&A:** Generated `5` packet-specific CPA questions and plain-text Schedule C review guidance anchored to the exact calculator figures.
- **Exports & UI:** Verified `tax_prep_cpa_packet.md` (`4,143` bytes) and `tax_prep_expenses.csv` (`1,176` bytes), `0` console/page errors and `0` horizontal overflow on desktop (`1440×900` / `1920×1080`) and mobile (`390×844`).

— The TradeMAV Team
