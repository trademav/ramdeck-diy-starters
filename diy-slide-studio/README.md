# RAMDeck Slide Studio (Zero-Backend Add-on)

Turn private Markdown notes, CSV tables, PDFs or exported **FlashBack** meeting briefs into polished, **editable 16:9 PowerPoint (`.pptx`)** and **standalone HTML / Print-to-PDF** decks completely inside your home network at `$0/month`.

Zero `pip install` packages required for `.md`, `.txt`, `.csv` and `.json` files — built entirely with Python 3 standard library. Talks strictly to your existing RAMDeck Hub endpoints with **zero Hub updates required**.

---

## Run in 1 Command

1. Confirm a model is loaded in your RAMDeck Hub **Model Library**.
2. Start Slide Studio on your computer:

```bash
python3 deck_server.py --hub http://ramdeck.local:8420 --port 8771
```

3. Open `http://127.0.0.1:8771` in your browser.
4. Drop a private brief or **FlashBack** export (or pick a built-in sample), choose an audience + theme (`Obsidian Executive`, `Clean Swiss Light`, or `Clinical / Research Slate`), and click **Generate Deck Locally**.
5. Edit any slide inline, switch across 7 locked layout types, click **Regenerate Slide** to tighten one slide, or click **Rehearse Speaker Notes** (when built-in local voice is enabled on your Hub).
6. Click **Download .pptx** for a native editable PowerPoint file (opens in PowerPoint, Keynote, LibreOffice and Google Slides) or **HTML / PDF Deck** for a portable single-file presentation.

---

## Included Layouts (7 Archetypes)

- **Title Hero** — clean executive cover slide with presenter line
- **KPI Metrics** — 3–4 highlighted stat cards plus bottom takeaway bar
- **Two-Column Compare** — side-by-side comparison cards
- **Bar Chart + Insights** — vector horizontal bar chart paired with key bullets
- **Evidence Table** — native styled PowerPoint table with zebra rows
- **Timeline Steps** — 3–4 numbered horizontal milestone cards
- **Numbered Takeaways** — prioritized action items and next-step footer

---

## Honest Notes & Prerequisites

- **Zero external dependencies** for `.md`, `.txt`, `.csv`, `.json` and native `.pptx` export.
- **PDF support:** Extracts PDF text locally if `pdftotext` or `pypdf` (`pip install pypdf`) is installed on your computer.
- **Model sizing:** Small models produce crisp drafts fast. Larger pooled open-source models (Qwen, Llama, DeepSeek, Mistral, Gemma) on your Hub produce tighter executive phrasing and better table/chart structuring.
- **Privacy:** All source text, charts, slide previews and exported `.pptx` files stay strictly on your local computer and home network.

— The TradeMAV Team
