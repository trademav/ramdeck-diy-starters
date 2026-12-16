#!/usr/bin/env python3
"""Zero-dependency RAMDeck DIY — "Blackout Bunker Oracle" (Offline Emergency RAG & Voice Companion).

Enforces local/private Hub routing ONLY (zero external internet calls).
Indexes local markdown field manuals in `./manuals/`, grounds local LLM answers with verbatim
source verification, and renders calm spoken instructions via shipped Kokoro `/v1/audio/speech`.
Stores runs strictly locally inside `./runs/` (zero Hub SD writes).
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import mimetypes
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse
import urllib.request

HERE = Path(__file__).resolve().parent
MANUALS_DIR = HERE / "manuals"
RUNS_DIR = HERE / "runs"
AUDIO_DIR = RUNS_DIR / "latest_audio"
LATEST_JSON = RUNS_DIR / "latest_bunker.json"
INDEX_HTML = HERE / "index.html"

DEMO_QUERIES: list[dict[str, str]] = [
    {
        "id": "water",
        "label": "Cloudy Water + 6% Bleach",
        "wav": "case_01_water.wav",
        "query": "Our power is out and the tap water is cloudy. How do I safely disinfect 1 gallon with 6% unscented bleach?",
    },
    {
        "id": "generator",
        "label": "Portable Generator Placement",
        "wav": "case_02_generator.wav",
        "query": "Where can I safely run our portable gas generator during a storm blackout, and how do I refuel it?",
    },
    {
        "id": "bleeding",
        "label": "Severe Arm Bleeding / Tourniquet",
        "wav": "case_03_bleeding.wav",
        "query": "Someone has severe arm bleeding that won't stop with direct pressure and cell service is dead. Where does a tourniquet go?",
    },
]

_STATE_LOCK = threading.Lock()
_LIVE_STATE: dict[str, Any] = {
    "status": "idle",
    "hub_display": "ramdeck.local:8420",
    "wan_calls": 0,
    "model_id": "",
    "manuals_count": 0,
    "chunks_count": 0,
    "cases": [],
    "error": "",
}


def _assert_private_hub(hub_url: str) -> None:
    parsed = urlparse(hub_url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Invalid Hub URL")
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or (int(ip) >> 22 == 0x1910):  # RFC1918, loopback, RFC6598 CGNAT
            return
    except ValueError:
        pass
    raise ValueError(f"Blackout Bunker blocks external hosts ({host}); use local/LAN Hub only.")


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: float = 120.0) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_bytes(url: str, payload: dict[str, Any], timeout: float = 90.0) -> bytes:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _detect_active_model(hub_url: str) -> str:
    base = hub_url.rstrip("/")
    try:
        ws = _http_json(f"{base}/api/v1/workshop/status", timeout=10.0)
        m = str(ws.get("active_model") or "").strip()
        if m:
            return m
    except Exception:
        pass
    try:
        ms = _http_json(f"{base}/v1/models", timeout=10.0)
        items = ms.get("data") or []
        if items:
            return str(items[0].get("id") or "default")
    except Exception:
        pass
    return "default"


def load_manual_chunks() -> tuple[int, list[dict[str, str]]]:
    files = sorted(MANUALS_DIR.glob("*.md"))
    chunks: list[dict[str, str]] = []
    for fp in files:
        text = fp.read_text(encoding="utf-8")
        doc_title = ""
        cur_sec = "General"
        buf: list[str] = []
        for raw_ln in text.splitlines():
            s = raw_ln.strip()
            if s.startswith("# ") and not doc_title:
                doc_title = s[2:].strip()
            elif s.startswith("## "):
                if buf:
                    chunks.append({"file": fp.name, "doc": doc_title or fp.stem, "section": cur_sec, "body": "\n".join(buf).strip()})
                    buf = []
                cur_sec = s[3:].strip()
            elif s:
                buf.append(s)
        if buf:
            chunks.append({"file": fp.name, "doc": doc_title or fp.stem, "section": cur_sec, "body": "\n".join(buf).strip()})
    return len(files), chunks


def _tokenize(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for t in toks:
        # lightweight normalization so plural/gerund forms align cleanly
        for suf in ("ing", "tion", "ed", "s"):
            if len(t) > 5 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        out.append(t)
    return out


def retrieve_chunks(query: str, chunks: list[dict[str, str]], top_k: int = 2) -> list[dict[str, Any]]:
    q_toks = _tokenize(query)
    if not chunks:
        return []
    df: dict[str, int] = {}
    doc_toks_list: list[list[str]] = []
    for ch in chunks:
        toks = _tokenize(ch["section"] + " " + ch["section"] + " " + ch["body"])
        doc_toks_list.append(toks)
        for u in set(toks):
            df[u] = df.get(u, 0) + 1
    n_docs = len(chunks)
    scored: list[tuple[float, dict[str, str]]] = []
    for ch, d_toks in zip(chunks, doc_toks_list):
        if not d_toks:
            continue
        score = 0.0
        counts: dict[str, int] = {}
        for t in d_toks:
            counts[t] = counts.get(t, 0) + 1
        for qt in q_toks:
            if qt in counts:
                idf = math.log((n_docs + 1) / (df.get(qt, 0) + 0.5)) + 0.5
                score += idf * (1.0 + math.log(counts[qt]))
        scored.append((score, ch))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {**ch, "score": round(sc, 2)}
        for sc, ch in scored[:top_k]
    ]


def _parse_json_obj(raw_text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if "```" in cleaned:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    parsed = json.loads(m.group(0) if m else cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _clean_tts_text(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"\1 percent", s)
    s = re.sub(r"\bNEVER\b", "never", s)
    s = re.sub(r"\bDO NOT\b", "do not", s)
    return s


def ask_bunker_oracle(hub_url: str, model_id: str, query: str, chunks: list[dict[str, str]], wav_name: str | None = None) -> dict[str, Any]:
    _assert_private_hub(hub_url)
    top_chunks = retrieve_chunks(query, chunks, top_k=2)
    context_block = "\n\n".join(
        f"[SOURCE FILE: {c['file']} | SECTION: {c['section']}]\n{c['body']}"
        for c in top_chunks
    )

    sys_prompt = (
        "You are an offline emergency preparedness assistant operating with ZERO internet access.\n"
        "CRITICAL GROUNDING RULES:\n"
        "1. Answer STRICTLY using ONLY facts, quantities, ratios, distances, and warnings from the VERIFIED OFFLINE EXCERPTS below.\n"
        "2. Preserve EVERY exact critical number (drops, minutes, feet, inches, percentages, turns) faithfully.\n"
        "3. Respond STRICTLY with raw JSON ONLY (no markdown fences):\n"
        '{"headline": "<4-8 word direct action title>", '
        '"steps": ["<step 1 with exact numbers>", "<step 2>", "<step 3>", "<step 4 if applicable>"], '
        '"critical_warning": "<1 short bold life-safety warning directly from the manual>", '
        '"spoken_summary": "<2 calm spoken sentences, MAX 34 words total, stating the exact numbers cleanly>", '
        '"source_file": "<exact source file name>", '
        '"source_section": "<exact section title>"}'
    )
    user_prompt = f"VERIFIED OFFLINE EXCERPTS:\n{context_block}\n\nEMERGENCY QUESTION:\n{query}"

    base = hub_url.rstrip("/")
    parsed: dict[str, Any] = {}
    t_total = 0.0
    p_tok = c_tok = 0
    prompt = user_prompt
    for attempt in range(3):
        t0 = time.perf_counter()
        try:
            resp = _http_json(
                f"{base}/v1/chat/completions",
                {
                    "model": model_id,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": 520,
                    "temperature": 0.15 if attempt == 0 else 0.05,
                },
                timeout=120.0,
            )
            t_total += time.perf_counter() - t0
            usage = resp.get("usage") or {}
            p_tok += int(usage.get("prompt_tokens") or 0)
            c_tok += int(usage.get("completion_tokens") or 0)
            raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            parsed = _parse_json_obj(raw)
            if parsed.get("steps") and parsed.get("spoken_summary"):
                break
        except Exception as exc:
            prompt = user_prompt + f"\n\n[RETRY ({exc}): Output VALID raw JSON object only.]"

    steps = [str(x).strip() for x in (parsed.get("steps") or []) if str(x).strip()]
    spoken = str(parsed.get("spoken_summary") or "").strip()
    if not steps or not spoken:
        raise RuntimeError(f"Oracle failed to produce valid grounded JSON for: {query}")

    audio_url = ""
    if wav_name:
        AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        wb = _http_bytes(
            f"{base}/v1/audio/speech",
            {"input": _clean_tts_text(spoken), "voice": "am_fenrir", "response_format": "wav"},
            timeout=90.0,
        )
        (AUDIO_DIR / wav_name).write_bytes(wb)
        audio_url = f"/audio/{wav_name}"

    primary_src = top_chunks[0] if top_chunks else {"file": "", "section": "", "body": ""}
    return {
        "query": query,
        "headline": str(parsed.get("headline") or primary_src["section"]).replace("**", "").strip(),
        "steps": [s.replace("**", "") for s in steps],
        "critical_warning": str(parsed.get("critical_warning") or "").replace("**", "").strip(),
        "spoken_summary": spoken,
        "source_file": str(parsed.get("source_file") or primary_src["file"]).strip(),
        "source_section": str(parsed.get("source_section") or primary_src["section"]).strip(),
        "source_excerpt": primary_src["body"],
        "audio_url": audio_url,
        "tokens": p_tok + c_tok,
        "wall_sec": round(t_total, 2),
        "tok_per_sec": round(c_tok / max(0.05, t_total), 1),
    }


def run_live_demo(*, hub_url: str) -> dict[str, Any]:
    _assert_private_hub(hub_url)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    for old in AUDIO_DIR.glob("*.wav"):
        old.unlink(missing_ok=True)

    manuals_count, chunks = load_manual_chunks()
    model_id = _detect_active_model(hub_url)
    cases_out: list[dict[str, Any]] = []

    with _STATE_LOCK:
        _LIVE_STATE.update(
            {
                "status": "running",
                "hub_display": "ramdeck.local:8420",
                "wan_calls": 0,
                "model_id": model_id,
                "manuals_count": manuals_count,
                "chunks_count": len(chunks),
                "cases": [],
                "error": "",
            }
        )

    for idx, item in enumerate(DEMO_QUERIES, start=1):
        res = ask_bunker_oracle(hub_url, model_id, item["query"], chunks, wav_name=item["wav"])
        res["id"] = item["id"]
        res["case_num"] = idx
        res["label"] = item["label"]
        cases_out.append(res)

    payload = {
        "status": "completed",
        "hub_display": "ramdeck.local:8420",
        "wan_calls": 0,
        "model_id": model_id,
        "manuals_count": manuals_count,
        "chunks_count": len(chunks),
        "cases": cases_out,
        "error": "",
    }
    LATEST_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    with _STATE_LOCK:
        _LIVE_STATE.update(payload)
    return payload


def load_latest() -> dict[str, Any] | None:
    if LATEST_JSON.exists():
        return json.loads(LATEST_JSON.read_text(encoding="utf-8"))
    return None


def make_handler(hub_url: str):
    manuals_count, chunks = load_manual_chunks()

    class BunkerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, obj: Any, code: int = 200) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                raw = INDEX_HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if parsed.path == "/api/status":
                self._send_json(
                    {
                        "ok": True,
                        "hub_display": "ramdeck.local:8420",
                        "wan_calls": 0,
                        "manuals_count": manuals_count,
                        "chunks_count": len(chunks),
                        "active_model": _detect_active_model(hub_url),
                    }
                )
                return
            if parsed.path == "/api/bunker/state":
                with _STATE_LOCK:
                    snap = json.loads(json.dumps(_LIVE_STATE))
                if snap.get("status") == "idle":
                    latest = load_latest()
                    if latest:
                        self._send_json(latest)
                        return
                self._send_json(snap)
                return
            if parsed.path.startswith("/audio/"):
                fp = AUDIO_DIR / Path(parsed.path).name
                if not fp.exists() or not fp.is_file():
                    self.send_error(404)
                    return
                raw = fp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mimetypes.guess_type(str(fp))[0] or "audio/wav")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/bunker/ask":
                clen = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen else {}
                query = str(body.get("query") or "").strip()
                if not query:
                    self._send_json({"error": "Empty query"}, code=400)
                    return
                model_id = _detect_active_model(hub_url)
                res = ask_bunker_oracle(hub_url, model_id, query, chunks, wav_name="custom_query.wav")
                res["id"] = "custom"
                res["case_num"] = 0
                res["label"] = "Custom Query"
                self._send_json(res)
                return
            self.send_error(404)

    return BunkerHandler


def main() -> None:
    ap = argparse.ArgumentParser(description='RAMDeck DIY — "Blackout Bunker Oracle" Offline Emergency Field Guide')
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8768)
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--run-demo", action="store_true", help="Run all 3 emergency RAG + Kokoro scenarios and exit")
    args = ap.parse_args()

    _assert_private_hub(args.hub)
    if args.run_demo:
        res = run_live_demo(hub_url=args.hub)
        print(
            json.dumps(
                {
                    "model_id": res["model_id"],
                    "wan_calls": res["wan_calls"],
                    "manuals_count": res["manuals_count"],
                    "chunks_count": res["chunks_count"],
                    "cases": [
                        {
                            "id": c["id"],
                            "headline": c["headline"],
                            "source": f"{c['source_file']} -> {c['source_section']}",
                            "tokens": c["tokens"],
                            "tok_per_sec": c["tok_per_sec"],
                            "spoken_summary": c["spoken_summary"],
                        }
                        for c in res["cases"]
                    ],
                },
                indent=2,
            )
        )
        return

    latest = load_latest()
    if latest:
        with _STATE_LOCK:
            _LIVE_STATE.update(latest)

    srv = ThreadingHTTPServer((args.host, args.port), make_handler(args.hub))
    print(f"RAMDeck Blackout Bunker Oracle running at http://{args.host}:{args.port} (Hub: {args.hub})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
