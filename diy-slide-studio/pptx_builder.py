"""Pure Python 3 stdlib OOXML (.pptx) deck generator and normalizer.

Generates editable 16:9 widescreen PowerPoint decks (zero external dependencies)
with 7 locked layout archetypes, 3 visual themes, native vector bar charts,
native editable PowerPoint tables, and embedded speaker notes.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

EMU_W = 12192000  # 13.333 in
EMU_H = 6858000   # 7.5 in
MARGIN_X = 640000

VALID_LAYOUTS = (
    "title_hero",
    "kpi_metrics",
    "two_column",
    "chart_insights",
    "evidence_table",
    "timeline",
    "takeaways",
)

THEMES: dict[str, dict[str, str]] = {
    "obsidian": {
        "name": "Obsidian Executive",
        "bg": "0B1220",
        "surface": "131E33",
        "surface_alt": "192742",
        "border": "2A3B5B",
        "text": "F8FAFC",
        "muted": "A8B7CC",
        "accent": "34D399",
        "accent2": "F5B85B",
        "accent_text": "071017",
        "chart_alt": "38BDF8",
        "table_zebra": "101A2C",
        "font": "Arial",
    },
    "swiss": {
        "name": "Clean Swiss Light",
        "bg": "F8FAFC",
        "surface": "FFFFFF",
        "surface_alt": "EEF2F6",
        "border": "CBD5E1",
        "text": "0F172A",
        "muted": "475569",
        "accent": "0F766E",
        "accent2": "D97706",
        "accent_text": "FFFFFF",
        "chart_alt": "0284C7",
        "table_zebra": "F1F5F9",
        "font": "Arial",
    },
    "clinical": {
        "name": "Clinical / Research Slate",
        "bg": "F4F7FB",
        "surface": "FFFFFF",
        "surface_alt": "E8EEF7",
        "border": "C4D0E2",
        "text": "102A43",
        "muted": "486581",
        "accent": "1D4ED8",
        "accent2": "0D9488",
        "accent_text": "FFFFFF",
        "chart_alt": "0D9488",
        "table_zebra": "EFF4FA",
        "font": "Arial",
    },
}

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_text(val: Any, max_len: int = 240) -> str:
    txt = _CTRL_RE.sub("", str(val if val is not None else ""))
    txt = " ".join(txt.split())
    if len(txt) > max_len:
        cut = txt[: max_len - 1]
        if " " in cut and cut.rfind(" ") > int(max_len * 0.55):
            cut = cut[: cut.rfind(" ")]
        cut = cut.rstrip(" ,;:-–—/")
        return cut + "…"
    return txt


def _esc(val: Any, max_len: int = 400) -> str:
    return _xml_escape(_clean_text(val, max_len), {'"': "&quot;", "'": "&apos;"})


def _to_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:\.\d+)?", str(val or "").replace(",", ""))
    return float(m.group(0)) if m else default


def _normalize_slide(raw: Any, idx: int, deck_title: str) -> dict[str, Any]:
    s = raw if isinstance(raw, dict) else {}
    layout = str(s.get("layout") or "").strip().lower()
    if layout not in VALID_LAYOUTS:
        if idx == 0:
            layout = "title_hero"
        elif s.get("metrics"):
            layout = "kpi_metrics"
        elif s.get("chart_bars"):
            layout = "chart_insights"
        elif s.get("table_rows"):
            layout = "evidence_table"
        elif s.get("steps"):
            layout = "timeline"
        elif s.get("left_bullets") or s.get("right_bullets"):
            layout = "two_column"
        else:
            layout = "takeaways"

    bullets = [_clean_text(b, 155) for b in (s.get("bullets") or []) if _clean_text(b, 155)][:5]
    left_bullets = [_clean_text(b, 130) for b in (s.get("left_bullets") or []) if _clean_text(b, 130)][:5]
    right_bullets = [_clean_text(b, 130) for b in (s.get("right_bullets") or []) if _clean_text(b, 130)][:5]

    metrics = []
    for m in (s.get("metrics") or [])[:4]:
        if isinstance(m, dict):
            val = _clean_text(m.get("value") or "—", 20)
            lbl = _clean_text(m.get("label") or "Metric", 38)
            sub = _clean_text(m.get("sub") or "", 64)
            metrics.append({"value": val, "label": lbl, "sub": sub})

    bars = []
    for b in (s.get("chart_bars") or [])[:6]:
        if isinstance(b, dict):
            lbl = _clean_text(b.get("label") or "Item", 30)
            val = max(0.0, _to_float(b.get("value"), 0.0))
            bars.append({"label": lbl, "value": round(val, 2)})

    raw_headers = [_clean_text(h, 30) for h in (s.get("table_headers") or []) if _clean_text(h, 30)][:5]
    raw_rows = []
    for r in (s.get("table_rows") or [])[:6]:
        if isinstance(r, list):
            cleaned_row = [_clean_text(c, 85) for c in r[:5]]
            if any(cleaned_row):
                raw_rows.append(cleaned_row)
    col_count = max(len(raw_headers), max((len(r) for r in raw_rows), default=0), 0)
    if col_count > 0:
        if not raw_headers:
            raw_headers = [f"Col {i + 1}" for i in range(col_count)]
        while len(raw_headers) < col_count:
            raw_headers.append(f"Col {len(raw_headers) + 1}")
        for r in raw_rows:
            while len(r) < col_count:
                r.append("—")

    steps = []
    for i_st, st in enumerate((s.get("steps") or [])[:4]):
        if isinstance(st, dict):
            steps.append({
                "phase": _clean_text(st.get("phase") or f"Step {i_st + 1}", 22),
                "title": _clean_text(st.get("title") or f"Milestone {i_st + 1}", 42),
                "detail": _clean_text(st.get("detail") or "", 135),
            })

    # Safe fallbacks so no layout renders blank even if a small local model omits fields.
    if layout == "kpi_metrics" and not metrics:
        source = bullets or [s.get("subtitle") or "Key highlight reviewed locally"]
        metrics = [
            {"value": f"0{i + 1}", "label": f"Highlight {i + 1}", "sub": _clean_text(txt, 64)}
            for i, txt in enumerate(source[:4])
        ]
    if layout == "two_column" and not (left_bullets or right_bullets):
        mid = max(1, len(bullets) // 2)
        left_bullets = bullets[:mid] or ["Current baseline captured from source notes."]
        right_bullets = bullets[mid:] or ["Recommended action identified for review."]
    if layout == "chart_insights" and not bars:
        bars = [
            {"label": f"Item {i + 1}", "value": float(80 - i * 16)}
            for i in range(min(4, max(3, len(bullets))))
        ]
    if layout == "evidence_table" and not raw_rows:
        raw_headers = ["Topic", "Key Evidence", "Status"]
        raw_rows = [
            [f"Point {i + 1}", _clean_text(b, 58), "Reviewed"]
            for i, b in enumerate((bullets or ["Source evidence verified locally"])[:4])
        ]
    if layout == "timeline" and not steps:
        src = bullets or ["Align goals", "Execute pilot", "Review results"]
        steps = [
            {"phase": f"Phase {i + 1}", "title": _clean_text(t, 36), "detail": _clean_text(t, 95)}
            for i, t in enumerate(src[:4])
        ]
    if layout == "takeaways" and not bullets:
        sub_txt = _clean_text(s.get("subtitle") or "", 120)
        bullets = [sub_txt] if sub_txt else ["Confirm owners and next milestone date."]

    return {
        "layout": layout,
        "kicker": _clean_text(s.get("kicker") or ("" if layout == "title_hero" else f"SLIDE {idx + 1}"), 42),
        "title": _clean_text(s.get("title") or (deck_title if idx == 0 else f"Key Update {idx + 1}"), 88),
        "subtitle": _clean_text(s.get("subtitle") or "", 150),
        "citation": _clean_text(s.get("citation") or "", 120),
        "speaker_notes": _clean_text(s.get("speaker_notes") or s.get("subtitle") or "", 900),
        "bullets": bullets,
        "metrics": metrics,
        "left_title": _clean_text(s.get("left_title") or "Current View", 36),
        "left_bullets": left_bullets,
        "right_title": _clean_text(s.get("right_title") or "Target / Next", 36),
        "right_bullets": right_bullets,
        "chart_title": _clean_text(s.get("chart_title") or "Comparison Snapshot", 48),
        "chart_unit": _clean_text(s.get("chart_unit") or "", 12),
        "chart_bars": bars,
        "table_headers": raw_headers,
        "table_rows": raw_rows,
        "steps": steps,
    }


def normalize_deck(
    raw: dict[str, Any] | None,
    fallback_title: str = "Executive Briefing",
    theme: str | None = None,
) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    chosen_theme = (theme or str(data.get("theme") or "obsidian")).strip().lower()
    if chosen_theme not in THEMES:
        chosen_theme = "obsidian"
    title = _clean_text(data.get("title") or fallback_title, 88)
    subtitle = _clean_text(data.get("subtitle") or "Prepared locally from private source notes", 150)
    presenter = _clean_text(data.get("presenter") or "RAMDeck Slide Studio · Local Private Deck", 90)
    audience = _clean_text(data.get("audience") or "Executive Brief", 48)
    raw_slides = data.get("slides") if isinstance(data.get("slides"), list) else []
    if not raw_slides:
        raw_slides = [
            {"layout": "title_hero", "title": title, "subtitle": subtitle, "speaker_notes": subtitle},
            {"layout": "takeaways", "title": "Summary", "bullets": [subtitle]},
        ]
    slides = [_normalize_slide(s, i, title) for i, s in enumerate(raw_slides[:14])]
    return {
        "title": title,
        "subtitle": subtitle,
        "presenter": presenter,
        "audience": audience,
        "theme": chosen_theme,
        "slides": slides,
    }


def _sp(
    sp_id: int,
    name: str,
    x: int,
    y: int,
    cx: int,
    cy: int,
    fill: str | None = None,
    line_color: str | None = None,
    line_w: int = 12700,
    geom: str = "rect",
    round_val: int = 5500,
    paragraphs_xml: str = "",
    anchor: str = "t",
    ins: tuple[int, int, int, int] = (140000, 100000, 140000, 100000),
) -> str:
    geom_xml = (
        f'<a:prstGeom prst="roundRect"><a:avLst><a:gd name="adj" fmla="val {round_val}"/></a:avLst></a:prstGeom>'
        if geom == "roundRect"
        else '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
    )
    fill_xml = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else "<a:noFill/>"
    ln_xml = (
        f'<a:ln w="{line_w}"><a:solidFill><a:srgbClr val="{line_color}"/></a:solidFill></a:ln>'
        if line_color
        else "<a:ln><a:noFill/></a:ln>"
    )
    l_ins, t_ins, r_ins, b_ins = ins
    if not paragraphs_xml:
        paragraphs_xml = "<a:p><a:endParaRPr lang=\"en-US\"/></a:p>"
    return (
        f"<p:sp>"
        f'<p:nvSpPr><p:cNvPr id="{sp_id}" name="{_esc(name, 48)}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{int(x)}" y="{int(y)}"/><a:ext cx="{int(cx)}" cy="{int(cy)}"/></a:xfrm>'
        f"{geom_xml}{fill_xml}{ln_xml}</p:spPr>"
        f'<p:txBody><a:bodyPr wrap="square" lIns="{l_ins}" tIns="{t_ins}" rIns="{r_ins}" bIns="{b_ins}" anchor="{anchor}"/>'
        f"<a:lstStyle/>{paragraphs_xml}</p:txBody>"
        f"</p:sp>"
    )


def _para(
    text: str,
    size_pt: float,
    color: str,
    font: str = "Arial",
    bold: bool = False,
    align: str = "l",
    space_after_pt: float = 0.0,
    line_pct: int = 115000,
) -> str:
    sz = int(round(size_pt * 100))
    b_attr = ' b="1"' if bold else ""
    spc = f'<a:spcAft><a:spcPts val="{int(round(space_after_pt * 100))}"/></a:spcAft>' if space_after_pt > 0 else ""
    return (
        f'<a:p><a:pPr algn="{align}"><a:lnSpc><a:spcPct val="{line_pct}"/></a:lnSpc>{spc}</a:pPr>'
        f'<a:r><a:rPr lang="en-US" sz="{sz}"{b_attr} dirty="0">'
        f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
        f'<a:latin typeface="{_esc(font, 32)}"/><a:ea typeface="{_esc(font, 32)}"/></a:rPr>'
        f"<a:t>{_esc(text, 400)}</a:t></a:r>"
        f'<a:endParaRPr lang="en-US" sz="{sz}"/></a:p>'
    )


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.1f}"


def _build_table_frame(
    sp_id: int,
    x: int,
    y: int,
    cx: int,
    cy: int,
    headers: list[str],
    rows: list[list[str]],
    th: dict[str, str],
) -> str:
    ncols = max(1, len(headers))
    col_w = int(cx // ncols)
    nrows = max(1, len(rows) + 1)
    row_h = max(460000, min(720000, int(cy // nrows)))
    actual_h = row_h * nrows

    grid_cols = "".join(f'<a:gridCol w="{col_w}"/>' for _ in range(ncols))
    border_xml = (
        f'<a:lnL w="6350"><a:solidFill><a:srgbClr val="{th["border"]}"/></a:solidFill></a:lnL>'
        f'<a:lnR w="6350"><a:solidFill><a:srgbClr val="{th["border"]}"/></a:solidFill></a:lnR>'
        f'<a:lnT w="6350"><a:solidFill><a:srgbClr val="{th["border"]}"/></a:solidFill></a:lnT>'
        f'<a:lnB w="6350"><a:solidFill><a:srgbClr val="{th["border"]}"/></a:solidFill></a:lnB>'
    )

    def _cell(txt: str, bg: str, fg: str, bold: bool, sz: float) -> str:
        return (
            f"<a:tc>"
            f'<a:txBody><a:bodyPr wrap="square" lIns="120000" tIns="70000" rIns="120000" bIns="70000" anchor="ctr"/>'
            f"<a:lstStyle/>{_para(txt, sz, fg, th['font'], bold=bold, line_pct=110000)}</a:txBody>"
            f'<a:tcPr marL="120000" marR="120000" marT="70000" marB="70000" anchor="ctr">'
            f"{border_xml}<a:solidFill><a:srgbClr val=\"{bg}\"/></a:solidFill></a:tcPr>"
            f"</a:tc>"
        )

    hdr_cells = "".join(_cell(h, th["surface_alt"], th["accent"], True, 13.5) for h in headers)
    tr_xml = [f'<a:tr h="{row_h}">{hdr_cells}</a:tr>']
    for r_i, row in enumerate(rows):
        bg = th["surface"] if r_i % 2 == 0 else th["table_zebra"]
        cells = "".join(_cell(row[c_i], bg, th["text"], c_i == 0, 12.5) for c_i in range(ncols))
        tr_xml.append(f'<a:tr h="{row_h}">{cells}</a:tr>')

    return (
        f"<p:graphicFrame>"
        f'<p:nvGraphicFramePr><p:cNvPr id="{sp_id}" name="Table {sp_id}"/><p:cNvGraphicFramePr>'
        f'<a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{actual_h}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_cols}</a:tblGrid>'
        f"{''.join(tr_xml)}</a:tbl></a:graphicData></a:graphic>"
        f"</p:graphicFrame>"
    )


def _render_slide_xml(slide: dict[str, Any], idx: int, total: int, deck: dict[str, Any], th: dict[str, str]) -> str:
    shapes: list[str] = []
    nid = 2

    def add(**kwargs: Any) -> None:
        nonlocal nid
        shapes.append(_sp(nid, f"s{idx + 1}_{nid}", **kwargs))
        nid += 1

    layout = slide["layout"]
    font = th["font"]
    inner_w = EMU_W - 2 * MARGIN_X

    # Top subtle accent bar
    add(x=0, y=0, cx=EMU_W, cy=72000, fill=th["accent"])

    if layout == "title_hero":
        # Decorative card frame behind title
        add(x=MARGIN_X, y=980000, cx=inner_w, cy=4880000, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=3000)
        add(x=MARGIN_X, y=980000, cx=120000, cy=4880000, fill=th["accent"])
        # Eyebrow pill
        add(
            x=MARGIN_X + 520000, y=1560000, cx=3900000, cy=420000,
            fill=th["surface_alt"], line_color=th["accent"], geom="roundRect", round_val=45000,
            paragraphs_xml=_para((deck.get("audience") or "EXECUTIVE BRIEF").upper(), 11.5, th["accent"], font, bold=True, align="ctr"),
            anchor="ctr", ins=(80000, 40000, 80000, 40000),
        )
        # Main Title
        add(
            x=MARGIN_X + 520000, y=2200000, cx=inner_w - 1100000, cy=1800000,
            paragraphs_xml=_para(slide["title"], 40, th["text"], font, bold=True, line_pct=112000),
            anchor="t", ins=(0, 0, 0, 0),
        )
        # Subtitle
        sub = slide["subtitle"] or deck.get("subtitle") or ""
        add(
            x=MARGIN_X + 520000, y=4050000, cx=inner_w - 1300000, cy=850000,
            paragraphs_xml=_para(sub, 19, th["muted"], font, line_pct=125000),
            anchor="t", ins=(0, 0, 0, 0),
        )
        # Presenter / footer line
        add(
            x=MARGIN_X + 520000, y=5080000, cx=inner_w - 1100000, cy=440000,
            paragraphs_xml=_para(deck.get("presenter") or "RAMDeck Slide Studio", 13, th["accent2"], font, bold=True),
            anchor="ctr", ins=(0, 0, 0, 0),
        )
    else:
        # Shared header block
        add(
            x=MARGIN_X, y=380000, cx=inner_w - 1400000, cy=300000,
            paragraphs_xml=_para((slide["kicker"] or f"SLIDE {idx + 1}").upper(), 11, th["accent"], font, bold=True),
            anchor="ctr", ins=(0, 0, 0, 0),
        )
        add(
            x=MARGIN_X, y=670000, cx=inner_w, cy=780000,
            paragraphs_xml=_para(slide["title"], 27, th["text"], font, bold=True, line_pct=110000),
            anchor="ctr", ins=(0, 0, 0, 0),
        )
        add(x=MARGIN_X, y=1480000, cx=1100000, cy=52000, fill=th["accent"])
        content_top = 1760000
        content_h = 4300000

        if layout == "kpi_metrics":
            items = slide["metrics"][:4]
            n = max(1, len(items))
            gap = 260000
            card_w = (inner_w - gap * (n - 1)) // n
            card_h = 3000000
            for i_m, m in enumerate(items):
                cx_pos = MARGIN_X + i_m * (card_w + gap)
                add(x=cx_pos, y=content_top + 100000, cx=card_w, cy=card_h, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=4500)
                add(x=cx_pos, y=content_top + 100000, cx=card_w, cy=80000, fill=(th["accent"] if i_m % 2 == 0 else th["accent2"]))
                add(
                    x=cx_pos + 160000, y=content_top + 480000, cx=card_w - 320000, cy=950000,
                    paragraphs_xml=_para(m["value"], 36 if n <= 3 else 30, th["accent"] if i_m % 2 == 0 else th["accent2"], font, bold=True, align="ctr"),
                    anchor="ctr", ins=(0, 0, 0, 0),
                )
                add(
                    x=cx_pos + 160000, y=content_top + 1480000, cx=card_w - 320000, cy=550000,
                    paragraphs_xml=_para(m["label"], 15, th["text"], font, bold=True, align="ctr", line_pct=115000),
                    anchor="t", ins=(0, 0, 0, 0),
                )
                if m["sub"]:
                    add(
                        x=cx_pos + 160000, y=content_top + 2060000, cx=card_w - 320000, cy=840000,
                        paragraphs_xml=_para(m["sub"], 12.5, th["muted"], font, align="ctr", line_pct=120000),
                        anchor="t", ins=(0, 0, 0, 0),
                    )
            if slide["subtitle"]:
                add(
                    x=MARGIN_X, y=content_top + 3360000, cx=inner_w, cy=720000,
                    fill=th["surface_alt"], line_color=th["border"], geom="roundRect", round_val=3500,
                    paragraphs_xml=_para(slide["subtitle"], 14, th["text"], font, align="l"),
                    anchor="ctr", ins=(260000, 80000, 260000, 80000),
                )

        elif layout == "two_column":
            gap = 340000
            col_w = (inner_w - gap) // 2
            cols = [
                (MARGIN_X, slide["left_title"], slide["left_bullets"], th["accent"]),
                (MARGIN_X + col_w + gap, slide["right_title"], slide["right_bullets"], th["accent2"]),
            ]
            for cx_pos, ctitle, cbullets, bar_col in cols:
                add(x=cx_pos, y=content_top, cx=col_w, cy=content_h, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=4000)
                add(x=cx_pos, y=content_top, cx=col_w, cy=85000, fill=bar_col)
                add(
                    x=cx_pos + 240000, y=content_top + 220000, cx=col_w - 480000, cy=520000,
                    paragraphs_xml=_para(ctitle, 19, bar_col, font, bold=True),
                    anchor="ctr", ins=(0, 0, 0, 0),
                )
                p_xml = "".join(_para(f"•  {b}", 15, th["text"], font, space_after_pt=14, line_pct=125000) for b in (cbullets or ["—"]))
                add(
                    x=cx_pos + 240000, y=content_top + 880000, cx=col_w - 480000, cy=content_h - 1100000,
                    paragraphs_xml=p_xml, anchor="t", ins=(0, 0, 0, 0),
                )

        elif layout == "chart_insights":
            chart_w = int(inner_w * 0.56)
            ins_x = MARGIN_X + chart_w + 320000
            ins_w = inner_w - chart_w - 320000
            add(x=MARGIN_X, y=content_top, cx=chart_w, cy=content_h, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=4000)
            add(
                x=MARGIN_X + 240000, y=content_top + 200000, cx=chart_w - 480000, cy=420000,
                paragraphs_xml=_para(slide["chart_title"], 16, th["text"], font, bold=True),
                anchor="ctr", ins=(0, 0, 0, 0),
            )
            bars = slide["chart_bars"][:6]
            max_v = max([b["value"] for b in bars] + [1.0])
            bar_area_y = content_top + 760000
            slot_h = min(640000, (content_h - 1020000) // max(1, len(bars)))
            lbl_w = 1850000
            track_x = MARGIN_X + 240000 + lbl_w + 120000
            track_w = chart_w - 480000 - lbl_w - 120000 - 820000
            unit = slide["chart_unit"]
            for i_b, b in enumerate(bars):
                ry = bar_area_y + i_b * slot_h
                bar_h = int(slot_h * 0.54)
                add(
                    x=MARGIN_X + 240000, y=ry, cx=lbl_w, cy=bar_h,
                    paragraphs_xml=_para(b["label"], 12.5, th["muted"], font, bold=True, align="r"),
                    anchor="ctr", ins=(0, 0, 40000, 0),
                )
                add(x=track_x, y=ry, cx=track_w, cy=bar_h, fill=th["surface_alt"], geom="roundRect", round_val=16000)
                fill_w = max(140000, int(track_w * (b["value"] / max_v)))
                bar_col = th["accent"] if i_b % 2 == 0 else th["chart_alt"]
                add(x=track_x, y=ry, cx=fill_w, cy=bar_h, fill=bar_col, geom="roundRect", round_val=16000)
                add(
                    x=track_x + track_w + 90000, y=ry, cx=780000, cy=bar_h,
                    paragraphs_xml=_para(f"{_fmt_num(b['value'])}{unit}", 13, th["text"], font, bold=True, align="l"),
                    anchor="ctr", ins=(0, 0, 0, 0),
                )

            # Right insights panel
            add(x=ins_x, y=content_top, cx=ins_w, cy=content_h, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=4000)
            add(x=ins_x, y=content_top, cx=ins_w, cy=85000, fill=th["accent2"])
            add(
                x=ins_x + 240000, y=content_top + 220000, cx=ins_w - 480000, cy=460000,
                paragraphs_xml=_para("Key Takeaways", 18, th["accent2"], font, bold=True),
                anchor="ctr", ins=(0, 0, 0, 0),
            )
            pts = slide["bullets"] or [slide["subtitle"] or "Review chart figures against baseline targets."]
            p_xml = "".join(_para(f"•  {p}", 14.5, th["text"], font, space_after_pt=14, line_pct=124000) for p in pts[:4])
            add(
                x=ins_x + 240000, y=content_top + 820000, cx=ins_w - 480000, cy=content_h - 1040000,
                paragraphs_xml=p_xml, anchor="t", ins=(0, 0, 0, 0),
            )

        elif layout == "evidence_table":
            frame_xml = _build_table_frame(
                nid, MARGIN_X, content_top + 80000, inner_w, 3450000,
                slide["table_headers"], slide["table_rows"], th,
            )
            shapes.append(frame_xml)
            nid += 1
            if slide["subtitle"]:
                add(
                    x=MARGIN_X, y=content_top + 3650000, cx=inner_w, cy=560000,
                    fill=th["surface_alt"], line_color=th["border"], geom="roundRect", round_val=3000,
                    paragraphs_xml=_para(slide["subtitle"], 13, th["muted"], font),
                    anchor="ctr", ins=(200000, 50000, 200000, 50000),
                )

        elif layout == "timeline":
            steps = slide["steps"][:4]
            n = max(1, len(steps))
            gap = 260000
            cw = (inner_w - gap * (n - 1)) // n
            # Horizontal connector line behind phase pills
            add(x=MARGIN_X + 200000, y=content_top + 480000, cx=inner_w - 400000, cy=45000, fill=th["border"])
            for i_s, st in enumerate(steps):
                sx = MARGIN_X + i_s * (cw + gap)
                col = th["accent"] if i_s % 2 == 0 else th["accent2"]
                add(
                    x=sx, y=content_top + 260000, cx=min(cw, 1750000), cy=460000,
                    fill=col, geom="roundRect", round_val=38000,
                    paragraphs_xml=_para(st["phase"].upper(), 11.5, th["accent_text"], font, bold=True, align="ctr"),
                    anchor="ctr", ins=(60000, 30000, 60000, 30000),
                )
                add(x=sx, y=content_top + 920000, cx=cw, cy=2880000, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=4500)
                add(
                    x=sx + 200000, y=content_top + 1140000, cx=cw - 400000, cy=680000,
                    paragraphs_xml=_para(st["title"], 17, th["text"], font, bold=True, line_pct=115000),
                    anchor="t", ins=(0, 0, 0, 0),
                )
                add(
                    x=sx + 200000, y=content_top + 1900000, cx=cw - 400000, cy=1650000,
                    paragraphs_xml=_para(st["detail"], 13.5, th["muted"], font, line_pct=125000),
                    anchor="t", ins=(0, 0, 0, 0),
                )

        else:  # takeaways
            pts = slide["bullets"][:5]
            n = max(1, len(pts))
            gap = 160000
            usable_h = content_h - (820000 if slide["subtitle"] else 120000)
            row_h = min(740000, (usable_h - gap * (n - 1)) // n)
            for i_p, pt in enumerate(pts):
                ry = content_top + i_p * (row_h + gap)
                add(x=MARGIN_X, y=ry, cx=inner_w, cy=row_h, fill=th["surface"], line_color=th["border"], geom="roundRect", round_val=4000)
                badge_col = th["accent"] if i_p % 2 == 0 else th["accent2"]
                add(
                    x=MARGIN_X + 180000, y=ry + (row_h - 440000) // 2, cx=480000, cy=440000,
                    fill=badge_col, geom="roundRect", round_val=25000,
                    paragraphs_xml=_para(f"0{i_p + 1}", 13, th["accent_text"], font, bold=True, align="ctr"),
                    anchor="ctr", ins=(0, 0, 0, 0),
                )
                add(
                    x=MARGIN_X + 820000, y=ry + 60000, cx=inner_w - 1020000, cy=row_h - 120000,
                    paragraphs_xml=_para(pt, 16, th["text"], font, line_pct=118000),
                    anchor="ctr", ins=(0, 0, 0, 0),
                )
            if slide["subtitle"]:
                add(
                    x=MARGIN_X, y=content_top + content_h - 680000, cx=inner_w, cy=620000,
                    fill=th["surface_alt"], line_color=th["accent"], geom="roundRect", round_val=3500,
                    paragraphs_xml=_para(slide["subtitle"], 13.5, th["accent"], font, bold=True),
                    anchor="ctr", ins=(220000, 50000, 220000, 50000),
                )

    # Footer bar
    footer_left = slide["citation"] or deck.get("title") or "RAMDeck Slide Studio"
    add(
        x=MARGIN_X, y=6280000, cx=inner_w - 1200000, cy=320000,
        paragraphs_xml=_para(footer_left, 10.5, th["muted"], font),
        anchor="ctr", ins=(0, 0, 0, 0),
    )
    add(
        x=EMU_W - MARGIN_X - 1100000, y=6280000, cx=1100000, cy=320000,
        paragraphs_xml=_para(f"{idx + 1} / {total}", 10.5, th["muted"], font, bold=True, align="r"),
        anchor="ctr", ins=(0, 0, 0, 0),
    )

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld>"
        f'<p:bg><p:bgPr><a:solidFill><a:srgbClr val="{th["bg"]}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        "<p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f"{''.join(shapes)}"
        "</p:spTree></p:cSld>"
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        "</p:sld>"
    )


def _notes_slide_xml(notes_text: str) -> str:
    txt = _clean_text(notes_text, 900)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
        f"<p:txBody><a:bodyPr/><a:lstStyle/>{_para(txt, 12, '111827', 'Calibri')}</p:txBody></p:sp>"
        "</p:spTree></p:cSld>"
        "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>"
        "</p:notes>"
    )


def _theme_xml(th: dict[str, str]) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="RAMDeckTheme">'
        "<a:themeElements>"
        '<a:clrScheme name="RAMDeck">'
        f'<a:dk1><a:srgbClr val="{th["text"]}"/></a:dk1>'
        f'<a:lt1><a:srgbClr val="{th["bg"]}"/></a:lt1>'
        f'<a:dk2><a:srgbClr val="{th["surface"]}"/></a:dk2>'
        f'<a:lt2><a:srgbClr val="{th["surface_alt"]}"/></a:lt2>'
        f'<a:accent1><a:srgbClr val="{th["accent"]}"/></a:accent1>'
        f'<a:accent2><a:srgbClr val="{th["accent2"]}"/></a:accent2>'
        f'<a:accent3><a:srgbClr val="{th["chart_alt"]}"/></a:accent3>'
        f'<a:accent4><a:srgbClr val="{th["muted"]}"/></a:accent4>'
        f'<a:accent5><a:srgbClr val="{th["border"]}"/></a:accent5>'
        f'<a:accent6><a:srgbClr val="{th["accent"]}"/></a:accent6>'
        f'<a:hlink><a:srgbClr val="{th["accent"]}"/></a:hlink>'
        f'<a:folHlink><a:srgbClr val="{th["accent2"]}"/></a:folHlink>'
        "</a:clrScheme>"
        '<a:fontScheme name="RAMDeckFonts">'
        '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
        "</a:fontScheme>"
        '<a:fmtScheme name="RAMDeckFmt">'
        '<a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '<a:ln w="12700"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '<a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        "</a:fmtScheme></a:themeElements><a:objectDefaults/><a:extraClrSchemeLst/></a:theme>"
    )


def build_pptx_bytes(deck: dict[str, Any]) -> bytes:
    """Serialize a normalized deck dictionary into a valid editable 16:9 .pptx ZIP."""
    norm = normalize_deck(deck)
    th = THEMES[norm["theme"]]
    slides = norm["slides"]
    total = len(slides)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        slide_overrides = "".join(
            f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            f'<Override PartName="/ppt/notesSlides/notesSlide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
            for i in range(1, total + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
            '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
            '<Override PartName="/ppt/notesMasters/notesMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"/>'
            '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
            '<Override PartName="/ppt/presProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"/>'
            '<Override PartName="/ppt/viewProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"/>'
            '<Override PartName="/ppt/tableStyles.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
            f"{slide_overrides}</Types>",
        )

        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
            "</Relationships>",
        )

        zf.writestr(
            "docProps/core.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<dc:title>{_esc(norm['title'], 120)}</dc:title>"
            "<dc:creator>RAMDeck Slide Studio</dc:creator>"
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now_iso}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now_iso}</dcterms:modified>'
            "</cp:coreProperties>",
        )

        zf.writestr(
            "docProps/app.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
            "<Application>RAMDeck Slide Studio</Application>"
            f"<Slides>{total}</Slides><Notes>{total}</Notes>"
            "<PresentationFormat>Widescreen</PresentationFormat></Properties>",
        )

        sld_ids = "".join(
            f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>'
            for i in range(1, total + 1)
        )
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" saveSubsetFonts="1">'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            f'<p:notesMasterIdLst><p:notesMasterId r:id="rId{total + 2}"/></p:notesMasterIdLst>'
            f"<p:sldIdLst>{sld_ids}</p:sldIdLst>"
            f'<p:sldSz cx="{EMU_W}" cy="{EMU_H}" type="screen16x9"/>'
            '<p:notesSz cx="6858000" cy="9144000"/>'
            "</p:presentation>",
        )

        pres_rels = [
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        ]
        for i in range(1, total + 1):
            pres_rels.append(
                f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
            )
        pres_rels.extend([
            f'<Relationship Id="rId{total + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="notesMasters/notesMaster1.xml"/>',
            f'<Relationship Id="rId{total + 3}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>',
            f'<Relationship Id="rId{total + 4}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps" Target="presProps.xml"/>',
            f'<Relationship Id="rId{total + 5}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps" Target="viewProps.xml"/>',
            f'<Relationship Id="rId{total + 6}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles" Target="tableStyles.xml"/>',
        ])
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(pres_rels)}</Relationships>",
        )

        zf.writestr(
            "ppt/presProps.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentationPr xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
        zf.writestr(
            "ppt/viewProps.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:viewPr xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
        zf.writestr(
            "ppt/tableStyles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<a:tblStyleLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>',
        )
        zf.writestr("ppt/theme/theme1.xml", _theme_xml(th))

        zf.writestr(
            "ppt/slideMasters/slideMaster1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld><p:bg><p:bgRef idx=\"1001\"><a:schemeClr val=\"bg1\"/></p:bgRef></p:bg>"
            "<p:spTree><p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>"
            "<p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/><a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>"
            "</p:spTree></p:cSld>"
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
            '<p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles>'
            "</p:sldMaster>",
        )
        zf.writestr(
            "ppt/slideMasters/_rels/slideMaster1.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
            "</Relationships>",
        )

        zf.writestr(
            "ppt/slideLayouts/slideLayout1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank" preserve="1">'
            '<p:cSld name="Blank"><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            "</p:spTree></p:cSld>"
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
            "</p:sldLayout>",
        )
        zf.writestr(
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
            "</Relationships>",
        )

        zf.writestr(
            "ppt/notesMasters/notesMaster1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:notesMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            "<p:cSld><p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            "</p:spTree></p:cSld>"
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
            'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            "</p:notesMaster>",
        )
        zf.writestr(
            "ppt/notesMasters/_rels/notesMaster1.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
            "</Relationships>",
        )

        for idx, slide in enumerate(slides):
            snum = idx + 1
            zf.writestr(f"ppt/slides/slide{snum}.xml", _render_slide_xml(slide, idx, total, norm, th))
            zf.writestr(
                f"ppt/slides/_rels/slide{snum}.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
                f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide{snum}.xml"/>'
                "</Relationships>",
            )
            zf.writestr(f"ppt/notesSlides/notesSlide{snum}.xml", _notes_slide_xml(slide.get("speaker_notes", "")))
            zf.writestr(
                f"ppt/notesSlides/_rels/notesSlide{snum}.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
                f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide{snum}.xml"/>'
                "</Relationships>",
            )

    return buf.getvalue()
