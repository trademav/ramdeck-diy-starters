# Tax Prep Vault (RAMDeck Add-on & Customizable Starter)

Organize W-2s, 1099s and household receipts, model federal estimate scenarios with exact browser math, flag missing documents and draft smart questions for your accountant — all inside your home network at `$0/month` with zero cloud uploads.

> **Planning & Organization Only:** This app organizes records and models federal planning estimates on your home hardware. It is not tax, legal or accounting advice and does not e-file with the IRS. Verify final figures with a licensed CPA or filing software. The built-in sample packet uses 100% fictional data.

## Included Files
- `index.html` — Single-file zero-dependency HTML/CSS/JS app (works in **Preview Mode** locally in any browser AND inside the **RAMDeck Hub Add-ons** privacy sandbox).
- `BUILD_BREADCRUMBS.md` — Verified live E2E run summary and token counts (`$0.00` cloud cost).

## Option 1 — 1-Click Launch on Your RAMDeck Hub
1. Open your RAMDeck Hub Dashboard (`http://ramdeck.local:8420/dashboard/`).
2. Go to the **Add-ons** tab and click **Install** (or **Open**) on **Tax Prep Vault**.
3. Web access stays switched **Off** by default. You can also flip **Web: On** to pull read-only current-year tax rules while your W-2s, receipts and calculator figures remain private inside your home network.

## Option 2 — Preview or Customize It for Your Household
Every household handles different tax situations (state taxes, Schedule E rentals, K-1s, multi-currency or non-US brackets). Customize this single `index.html` file in plain English:

1. Download or fork `diy-tax-prep-vault/index.html`.
2. Preview the calculator locally in any browser:
   ```bash
   python3 -m http.server 8090
   ```
   Then open `http://localhost:8090`.
3. Ask your RAMDeck model (or any editor) for one simple tweak, for example:
   - *"Add a state income tax rate slider defaulting to 5.25%."*
   - *"Add a Schedule E rental property income and repairs section."*
   - *"Switch the tax brackets and filing status labels to UK or Canada."*
4. Upload your customized `index.html` right back into your Hub via **Add-ons → + Load Custom Add-on**.

## Features
- **Private Document Intake:** Drop `.txt`, `.csv`, `.md`, `.json` or text PDFs, paste receipts or click **Load Sample Tax Packet** (100% fictional household packet).
- **Exact Browser Math:** Deterministic federal brackets, Standard vs. Itemized comparison (with `$10,000` SALT cap), self-employment tax and live **What-If** sliders for `401(k)`, Traditional IRA, HSA and Business / Home Office expenses.
- **Categorize Packet & CPA Questions:** Groups expenses into `Schedule C Review`, `Itemized Deduction` and `Personal (Non-Deductible)`, flags missing forms and drafts 5 tailored questions for your accountant.
- **1-Click Export & Local Backup:** Download `tax_prep_cpa_packet.md`, `tax_prep_expenses.csv` or JSON backups.

— The TradeMAV Team
