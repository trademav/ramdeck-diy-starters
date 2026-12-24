#!/usr/bin/env python3
"""RAMDeck Slide Studio — Zero-Backend-Change Local PowerPoint & HTML Deck Add-on.

Pure Python 3 stdlib HTTP server talking only to existing RAMDeck Hub endpoints:
  - GET  /v1/models
  - POST /v1/chat/completions
  - POST /v1/audio/speech (optional presenter rehearsal)

Run locally:
  python3 deck_server.py --hub http://ramdeck.local:8420 --port 8771
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from html_deck_builder import build_html_deck  # noqa: E402
from pptx_builder import THEMES, VALID_LAYOUTS, build_pptx_bytes, normalize_deck  # noqa: E402

INDEX_HTML = (HERE / "index.html").read_text(encoding="utf-8")

SAMPLES: list[dict[str, Any]] = [
    {
        "id": "flashback-q4-board",
        "name": "FlashBack Q4 Product & Board Review",
        "audience": "Executive Brief",
        "theme": "obsidian",
        "slide_count": 7,
        "text": (
            "Exported FlashBack Meeting Note — Q4 Executive Sync (Confidential Internal)\n\n"
            "Key Metrics:\n"
            "- Hardware Wave 1 shipped: 100% of Wave 1 US orders dispatched ahead of the original Feb-Mar window.\n"
            "- Active beta retention: 68% weekly active cluster usage across mixed Mac, Windows, and Linux homes.\n"
            "- Monthly cloud API cost avoided per active power user: $180/mo estimated versus rented frontier APIs.\n"
            "- Support response median: 3.4 hours direct engineer reply with zero escalated safety defects.\n\n"
            "Comparison — Cloud AI SaaS vs. On-Prem Home Hub:\n"
            "- Cloud SaaS: Recurring $20-$200/mo seat fees, third-party data retention, blocked by NDA policies, breaks offline.\n"
            "- RAMDeck Hub: One-time hardware cost, $0/mo ongoing fees, zero bytes leave local LAN, works completely offline.\n\n"
            "Channel Acquisition Metrics (Share of Qualified Visits):\n"
            "- Organic Search: 44%\n"
            "- Reddit Targeted Ads: 31%\n"
            "- YouTube Walkthroughs: 14%\n"
            "- Direct & Discord: 11%\n\n"
            "Key Risks & Verification Status:\n"
            "- Transit mounting | Board shifted on 1 early parcel | Tightened padding & QA torque check\n"
            "- International customs | Peak Dec delays avoided | Wave 2 scheduled for Jan 19 dispatch\n"
            "- Buyer trust | New brand cold traffic | Collect Wave 1 owner setups & third-party reviews\n\n"
            "Next Quarter Roadmap:\n"
            "- Jan 15: Close Pledge Manager surveys and lock international customs labels.\n"
            "- Jan 19: Dispatch Wave 2 international and remaining US orders.\n"
            "- Feb: Graduate Voice Stand and Slide Studio add-on feedback into Q1 polish.\n"
            "- Mar: Expand retail packaging and mid-tier hardware reviewer seeding.\n\n"
            "Board Decisions Requested:\n"
            "1. Approve tightening mechanical QA check across every Wave 2 carton.\n"
            "2. Keep focus on hardware conversion rather than launching a hosted cloud tier.\n"
            "3. Promote mobile-first checkout winning variant after A/B test reaches significance."
        ),
    },
    {
        "id": "clinical-pilot",
        "name": "Synthetic Clinical Pilot Summary",
        "audience": "Clinical / Research Talk",
        "theme": "clinical",
        "slide_count": 6,
        "text": (
            "Synthetic Internal Quality Improvement Summary — Outpatient Follow-Up Pilot (No Real PHI)\n\n"
            "Overview:\n"
            "- 120 synthetic outpatient cases reviewed offline over 8 weeks.\n"
            "- Goal: reduce missed medication reconciliation follow-ups without sending notes to external clouds.\n\n"
            "Results:\n"
            "- Baseline follow-up completion: 61%\n"
            "- Pilot completion rate: 86% (+25 percentage points)\n"
            "- Average chart review time: fell from 14.2 min to 6.8 min\n"
            "- External data bytes uploaded: 0 bytes (100% local LAN)\n\n"
            "Workflow Barriers:\n"
            "- EHR export formatting varied by clinic site.\n"
            "- Staff preferred 1-page printable checklist over dense logs.\n"
            "- Next step: run 90-day multi-clinic validation with locked templates and formal IRB review."
        ),
    },
    {
        "id": "local-ai-infra",
        "name": "Private AI Cluster Proposal",
        "audience": "Technical Proposal",
        "theme": "swiss",
        "slide_count": 6,
        "text": (
            "Internal IT Proposal — Reusing Existing Office Hardware for Local AI\n\n"
            "Problem:\n"
            "- Engineering spends ~$1,400/mo on cloud coding assistants and internal document summarization.\n"
            "- Legal and security block uploading proprietary schematics and customer contracts.\n\n"
            "Proposed Local Pool:\n"
            "- 2 existing developer workstations (24 GB + 16 GB VRAM) + 1 Mac laptop (36 GB unified RAM) + 2 spare office desktops.\n"
            "- Combined pool handles large open-weight coding and document Q&A models inside the office LAN.\n\n"
            "Expected Impact:\n"
            "- Year 1 software fee savings: $16,800\n"
            "- Setup time: under 1 hour with zero firewall ports opened\n"
            "- Pilot timeline: Week 1 pilot with 5 engineers, Week 2 security review, Week 3 team rollout, Week 4 utilization audit."
        ),
    },
]

_HUB_URL = "http://ramdeck.local:8420"


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (name or "ramdeck-deck").lower()).strip("-")
    return (s or "ramdeck-deck")[:60]


def _hub_request(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 120.0) -> tuple[int, bytes, str]:
    url = _HUB_URL.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json, audio/mpeg, audio/wav, */*"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "application/octet-stream")
            return resp.status, resp.read(), ctype
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, body, exc.headers.get("Content-Type", "text/plain")


def _get_hub_info() -> tuple[list[str], int]:
    # Prefer actively loaded model and ctx_size from /api/v1/models/status when available.
    active_id = None
    ctx_size = 4096
    try:
        st, body, _ = _hub_request("GET", "/api/v1/models/status", timeout=4.0)
        if st == 200:
            am = (json.loads(body.decode("utf-8", errors="replace")).get("active_model") or {})
            mp = str(am.get("model_path") or "")
            if mp:
                active_id = Path(mp.replace("\\", "/")).stem
            if am.get("ctx_size"):
                ctx_size = max(1024, int(am["ctx_size"]))
    except Exception:
        pass
    status, body, _ = _hub_request("GET", "/v1/models", timeout=6.0)
    if status != 200:
        raise RuntimeError(f"Hub /v1/models returned HTTP {status}")
    obj = json.loads(body.decode("utf-8", errors="replace"))
    models = [str(item.get("id")) for item in (obj.get("data") or []) if item.get("id")]
    if active_id and active_id in models:
        models.remove(active_id)
        models.insert(0, active_id)
    return models, ctx_size


def _get_hub_models() -> list[str]:
    models, _ = _get_hub_info()
    return models


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("Model returned empty response")
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL | re.IGNORECASE).strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    if start == -1:
        raise ValueError("No JSON object found in model output")
    dec = json.JSONDecoder()
    obj, _ = dec.raw_decode(txt[start:])
    if not isinstance(obj, dict):
        raise ValueError("Parsed JSON root is not an object")
    return obj


def _call_hub_json(messages: list[dict[str, str]], model: str, max_tokens: int = 1200) -> dict[str, Any]:
    base_payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "stream": False,
        "response_format": {"type": "json_object"},
        "reasoning_budget": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    status, body, _ = _hub_request("POST", "/v1/chat/completions", base_payload, timeout=180.0)
    if status in (400, 422):
        # Retry without optional hints for llama.cpp builds or models that reject them.
        fallback_payload = dict(base_payload)
        for opt in ("response_format", "reasoning_budget", "chat_template_kwargs"):
            fallback_payload.pop(opt, None)
        status, body, _ = _hub_request("POST", "/v1/chat/completions", fallback_payload, timeout=180.0)
    if status != 200:
        msg = body.decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Hub /v1/chat/completions HTTP {status}: {msg}")
    parsed = json.loads(body.decode("utf-8", errors="replace"))
    msg_obj = ((parsed.get("choices") or [{}])[0]).get("message") or {}
    content = msg_obj.get("content") or ""
    if not content.strip() and msg_obj.get("reasoning_content"):
        content = msg_obj.get("reasoning_content") or ""
    return _extract_json_object(content)


def _extract_file_text(filename: str, content_b64: str) -> str:
    raw = base64.b64decode(content_b64)
    ext = Path(filename or "note.txt").suffix.lower()
    if ext in (".md", ".txt", ".csv", ".tsv", ".json", ".log"):
        return raw.decode("utf-8", errors="replace")[:24000]
    if ext == ".pdf":
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            with tempfile.NamedTemporaryFile(suffix=".pdf") as tf:
                tf.write(raw)
                tf.flush()
                proc = subprocess.run([pdftotext, tf.name, "-"], capture_output=True, text=True, timeout=30)
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout[:24000]
        try:
            from pypdf import PdfReader  # type: ignore
            reader = PdfReader(io.BytesIO(raw))
            text = "\n\n".join((p.extract_text() or "") for p in reader.pages[:40])
            if text.strip():
                return text[:24000]
        except Exception:
            pass
        raise RuntimeError(
            "PDF text extraction requires `pdftotext` or `pypdf` on your computer. "
            "Export notes as .md/.txt or install pypdf (`pip install pypdf`)."
        )
    raise RuntimeError(f"Unsupported file type `{ext}`. Use .md, .txt, .csv, .json, or .pdf.")


_LAYOUT_SCHEMAS: dict[str, str] = {
    "title_hero": '{"layout":"title_hero","title":"...","subtitle":"...","speaker_notes":"..."}',
    "kpi_metrics": '{"layout":"kpi_metrics","title":"Short unique slide title","subtitle":"...","metrics":[{"value":"...","label":"...","sub":"..."}],"speaker_notes":"..."}',
    "two_column": '{"layout":"two_column","title":"Short unique slide title","left_title":"...","left_bullets":["..."],"right_title":"...","right_bullets":["..."],"speaker_notes":"..."}',
    "chart_insights": '{"layout":"chart_insights","title":"Short unique slide title","chart_title":"...","chart_unit":"%","chart_bars":[{"label":"...","value":44}],"bullets":["..."],"speaker_notes":"..."}',
    "evidence_table": '{"layout":"evidence_table","title":"Short unique slide title","table_headers":["...","...","..."],"table_rows":[["...","...","..."]],"speaker_notes":"..."}',
    "timeline": '{"layout":"timeline","title":"Short unique slide title","steps":[{"phase":"...","title":"...","detail":"..."}],"speaker_notes":"..."}',
    "takeaways": '{"layout":"takeaways","title":"Short unique slide title","subtitle":"...","bullets":["..."],"speaker_notes":"..."}',
}

_DENSE_LAYOUTS = {"chart_insights", "evidence_table"}


def _plan_layouts(n_slides: int) -> list[str]:
    if n_slides <= 4:
        return ["title_hero", "kpi_metrics", "two_column", "takeaways"][:n_slides]
    middle = ["kpi_metrics", "two_column", "chart_insights", "evidence_table", "timeline"]
    picked = middle[: max(0, n_slides - 2)]
    while len(picked) < n_slides - 2:
        picked.append("two_column" if len(picked) % 2 else "kpi_metrics")
    return ["title_hero", *picked, "takeaways"]


def _unwrap_slides(raw_slides: Any) -> list[dict[str, Any]]:
    """Accept flat slide dicts and unwrap nested `{layout_name: {...}}` shapes."""
    out: list[dict[str, Any]] = []
    if not isinstance(raw_slides, list):
        return out
    for item in raw_slides:
        if not isinstance(item, dict):
            continue
        if item.get("layout") in VALID_LAYOUTS:
            out.append(item)
            continue
        nested_keys = [k for k, v in item.items() if k in VALID_LAYOUTS and isinstance(v, dict)]
        if nested_keys:
            for k in nested_keys:
                slide_obj = dict(item[k])
                slide_obj.setdefault("layout", k)
                out.append(slide_obj)
            continue
        out.append(item)
    return out


def _group_batches(planned: list[str], ctx_size: int) -> list[list[str]]:
    if ctx_size <= 3072:
        # Isolate dense structured layouts so reasoning models keep full output budget.
        batches: list[list[str]] = []
        buf: list[str] = []
        for lay in planned:
            if lay in _DENSE_LAYOUTS:
                if buf:
                    batches.append(buf)
                    buf = []
                batches.append([lay])
            else:
                buf.append(lay)
                if len(buf) >= 3:
                    batches.append(buf)
                    buf = []
        if buf:
            batches.append(buf)
        return batches
    batches = []
    idx = 0
    while idx < len(planned):
        step = 3 if (idx == 0 and len(planned) >= 5) else 2
        batches.append(planned[idx : idx + step])
        idx += step
    return batches


def _generate_slide_batch(
    layouts: list[str],
    source_text: str,
    deck_title: str,
    audience: str,
    include_meta: bool,
    model: str,
    max_tokens: int,
    compact_single: bool = False,
) -> dict[str, Any]:
    templates = ",".join(_LAYOUT_SCHEMAS[l] for l in layouts)
    if compact_single and len(layouts) == 1:
        system_prompt = (
            "Emit ONLY 1 minified JSON slide right away (no markdown). "
            "Think very briefly (1 line max). Use facts from SOURCE. "
            f'Return {{"slides":[{templates}]}}.'
        )
    else:
        meta_prefix = '"title":"...","subtitle":"...",' if include_meta else ""
        system_prompt = (
            "Output ONLY compact minified JSON (no markdown). "
            "Think very briefly (1-2 lines max) then emit JSON immediately. "
            "Use facts from SOURCE. "
            f'Return {{{meta_prefix}"slides":[{templates}]}} matching those exact slide templates in order.'
        )
    header_line = (
        f"Audience: {audience}. Title: {deck_title or 'Auto'}."
        if include_meta
        else f"Audience: {audience}. Deck context: {deck_title or 'Brief'} (write a unique headline for this slide)."
    )
    user_prompt = (
        f"{header_line}\n"
        "SOURCE:\n"
        + source_text[:2200]
    )
    return _call_hub_json(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        model=model,
        max_tokens=max_tokens,
    )


def _generate_deck_via_hub(
    source_text: str,
    deck_title: str,
    audience: str,
    theme: str,
    slide_count: int,
    model_override: str | None = None,
) -> tuple[dict[str, Any], str]:
    models, ctx_size = _get_hub_info()
    if not models:
        raise RuntimeError("No model reported by Hub. Load a model in your Hub Model Library first.")
    model = model_override if model_override in models else models[0]
    n_slides = max(4, min(10, int(slide_count)))
    planned = _plan_layouts(n_slides)

    # Larger context windows generate in one fast shot; fall back to batched mode on truncation.
    if ctx_size > 4096 and n_slides <= 8:
        try:
            raw_deck = _generate_slide_batch(
                planned, source_text[:6000], deck_title, audience, include_meta=True, model=model, max_tokens=2400
            )
            unwrapped = _unwrap_slides(raw_deck.get("slides"))
            if len(unwrapped) >= n_slides:
                raw_deck["slides"] = unwrapped
                raw_deck["audience"] = audience
                raw_deck["theme"] = theme
                norm = normalize_deck(raw_deck, fallback_title=deck_title or "Executive Briefing", theme=theme)
                return norm, model
        except (ValueError, json.JSONDecodeError):
            pass

    batches = _group_batches(planned, ctx_size)
    collected: list[dict[str, Any]] = []
    final_title = deck_title or "Executive Briefing"
    final_subtitle = audience
    per_batch_max = max(850, min(1350, ctx_size - 650))

    for bi, batch_layouts in enumerate(batches):
        batch_slides: list[dict[str, Any]] = []
        try:
            part = _generate_slide_batch(
                batch_layouts,
                source_text,
                final_title,
                audience,
                include_meta=(bi == 0),
                model=model,
                max_tokens=per_batch_max,
                compact_single=(len(batch_layouts) == 1),
            )
            if bi == 0:
                if part.get("title"):
                    final_title = str(part["title"])
                if part.get("subtitle"):
                    final_subtitle = str(part["subtitle"])
            batch_slides = _unwrap_slides(part.get("slides"))
            if not batch_slides and part.get("layout") in VALID_LAYOUTS:
                batch_slides = [part]
        except (ValueError, json.JSONDecodeError):
            if len(batch_layouts) == 1:
                raise
            batch_slides = []

        if len(batch_slides) < len(batch_layouts):
            if len(batch_layouts) == 1:
                raise ValueError(f"Model returned no slide for layout '{batch_layouts[0]}'")
            existing_by_layout: dict[str, dict[str, Any]] = {}
            for s in batch_slides:
                lay = str(s.get("layout") or "")
                if lay and lay not in existing_by_layout:
                    existing_by_layout[lay] = s
            rebuilt: list[dict[str, Any]] = []
            for lay in batch_layouts:
                if lay in existing_by_layout:
                    rebuilt.append(existing_by_layout[lay])
                    continue
                single = _generate_slide_batch(
                    [lay],
                    source_text,
                    final_title,
                    audience,
                    include_meta=False,
                    model=model,
                    max_tokens=per_batch_max,
                    compact_single=True,
                )
                one = _unwrap_slides(single.get("slides"))
                if not one and isinstance(single, dict) and single.get("layout") in VALID_LAYOUTS:
                    one = [single]
                if not one:
                    raise ValueError(f"Model returned no slide for layout '{lay}' on retry")
                rebuilt.append(one[0])
            batch_slides = rebuilt

        collected.extend(batch_slides[: len(batch_layouts)])

    raw_deck = {
        "title": final_title,
        "subtitle": final_subtitle,
        "audience": audience,
        "theme": theme,
        "slides": collected,
    }
    norm = normalize_deck(raw_deck, fallback_title=deck_title or "Executive Briefing", theme=theme)
    return norm, model


def _regenerate_single_slide(slide: dict[str, Any], instruction: str, source_text: str, model_override: str | None = None) -> dict[str, Any]:
    models = _get_hub_models()
    if not models:
        raise RuntimeError("No model reported by Hub.")
    model = model_override if model_override in models else models[0]
    sys_msg = (
        "Rewrite this single presentation slide cleanly based on the user's instruction and source notes. "
        "Keep headlines <= 10 words and bullets concise. Do NOT invent numbers. "
        "Return ONLY one valid JSON slide object keeping valid keys (`layout`, `kicker`, `title`, `subtitle`, "
        "`bullets`, `metrics`, `left_title`, `left_bullets`, `right_title`, `right_bullets`, `chart_title`, "
        "`chart_unit`, `chart_bars`, `table_headers`, `table_rows`, `steps`, `citation`, `speaker_notes`)."
    )
    usr_msg = (
        f"INSTRUCTION: {instruction or 'Tighten copy for executives and sharpen the headline.'}\n\n"
        f"CURRENT SLIDE JSON:\n{json.dumps(slide, indent=2)}\n\n"
        f"SOURCE EXCERPT:\n{source_text[:4000]}"
    )
    raw = _call_hub_json(
        [{"role": "system", "content": sys_msg}, {"role": "user", "content": usr_msg}],
        model=model,
        max_tokens=900,
    )
    return normalize_deck({"title": raw.get("title") or "Slide", "slides": [raw]})["slides"][0]


class SlideStudioHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[slide-studio] {fmt % args}\n")

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length > 25_000_000:
            raise ValueError("Payload too large")
        body = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            raw = INDEX_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/health":
            try:
                models = _get_hub_models()
                self._send_json(200, {
                    "ok": True,
                    "hub_url": _HUB_URL,
                    "models": models,
                    "active_model": models[0] if models else None,
                    "themes": {k: v["name"] for k, v in THEMES.items()},
                })
            except Exception as exc:
                self._send_json(200, {
                    "ok": False,
                    "hub_url": _HUB_URL,
                    "models": [],
                    "active_model": None,
                    "error": str(exc),
                    "themes": {k: v["name"] for k, v in THEMES.items()},
                })
            return
        if path == "/api/samples":
            self._send_json(200, {"samples": SAMPLES})
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json(400, {"error": f"Invalid JSON: {exc}"})
            return

        try:
            if path == "/api/extract":
                text = _extract_file_text(str(body.get("filename") or ""), str(body.get("content_b64") or ""))
                self._send_json(200, {"ok": True, "text": text, "chars": len(text)})
                return

            if path == "/api/generate":
                src = str(body.get("source_text") or "").strip()
                if not src:
                    self._send_json(400, {"error": "Add source notes or load a sample brief first."})
                    return
                deck, model_used = _generate_deck_via_hub(
                    source_text=src,
                    deck_title=str(body.get("title") or "").strip(),
                    audience=str(body.get("audience") or "Executive Brief").strip(),
                    theme=str(body.get("theme") or "obsidian").strip(),
                    slide_count=int(body.get("slide_count") or 7),
                    model_override=str(body.get("model") or "").strip() or None,
                )
                self._send_json(200, {"ok": True, "deck": deck, "model_used": model_used})
                return

            if path == "/api/regenerate-slide":
                slide = body.get("slide") or {}
                updated = _regenerate_single_slide(
                    slide=slide,
                    instruction=str(body.get("instruction") or "").strip(),
                    source_text=str(body.get("source_text") or ""),
                    model_override=str(body.get("model") or "").strip() or None,
                )
                self._send_json(200, {"ok": True, "slide": updated})
                return

            if path == "/api/export/pptx":
                deck = normalize_deck(body.get("deck") or body)
                data = build_pptx_bytes(deck)
                fname = f"{_slugify(deck['title'])}.pptx"
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.presentationml.presentation")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/api/export/html":
                deck = normalize_deck(body.get("deck") or body)
                html_str = build_html_deck(deck)
                data = html_str.encode("utf-8")
                fname = f"{_slugify(deck['title'])}.html"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/api/rehearse":
                text = str(body.get("text") or "").strip()[:900]
                if not text:
                    self._send_json(400, {"error": "No speaker notes to rehearse."})
                    return
                status, audio_bytes, ctype = _hub_request(
                    "POST",
                    "/v1/audio/speech",
                    {"input": text, "voice": str(body.get("voice") or "am_fenrir"), "response_format": "wav"},
                    timeout=90.0,
                )
                if status != 200:
                    msg = audio_bytes.decode("utf-8", errors="replace")[:200]
                    self._send_json(503, {"error": f"Built-in local voice is not enabled on this Hub yet (HTTP {status}: {msg})."})
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(audio_bytes)))
                self.end_headers()
                self.wfile.write(audio_bytes)
                return

            self._send_json(404, {"error": "Not found"})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})


def main() -> int:
    global _HUB_URL
    ap = argparse.ArgumentParser(description="RAMDeck Slide Studio (Zero-Backend-Change Add-on)")
    ap.add_argument("--hub", default="http://ramdeck.local:8420", help="RAMDeck Hub base URL")
    ap.add_argument("--host", default="127.0.0.1", help="Local bind host")
    ap.add_argument("--port", type=int, default=8771, help="Local HTTP port")
    args = ap.parse_args()
    _HUB_URL = args.hub.rstrip("/")
    srv = ThreadingHTTPServer((args.host, args.port), SlideStudioHandler)
    print(f"RAMDeck Slide Studio running at http://{args.host}:{args.port} -> Hub {_HUB_URL}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
