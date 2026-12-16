#!/usr/bin/env python3
"""Zero-dependency RAMDeck DIY — "Black Mirror Memory Vault" (Offline Recall & Contradiction Timeline).

Indexes local dated `.md` memory logs in `./memories/` (zero cloud uploads, zero Hub SD writes).
Connects chronological dots and contradictions across months using local LLM + Kokoro `/v1/audio/speech`.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
MEMORIES_DIR = HERE / "memories"
RUNS_DIR = HERE / "runs"
AUDIO_DIR = RUNS_DIR / "latest_audio"
LATEST_JSON = RUNS_DIR / "latest_vault.json"
INDEX_HTML = HERE / "index.html"

SYNONYM_GROUPS: list[set[str]] = [
    {"jaw", "tooth", "teeth", "molar", "dentist", "dental", "clench", "ache", "pain", "ear", "nightguard", "crack"},
    {"roof", "roofing", "apex", "dave", "contractor", "warranty", "quote", "invoice", "surcharge", "flashing"},
    {"cloudsync", "subscription", "cancel", "cancelling", "billing", "charge", "trial", "month", "renew", "debit"},
]

_STOPWORDS: set[str] = {
    "what", "did", "from", "about", "and", "the", "that", "this", "with", "check",
    "have", "has", "how", "much", "might", "anything", "earlier", "year", "ever",
    "finish", "been", "were", "your", "they", "them", "into", "just", "also", "only",
    "more", "some", "very", "when", "where", "which", "while", "would", "could",
    "should", "why", "recently", "recorded", "changed",
}

DEMO_QUERIES: list[dict[str, str]] = [
    {
        "id": "contractor",
        "label": "Contractor Price & Warranty Check",
        "wav": "memory_01_contractor.wav",
        "query": "What did Dave from Apex Roofing originally promise about price and warranty, and what changed by July?",
    },
    {
        "id": "jaw",
        "label": "Recurring Left Jaw Ache Clue",
        "wav": "memory_02_jaw.wav",
        "query": "Why might my left jaw be aching recently? Check anything I recorded earlier this year.",
    },
    {
        "id": "subscription",
        "label": "CloudSync Subscription Drain",
        "wav": "memory_03_subscription.wav",
        "query": "Did I ever finish cancelling CloudSync Pro, and how much has it cost me?",
    },
]

_STATE_LOCK = threading.Lock()
_LIVE_STATE: dict[str, Any] = {
    "status": "idle",
    "hub_display": "ramdeck.local:8420",
    "cloud_uploads": 0,
    "model_id": "",
    "memories_indexed": 0,
    "cases": [],
    "error": "",
}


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


def load_memories() -> list[dict[str, str]]:
    files = sorted(MEMORIES_DIR.glob("*.md"))
    docs: list[dict[str, str]] = []
    for fp in files:
        text = fp.read_text(encoding="utf-8").strip()
        lines = text.splitlines()
        title = lines[0].lstrip("# ").strip() if lines else fp.stem
        body = "\n".join(lines[1:]).strip() if len(lines) > 1 else text
        m_date = re.match(r"(\d{4}-\d{2}-\d{2})", fp.name)
        date_str = m_date.group(1) if m_date else "Unknown"
        low_n = fp.name.lower()
        src_type = "Voice Note" if "_voice_" in low_n else ("Invoice / Receipt" if "_invoice_" in low_n else ("Meeting Note" if "_meeting_" in low_n else "Personal Note"))
        docs.append(
            {
                "file": fp.name,
                "date": date_str,
                "source_type": src_type,
                "title": title,
                "body": body,
            }
        )
    return docs


def _tokenize(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    out: list[str] = []
    for t in toks:
        if t in _STOPWORDS:
            continue
        for suf in ("ing", "tion", "ed", "s"):
            if len(t) > 5 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        if t not in _STOPWORDS:
            out.append(t)
    return out


def _expand_query_tokens(query: str) -> list[str]:
    base_toks = _tokenize(query)
    raw_low = set(re.findall(r"[a-z0-9]+", query.lower()))
    expanded = list(base_toks)
    for grp in SYNONYM_GROUPS:
        if raw_low & grp:
            for w in grp:
                expanded.extend(_tokenize(w))
    return expanded


def retrieve_memories(query: str, docs: list[dict[str, str]], top_k: int = 3) -> list[dict[str, Any]]:
    q_toks = _expand_query_tokens(query)
    if not docs:
        return []
    df: dict[str, int] = {}
    doc_toks_list: list[list[str]] = []
    for d in docs:
        toks = _tokenize(d["title"] + " " + d["body"])
        doc_toks_list.append(toks)
        for u in set(toks):
            df[u] = df.get(u, 0) + 1
    n_docs = len(docs)
    scored: list[tuple[float, dict[str, str]]] = []
    for d, d_toks in zip(docs, doc_toks_list):
        counts: dict[str, int] = {}
        for t in d_toks:
            counts[t] = counts.get(t, 0) + 1
        sc = 0.0
        for qt in set(q_toks):
            if qt in counts:
                idf = math.log((n_docs + 1) / (df.get(qt, 0) + 0.5)) + 0.5
                sc += idf * (1.0 + math.log(counts[qt]))
        scored.append((sc, d))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    top = [{**d, "score": round(sc, 2)} for sc, d in scored[:top_k] if sc > 0.0]
    top.sort(key=lambda item: item["date"])
    return top


def _parse_json_obj(raw_text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if "```" in cleaned:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    parsed = json.loads(m.group(0) if m else cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _strip_stars(val: Any) -> str:
    return str(val or "").replace("**", "").strip()


def _clean_tts_text(text: str) -> str:
    s = _strip_stars(text)
    s = re.sub(
        r"\$([0-9][0-9,]*(?:\.[0-9]+)?)(?=\s+(?:price|cap|fee|plan|monthly|charge|hike|surcharge|bill|cost|warranty)\b)",
        r"\1 dollar",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\$([0-9][0-9,]*(?:\.[0-9]+)?)", r"\1 dollars", s)
    s = re.sub(r"#(\d+)", r"number \1", s)
    return s


def query_memory_vault(hub_url: str, model_id: str, query: str, docs: list[dict[str, str]], wav_name: str | None = None) -> dict[str, Any]:
    retrieved = retrieve_memories(query, docs, top_k=3)
    context_block = "\n\n".join(
        f"[DATE: {m['date']} | FILE: {m['file']} | TYPE: {m['source_type']}]\nTITLE: {m['title']}\n{m['body']}"
        for m in retrieved
    )

    sys_prompt = (
        "You are a private offline personal memory assistant analyzing dated voice transcripts, notes, and receipts.\n"
        "CRITICAL RULES:\n"
        "1. Rely STRICTLY on the dated logs provided below. Cite exact dates, dollar figures, tooth numbers, and promises verbatim.\n"
        "2. Connect clues across different months OR surface contradictions/broken promises explicitly.\n"
        "3. Respond STRICTLY with raw JSON ONLY (no markdown fences, no ** asterisks):\n"
        '{"headline": "<5-9 word clear recall finding>", '
        '"verdict": "<1-2 crisp sentences synthesizing exact dates, amounts, and connections across logs>", '
        '"contradiction_flag": "<1 blunt high-signal callout surfacing the genuine contradiction, unapproved surcharge/warranty drop, or forgotten earlier medical/personal warning (for example, guessing a crooked pillow or sinus pressure in June despite Dr. Patel warning about molar #19 in March)>", '
        '"timeline": [{"date": "YYYY-MM-DD", "file": "<exact filename — include ONLY logs truly relevant to the user question>", "summary": "<1 concise factual line>"}], '
        '"spoken_brief": "<1-2 calm spoken sentences, MAX 24 words, summarizing the exact dates and dollar amounts>"}'
    )
    user_prompt = f"DATED LOCAL MEMORIES (CHRONOLOGICAL):\n{context_block}\n\nUSER QUESTION:\n{query}"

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
                    "max_tokens": 1200,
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
            if parsed.get("verdict") and parsed.get("spoken_brief"):
                break
        except Exception as exc:
            last_err = f"{exc} | raw_tail={raw[-180:]!r}" if 'raw' in locals() else str(exc)
            prompt = user_prompt + f"\n\n[RETRY ({exc}): Respond with valid raw JSON object only.]"

    verdict = _strip_stars(parsed.get("verdict"))
    spoken = _strip_stars(parsed.get("spoken_brief"))
    if not verdict or not spoken:
        raise RuntimeError(f"Vault failed to produce valid grounded JSON for: {query} ({locals().get('last_err', '')})")

    timeline_in = parsed.get("timeline") or []
    timeline_clean = [
        {
            "date": _strip_stars(t.get("date")),
            "file": _strip_stars(t.get("file")),
            "summary": _strip_stars(t.get("summary")),
        }
        for t in timeline_in
        if isinstance(t, dict) and _strip_stars(t.get("summary"))
    ]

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

    return {
        "query": query,
        "headline": _strip_stars(parsed.get("headline")),
        "verdict": verdict,
        "contradiction_flag": _strip_stars(parsed.get("contradiction_flag")),
        "timeline": timeline_clean,
        "spoken_brief": spoken,
        "retrieved_logs": retrieved,
        "audio_url": audio_url,
        "tokens": p_tok + c_tok,
        "wall_sec": round(t_total, 2),
        "tok_per_sec": round(c_tok / max(0.05, t_total), 1),
    }


def run_live_demo(*, hub_url: str) -> dict[str, Any]:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    for old in AUDIO_DIR.glob("*.wav"):
        old.unlink(missing_ok=True)

    docs = load_memories()
    model_id = _detect_active_model(hub_url)
    cases_out: list[dict[str, Any]] = []

    with _STATE_LOCK:
        _LIVE_STATE.update(
            {
                "status": "running",
                "hub_display": "ramdeck.local:8420",
                "cloud_uploads": 0,
                "model_id": model_id,
                "memories_indexed": len(docs),
                "cases": [],
                "error": "",
            }
        )

    for idx, item in enumerate(DEMO_QUERIES, start=1):
        res = query_memory_vault(hub_url, model_id, item["query"], docs, wav_name=item["wav"])
        res["id"] = item["id"]
        res["case_num"] = idx
        res["label"] = item["label"]
        cases_out.append(res)

    payload = {
        "status": "completed",
        "hub_display": "ramdeck.local:8420",
        "cloud_uploads": 0,
        "model_id": model_id,
        "memories_indexed": len(docs),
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
    docs = load_memories()

    class VaultHandler(BaseHTTPRequestHandler):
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
                        "cloud_uploads": 0,
                        "memories_indexed": len(docs),
                        "active_model": _detect_active_model(hub_url),
                    }
                )
                return
            if parsed.path == "/api/vault/state":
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
            if parsed.path == "/api/vault/ask":
                clen = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen else {}
                query = str(body.get("query") or "").strip()
                if not query:
                    self._send_json({"error": "Empty query"}, code=400)
                    return
                model_id = _detect_active_model(hub_url)
                res = query_memory_vault(hub_url, model_id, query, docs, wav_name="custom_memory.wav")
                res["id"] = "custom"
                res["case_num"] = 0
                res["label"] = "Custom Memory Search"
                self._send_json(res)
                return
            self.send_error(404)

    return VaultHandler


def main() -> None:
    ap = argparse.ArgumentParser(description='RAMDeck DIY — "Black Mirror Memory Vault" Offline Recall')
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8769)
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--run-demo", action="store_true", help="Run all 3 live memory replay queries and exit")
    args = ap.parse_args()

    if args.run_demo:
        res = run_live_demo(hub_url=args.hub)
        print(
            json.dumps(
                {
                    "model_id": res["model_id"],
                    "cloud_uploads": res["cloud_uploads"],
                    "memories_indexed": res["memories_indexed"],
                    "cases": [
                        {
                            "id": c["id"],
                            "headline": c["headline"],
                            "contradiction_flag": c["contradiction_flag"],
                            "retrieved_files": [m["file"] for m in c["retrieved_logs"]],
                            "tokens": c["tokens"],
                            "tok_per_sec": c["tok_per_sec"],
                            "spoken_brief": c["spoken_brief"],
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
    print(f"RAMDeck Memory Vault running at http://{args.host}:{args.port} (Hub: {args.hub})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
