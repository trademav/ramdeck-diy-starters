"""Standalone single-file HTML / Print-to-PDF presentation exporter.

Renders the exact same 7 layout archetypes and 3 visual themes as pptx_builder.py
with keyboard navigation (Left/Right arrows), speaker notes drawer (N), and
16:9 landscape @media print pagination.
"""

from __future__ import annotations

import html
import json
from typing import Any

from pptx_builder import THEMES, normalize_deck


def _h(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.1f}"


def _slide_inner_html(slide: dict[str, Any], idx: int, total: int, deck: dict[str, Any]) -> str:
    layout = slide["layout"]
    footer_left = _h(slide["citation"] or deck["title"])
    counter = f"{idx + 1} / {total}"

    if layout == "title_hero":
        body = (
            '<div class="s-hero-card">'
            '  <div class="s-hero-bar"></div>'
            f'  <span class="s-pill">{_h(deck.get("audience") or "Executive Brief")}</span>'
            f'  <h1 class="s-hero-title">{_h(slide["title"])}</h1>'
            f'  <p class="s-hero-sub">{_h(slide["subtitle"] or deck["subtitle"])}</p>'
            f'  <div class="s-hero-meta">{_h(deck["presenter"])}</div>'
            "</div>"
        )
    else:
        head = (
            '<header class="s-head">'
            f'  <div class="s-kicker">{_h(slide["kicker"] or f"SLIDE {idx + 1}")}</div>'
            f'  <h2 class="s-title">{_h(slide["title"])}</h2>'
            '  <div class="s-rule"></div>'
            "</header>"
        )
        if layout == "kpi_metrics":
            cards = []
            for i_m, m in enumerate(slide["metrics"][:4]):
                alt_cls = "is-alt" if i_m % 2 == 1 else ""
                cards.append(
                    f'<div class="s-kpi-card {alt_cls}">'
                    f'  <div class="s-kpi-val">{_h(m["value"])}</div>'
                    f'  <div class="s-kpi-label">{_h(m["label"])}</div>'
                    f'  <div class="s-kpi-sub">{_h(m["sub"])}</div>'
                    "</div>"
                )
            foot_band = f'<div class="s-band">{_h(slide["subtitle"])}</div>' if slide["subtitle"] else ""
            body = f'{head}<div class="s-content"><div class="s-kpi-grid" style="--n:{max(1, len(cards))}">{"".join(cards)}</div>{foot_band}</div>'
        elif layout == "two_column":
            lb = "".join(f"<li>{_h(b)}</li>" for b in (slide["left_bullets"] or ["—"]))
            rb = "".join(f"<li>{_h(b)}</li>" for b in (slide["right_bullets"] or ["—"]))
            body = (
                f'{head}<div class="s-content"><div class="s-two-col">'
                f'<div class="s-col-card"><h3>{_h(slide["left_title"])}</h3><ul>{lb}</ul></div>'
                f'<div class="s-col-card is-alt"><h3>{_h(slide["right_title"])}</h3><ul>{rb}</ul></div>'
                "</div></div>"
            )
        elif layout == "chart_insights":
            bars = slide["chart_bars"][:6]
            max_v = max([b["value"] for b in bars] + [1.0])
            unit = slide["chart_unit"]
            b_html = []
            for i_b, b in enumerate(bars):
                pct = max(8.0, min(100.0, (b["value"] / max_v) * 100.0))
                cls = "is-alt" if i_b % 2 == 1 else ""
                b_html.append(
                    '<div class="s-bar-row">'
                    f'  <span class="s-bar-lbl">{_h(b["label"])}</span>'
                    f'  <div class="s-bar-track"><div class="s-bar-fill {cls}" style="width:{pct:.1f}%"></div></div>'
                    f'  <span class="s-bar-val">{_h(_fmt_num(b["value"]))}{_h(unit)}</span>'
                    "</div>"
                )
            pts = "".join(f"<li>{_h(p)}</li>" for p in (slide["bullets"] or [slide["subtitle"] or "Verified figures"])[:4])
            body = (
                f'{head}<div class="s-content"><div class="s-chart-grid">'
                f'<div class="s-chart-card"><h3>{_h(slide["chart_title"])}</h3><div class="s-bars">{"".join(b_html)}</div></div>'
                f'<div class="s-col-card is-alt"><h3>Key Takeaways</h3><ul>{pts}</ul></div>'
                "</div></div>"
            )
        elif layout == "evidence_table":
            ths = "".join(f"<th>{_h(h)}</th>" for h in slide["table_headers"])
            trs = "".join(
                "<tr>" + "".join(f"<td>{_h(c)}</td>" for c in row) + "</tr>"
                for row in slide["table_rows"]
            )
            sub = f'<div class="s-band muted">{_h(slide["subtitle"])}</div>' if slide["subtitle"] else ""
            body = f'{head}<div class="s-content"><div class="s-tbl-wrap"><table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table></div>{sub}</div>'
        elif layout == "timeline":
            steps = []
            for i_s, st in enumerate(slide["steps"][:4]):
                alt_cls = "is-alt" if i_s % 2 == 1 else ""
                steps.append(
                    f'<div class="s-step {alt_cls}">'
                    f'  <span class="s-step-pill">{_h(st["phase"])}</span>'
                    '  <div class="s-step-card">'
                    f'    <h4>{_h(st["title"])}</h4>'
                    f'    <p>{_h(st["detail"])}</p>'
                    "  </div>"
                    "</div>"
                )
            body = f'{head}<div class="s-content"><div class="s-timeline" style="--n:{max(1, len(steps))}">{"".join(steps)}</div></div>'
        else:
            rows = []
            for i_p, pt in enumerate(slide["bullets"][:5]):
                alt_cls = "is-alt" if i_p % 2 == 1 else ""
                rows.append(
                    f'<div class="s-take-row {alt_cls}">'
                    f'  <span class="s-take-num">0{i_p + 1}</span>'
                    f'  <span class="s-take-txt">{_h(pt)}</span>'
                    "</div>"
                )
            sub = f'<div class="s-band accent">{_h(slide["subtitle"])}</div>' if slide["subtitle"] else ""
            body = f'{head}<div class="s-content"><div class="s-take-list">{"".join(rows)}</div>{sub}</div>'

    return (
        f'<section class="slide layout-{_h(layout)}" data-slide="{idx}" data-notes="{_h(slide["speaker_notes"])}">'
        '  <div class="s-top-accent"></div>'
        f"  {body}"
        f'  <footer class="s-foot"><span>{footer_left}</span><strong>{counter}</strong></footer>'
        "</section>"
    )


def build_html_deck(deck: dict[str, Any]) -> str:
    norm = normalize_deck(deck)
    th = THEMES[norm["theme"]]
    slides = norm["slides"]
    total = len(slides)
    slides_markup = "\n".join(_slide_inner_html(s, i, total, norm) for i, s in enumerate(slides))
    deck_json = json.dumps(norm).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_h(norm["title"])}</title>
<style>
:root {{
  --bg: #{th["bg"]};
  --surface: #{th["surface"]};
  --surface-alt: #{th["surface_alt"]};
  --border: #{th["border"]};
  --text: #{th["text"]};
  --muted: #{th["muted"]};
  --accent: #{th["accent"]};
  --accent2: #{th["accent2"]};
  --accent-text: #{th["accent_text"]};
  --chart-alt: #{th["chart_alt"]};
  --zebra: #{th["table_zebra"]};
}}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; background: #05080f; color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Calibri, sans-serif; }}
.deck-stage {{ min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 18px 18px 72px; gap: 16px; }}
.slide {{
  position: relative; width: min(1280px, 100%); aspect-ratio: 16 / 9;
  background: var(--bg); border: 1px solid var(--border); border-radius: 14px;
  overflow: hidden; display: none; flex-direction: column; justify-content: space-between;
  padding: 44px 58px 26px; box-shadow: 0 24px 64px rgba(0,0,0,0.45);
}}
.slide.is-active {{ display: flex; }}
.s-top-accent {{ position: absolute; top: 0; left: 0; right: 0; height: 6px; background: var(--accent); }}
.s-hero-card {{
  position: relative; flex: 1; display: flex; flex-direction: column; justify-content: center;
  background: var(--surface); border: 1px solid var(--border); border-radius: 18px;
  padding: 52px 64px; margin: 22px 0; overflow: hidden;
}}
.s-hero-bar {{ position: absolute; left: 0; top: 0; bottom: 0; width: 12px; background: var(--accent); }}
.s-pill {{
  align-self: flex-start; padding: 7px 16px; border-radius: 999px;
  background: var(--surface-alt); border: 1px solid var(--accent);
  color: var(--accent); font-size: 13px; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase;
}}
.s-hero-title {{ font-size: 46px; line-height: 1.1; margin: 20px 0 16px; font-weight: 800; max-width: 96%; }}
.s-hero-sub {{ font-size: 21px; line-height: 1.35; color: var(--muted); margin: 0 0 26px; max-width: 88%; }}
.s-hero-meta {{ font-size: 15px; font-weight: 700; color: var(--accent2); }}
.s-head {{ margin-bottom: 18px; }}
.s-kicker {{ font-size: 12px; font-weight: 800; color: var(--accent); letter-spacing: 0.1em; text-transform: uppercase; }}
.s-title {{ font-size: 31px; line-height: 1.14; margin: 6px 0 12px; font-weight: 800; }}
.s-rule {{ width: 92px; height: 5px; border-radius: 4px; background: var(--accent); }}
.s-content {{ flex: 1; min-height: 0; display: flex; flex-direction: column; justify-content: center; gap: 16px; }}
.s-kpi-grid {{ display: grid; grid-template-columns: repeat(var(--n, 3), minmax(0, 1fr)); gap: 20px; }}
.s-kpi-card {{
  background: var(--surface); border: 1px solid var(--border); border-top: 6px solid var(--accent);
  border-radius: 14px; padding: 30px 22px; text-align: center; display: flex; flex-direction: column; gap: 10px;
}}
.s-kpi-card.is-alt {{ border-top-color: var(--accent2); }}
.s-kpi-val {{ font-size: 42px; font-weight: 900; color: var(--accent); line-height: 1.05; }}
.s-kpi-card.is-alt .s-kpi-val {{ color: var(--accent2); }}
.s-kpi-label {{ font-size: 17px; font-weight: 700; }}
.s-kpi-sub {{ font-size: 14px; color: var(--muted); line-height: 1.35; }}
.s-two-col {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 24px; height: 100%; }}
.s-col-card, .s-chart-card {{
  background: var(--surface); border: 1px solid var(--border); border-top: 6px solid var(--accent);
  border-radius: 14px; padding: 24px 26px; display: flex; flex-direction: column; gap: 14px; min-width: 0;
}}
.s-col-card.is-alt {{ border-top-color: var(--accent2); }}
.s-col-card h3, .s-chart-card h3 {{ margin: 0; font-size: 20px; color: var(--accent); }}
.s-col-card.is-alt h3 {{ color: var(--accent2); }}
.s-col-card ul {{ margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 12px; font-size: 17px; line-height: 1.38; }}
.s-chart-grid {{ display: grid; grid-template-columns: 1.3fr 0.95fr; gap: 24px; height: 100%; }}
.s-bars {{ display: flex; flex-direction: column; justify-content: center; gap: 18px; flex: 1; }}
.s-bar-row {{ display: grid; grid-template-columns: 168px minmax(0, 1fr) 64px; gap: 14px; align-items: center; }}
.s-bar-lbl {{ font-size: 14px; font-weight: 700; color: var(--muted); text-align: right; line-height: 1.22; }}
.s-bar-track {{ height: 28px; border-radius: 999px; background: var(--surface-alt); overflow: hidden; }}
.s-bar-fill {{ height: 100%; border-radius: 999px; background: var(--accent); }}
.s-bar-fill.is-alt {{ background: var(--chart-alt); }}
.s-bar-val {{ font-size: 14px; font-weight: 800; }}
.s-tbl-wrap {{ border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }}
table {{ width: 100%; border-collapse: collapse; }}
th, td {{ padding: 13px 16px; text-align: left; border-bottom: 1px solid var(--border); font-size: 15px; }}
th {{ background: var(--surface-alt); color: var(--accent); font-weight: 800; }}
tbody tr:nth-child(odd) {{ background: var(--surface); }}
tbody tr:nth-child(even) {{ background: var(--zebra); }}
tbody tr:last-child td {{ border-bottom: 0; }}
.s-timeline {{ display: grid; grid-template-columns: repeat(var(--n, 4), minmax(0, 1fr)); gap: 18px; align-items: stretch; }}
.s-step {{ display: flex; flex-direction: column; gap: 14px; min-width: 0; }}
.s-step-pill {{
  align-self: flex-start; padding: 7px 14px; border-radius: 999px;
  background: var(--accent); color: var(--accent-text); font-size: 12px; font-weight: 800; text-transform: uppercase;
}}
.s-step.is-alt .s-step-pill {{ background: var(--accent2); }}
.s-step-card {{ flex: 1; background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 20px; }}
.s-step-card h4 {{ margin: 0 0 10px; font-size: 19px; line-height: 1.22; }}
.s-step-card p {{ margin: 0; font-size: 15px; color: var(--muted); line-height: 1.4; }}
.s-take-list {{ display: flex; flex-direction: column; gap: 12px; }}
.s-take-row {{
  display: flex; align-items: center; gap: 18px; background: var(--surface);
  border: 1px solid var(--border); border-radius: 12px; padding: 14px 20px;
}}
.s-take-num {{
  flex: 0 0 42px; height: 36px; border-radius: 10px; background: var(--accent);
  color: var(--accent-text); font-weight: 900; font-size: 14px; display: flex; align-items: center; justify-content: center;
}}
.s-take-row.is-alt .s-take-num {{ background: var(--accent2); }}
.s-take-txt {{ font-size: 18px; line-height: 1.28; }}
.s-band {{
  background: var(--surface-alt); border: 1px solid var(--border); border-radius: 10px;
  padding: 13px 18px; font-size: 15px; font-weight: 600;
}}
.s-band.muted {{ color: var(--muted); font-weight: 500; }}
.s-band.accent {{ border-color: var(--accent); color: var(--accent); }}
.s-foot {{ display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--muted); padding-top: 10px; }}
.deck-bar {{
  position: fixed; bottom: 14px; left: 50%; transform: translateX(-50%);
  display: flex; align-items: center; gap: 10px; padding: 8px 14px;
  background: rgba(15, 23, 42, 0.94); border: 1px solid rgba(148,163,184,0.3);
  border-radius: 999px; color: #f8fafc; font-size: 13px;
}}
.deck-bar button {{
  background: rgba(255,255,255,0.1); border: 0; color: #fff; padding: 6px 12px;
  border-radius: 999px; cursor: pointer; font-weight: 700;
}}
.deck-bar button:hover {{ background: rgba(255,255,255,0.2); }}
.notes-drawer {{
  position: fixed; bottom: 64px; left: 50%; transform: translateX(-50%);
  width: min(860px, calc(100% - 28px)); background: rgba(15,23,42,0.96);
  border: 1px solid rgba(52,211,153,0.4); border-radius: 12px; padding: 14px 18px;
  color: #e2e8f0; font-size: 14px; line-height: 1.5; display: none;
}}
.notes-drawer.open {{ display: block; }}
@media print {{
  @page {{ size: landscape; margin: 0; }}
  html, body {{ background: #fff; }}
  .deck-stage {{ padding: 0; gap: 0; display: block; }}
  .slide {{ display: flex !important; width: 100vw; height: 100vh; border: 0; border-radius: 0; box-shadow: none; page-break-after: always; }}
  .deck-bar, .notes-drawer {{ display: none !important; }}
}}
</style>
</head>
<body>
<main class="deck-stage">{slides_markup}</main>
<div id="notes" class="notes-drawer"></div>
<div class="deck-bar">
  <button id="prevBtn" type="button">&larr; Prev</button>
  <span id="counter">1 / {total}</span>
  <button id="nextBtn" type="button">Next &rarr;</button>
  <button id="notesBtn" type="button">Notes (N)</button>
  <button id="printBtn" type="button">Print / PDF</button>
</div>
<script>
const DECK = {deck_json};
const slides = Array.from(document.querySelectorAll('.slide'));
let cur = 0;
function show(i) {{
  cur = Math.max(0, Math.min(slides.length - 1, i));
  slides.forEach((el, idx) => el.classList.toggle('is-active', idx === cur));
  document.getElementById('counter').textContent = (cur + 1) + ' / ' + slides.length;
  const n = document.getElementById('notes');
  n.textContent = slides[cur]?.dataset?.notes || 'No speaker notes for this slide.';
}}
document.getElementById('prevBtn').onclick = () => show(cur - 1);
document.getElementById('nextBtn').onclick = () => show(cur + 1);
document.getElementById('notesBtn').onclick = () => document.getElementById('notes').classList.toggle('open');
document.getElementById('printBtn').onclick = () => window.print();
document.addEventListener('keydown', (e) => {{
  if (e.key === 'ArrowRight' || e.key === ' ') show(cur + 1);
  else if (e.key === 'ArrowLeft') show(cur - 1);
  else if (e.key.toLowerCase() === 'n') document.getElementById('notes').classList.toggle('open');
}});
show(0);
</script>
</body>
</html>
"""
