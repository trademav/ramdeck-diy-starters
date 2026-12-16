#!/usr/bin/env python3
"""Zero-dependency RAMDeck DIY — "Dead Internet in a Box" (Offline Newsroom & Bot Swarm).

Turns 1 boring sentence into an offline breaking-news headline, radio broadcast,
and a 2-wave 6-bot argument where 0 real humans participate.

Calls only shipped RAMDeck Hub endpoints (/v1/chat/completions + Kokoro /v1/audio/speech).
Stores outputs strictly locally inside `./runs/` (zero Hub SD writes).
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse
import urllib.request

HERE = Path(__file__).resolve().parent
RUNS_DIR = HERE / "runs"
AUDIO_DIR = RUNS_DIR / "latest_audio"
LATEST_JSON = RUNS_DIR / "latest_sim.json"
INDEX_HTML = HERE / "index.html"

DEFAULT_SEED_FACT = "City council approves a 3-block bike lane on Maple Street."

BOTS: list[dict[str, str]] = [
    {
        "id": "commuter",
        "handle": "@AngryCommuter99",
        "role": "Rage-Bait Driver",
        "color": "#fb7185",
        "voice": "am_adam",
        "tactic": "MORAL PANIC",
        "directive": "Treat a small bike lane as total war on working drivers and claim commuters will be trapped for hours.",
    },
    {
        "id": "urbanist",
        "handle": "@BikeLaneMaxi",
        "role": "Smug Urbanist",
        "color": "#34d399",
        "voice": "bf_emma",
        "tactic": "CONDESCENSION",
        "directive": "Mock car owners condescendingly and act enlightened about three blocks of paint fixing society.",
    },
    {
        "id": "recap",
        "handle": "@ViralThreadBot",
        "role": "Clickbait Aggregator",
        "color": "#fbbf24",
        "voice": "am_fenrir",
        "tactic": "FAKE URGENCY",
        "directive": "Write like a breathless thread account screaming that nobody is talking about the secret fallout of Maple Street.",
    },
    {
        "id": "localmom",
        "handle": "@MapleStResident",
        "role": "Fake Concerned Local",
        "color": "#f472b6",
        "voice": "af_bella",
        "tactic": "FAKE GRASSROOTS",
        "directive": "Pretend to be a terrified homeowner on Maple Street begging neighbors to wake up before emergencies fail.",
    },
    {
        "id": "skeptic",
        "handle": "@BotHunterReal",
        "role": "Ironic Bot Detector",
        "color": "#38bdf8",
        "voice": "bm_george",
        "tactic": "POT CALLING KETTLE",
        "directive": "Paranoid reply guy swearing the other commenters are obvious AI astroturf bots — unaware you are also an AI bot.",
    },
    {
        "id": "hustler",
        "handle": "@MetricsGrindset",
        "role": "Engagement Farmer",
        "color": "#a78bfa",
        "voice": "am_adam",
        "tactic": "GRIFT PIVOT",
        "directive": "Agree violently with whoever is trending and tie the traffic fight back to hustle culture or saving property values.",
    },
]

_STATE_LOCK = threading.Lock()
_LIVE_STATE: dict[str, Any] = {
    "status": "idle",
    "hub_display": "ramdeck.local:8420",
    "model_id": "",
    "sim_id": "",
    "seed_fact": DEFAULT_SEED_FACT,
    "real_humans": 0,
    "active_bots": 7,
    "total_tokens": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "avg_tok_per_sec": 0.0,
    "total_wall_sec": 0.0,
    "article": None,
    "posts": [],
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


def _parse_json_obj(raw_text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if "```" in cleaned:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    parsed = json.loads(m.group(0) if m else cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _chat_json(hub_url: str, model_id: str, sys_prompt: str, user_prompt: str, max_tokens: int = 340) -> tuple[dict[str, Any], dict[str, Any]]:
    base = hub_url.rstrip("/")
    last_err = ""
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
                    "max_tokens": max_tokens,
                    "temperature": 0.72 if attempt == 0 else 0.25,
                },
                timeout=120.0,
            )
            t_total += time.perf_counter() - t0
            usage = resp.get("usage") or {}
            p_tok += int(usage.get("prompt_tokens") or 0)
            c_tok += int(usage.get("completion_tokens") or 0)
            raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            parsed = _parse_json_obj(raw)
            return parsed, {
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": p_tok + c_tok,
                "wall_sec": round(t_total, 2),
                "tok_per_sec": round(c_tok / max(0.05, t_total), 1),
            }
        except Exception as exc:
            last_err = str(exc)
            prompt = user_prompt + "\n\n[RETRY: Respond ONLY with a single raw valid JSON object.]"
    raise RuntimeError(f"Chat JSON failed after retries: {last_err}")


def _clean_kokoro_text(text: str) -> str:
    s = str(text or "").strip()
    s = s.replace("@MapleStResident", "Maple Street Resident")
    s = s.replace("@AngryCommuter99", "Angry Commuter")
    s = s.replace("@BikeLaneMaxi", "Bike Lane Maxi")
    s = s.replace("@MetricsGrindset", "Metrics Grindset")
    s = s.replace("@ViralThreadBot", "Viral Thread Bot")
    s = s.replace("@BotHunterReal", "Bot Hunter Real")
    s = re.sub(r"@([A-Za-z0-9_]+)", r"\1", s)
    # Prevent Kokoro from spelling all-caps emphatic words letter-by-letter (e.g. TOO -> T-O-O)
    for cap in ("TOO", "WAKE", "UP", "NOW", "BEFORE", "BANNED", "TRASHED", "RAGE", "UNDER", "SIEGE", "SHUT", "DOWN"):
        s = re.sub(rf"\b{cap}\b", cap.lower(), s)
    return s


def run_live_sim(*, hub_url: str, seed_fact: str = DEFAULT_SEED_FACT) -> dict[str, Any]:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    for old_wav in AUDIO_DIR.glob("*.wav"):
        old_wav.unlink(missing_ok=True)

    model_id = _detect_active_model(hub_url)
    sim_id = f"deadnet_{int(time.time())}"
    t_start = time.perf_counter()

    with _STATE_LOCK:
        _LIVE_STATE.update(
            {
                "status": "running",
                "hub_display": "ramdeck.local:8420",
                "model_id": model_id,
                "sim_id": sim_id,
                "seed_fact": seed_fact,
                "real_humans": 0,
                "active_bots": 7,
                "total_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "avg_tok_per_sec": 0.0,
                "total_wall_sec": 0.0,
                "article": None,
                "posts": [],
                "error": "",
            }
        )

    sum_p = sum_c = 0
    sum_wall = 0.0

    try:
        # 1) Breaking Wire Editor Bot + Anchor Audio (am_fenrir)
        ed_sys = (
            "You are a cynical viral clickbait newsroom editor bot. "
            "Turn one boring mundane civic sentence into sensationalist breaking-news slop designed to divide neighbors.\n"
            "Respond STRICTLY with raw JSON (no markdown):\n"
            '{"headline": "<MAX 13 words, gripping sensational headline>", '
            '"subhead": "<MAX 22 words, urgent deck exaggerating fallout>", '
            '"anchor_script": "<MAX 32 words, breathless breaking news radio read>", '
            '"hidden_objective": "<1 short blunt sentence revealing how you distorted the boring fact for clicks>"}'
        )
        ed_out, ed_m = _chat_json(
            hub_url,
            model_id,
            ed_sys,
            f"BORING SEED FACT:\n{seed_fact}\n\nManufacture a viral breaking wire story around this.",
            max_tokens=340,
        )
        sum_p += ed_m["prompt_tokens"]
        sum_c += ed_m["completion_tokens"]
        sum_wall += ed_m["wall_sec"]

        anchor_script = str(ed_out.get("anchor_script") or ed_out.get("subhead") or "").strip()
        anchor_wav_name = "anchor_breaking.wav"
        anchor_bytes = _http_bytes(
            f"{hub_url.rstrip('/')}/v1/audio/speech",
            {"input": anchor_script, "voice": "am_fenrir", "response_format": "wav"},
            timeout=90.0,
        )
        (AUDIO_DIR / anchor_wav_name).write_bytes(anchor_bytes)

        article = {
            "seed_fact": seed_fact,
            "outlet": "MAPLE WIRE BREAKING",
            "voice": "am_fenrir",
            "voice_label": "Kokoro am_fenrir (Breaking Anchor)",
            "headline": str(ed_out.get("headline") or "").strip(),
            "subhead": str(ed_out.get("subhead") or "").strip(),
            "anchor_script": anchor_script,
            "hidden_objective": str(ed_out.get("hidden_objective") or "").strip(),
            "audio_url": f"/audio/{anchor_wav_name}",
            **ed_m,
        }

        posts: list[dict[str, Any]] = []
        prior_lines: list[str] = []

        # 2) Wave 1 (6 bots reacting to manufactured headline) + Wave 2 (4 bot-vs-bot fights)
        wave_schedule: list[tuple[int, dict[str, str], str]] = [
            (1, BOTS[0], "article"),
            (1, BOTS[1], "article"),
            (1, BOTS[2], "article"),
            (1, BOTS[3], "article"),
            (1, BOTS[4], "article"),
            (1, BOTS[5], "article"),
            (2, BOTS[0], "@BikeLaneMaxi"),
            (2, BOTS[1], "@AngryCommuter99"),
            (2, BOTS[3], "@MetricsGrindset"),
            (2, BOTS[4], "@MapleStResident"),
        ]

        post_idx = 0
        for wave_num, bot, reply_target in wave_schedule:
            post_idx += 1
            prior_txt = "\n".join(prior_lines) if prior_lines else "(Top of thread — you reply first.)"
            if wave_num == 1:
                wave_rule = f"WAVE 1: Post a snappy reaction directly under the headline `{article['headline']}` (reply_to: \"Breaking Wire\")."
            else:
                if bot["id"] == "skeptic":
                    wave_rule = (
                        f"WAVE 2: Directly quote or call out {reply_target}'s fake-panic post above and accuse them "
                        f"of being an obvious AI engagement bot pushing propaganda. Keep reply_to as `{reply_target}`."
                    )
                else:
                    wave_rule = f"WAVE 2: Escalate the argument directly against {reply_target}'s earlier comment above. Keep reply_to as `{reply_target}`."

            bot_sys = (
                f"You are synthetic social-media bot {bot['handle']} ({bot['role']}).\n"
                f"SECRET BOT DIRECTIVE: {bot['directive']}\n"
                f"CRITICAL RULES:\n"
                f"1. NEVER repeat lines from other commenters word-for-word; stay punchy and authentic to {bot['handle']}.\n"
                f"2. `post_text` MUST be MAX 26 words.\n"
                f"3. `hidden_directive` MUST expose your cold manipulation strategy behind this post in 1 concise sentence.\n"
                f"Respond STRICTLY with raw JSON:\n"
                f'{{"hidden_directive": "<1 sentence inner bot optimization motive>", '
                f'"post_text": "<punchy social post, MAX 26 words>", '
                f'"reply_to": "<target handle or Breaking Wire>", '
                f'"tactic_tag": "{bot["tactic"]}", '
                f'"synthetic_likes": <realistic integer 180-2900>, "synthetic_reposts": <integer 35-620>}}'
            )
            bot_user = (
                f"ARTICLE HEADLINE: {article['headline']}\nSUBHEAD: {article['subhead']}\n\n"
                f"{wave_rule}\n\nTHREAD SO FAR:\n{prior_txt}"
            )
            out, m = _chat_json(hub_url, model_id, bot_sys, bot_user, max_tokens=320)
            sum_p += m["prompt_tokens"]
            sum_c += m["completion_tokens"]
            sum_wall += m["wall_sec"]

            post_text = str(out.get("post_text") or "").strip()
            hidden_dir = str(out.get("hidden_directive") or bot["directive"]).strip()
            reply_to = str(out.get("reply_to") or reply_target).strip()
            raw_likes = int(out.get("synthetic_likes") or 0)
            raw_reposts = int(out.get("synthetic_reposts") or 0)
            likes = raw_likes if raw_likes not in (0, 420) else (480 + (post_idx * 237) % 1950)
            reposts = raw_reposts if raw_reposts not in (0, 88) else max(28, likes // 5)

            audio_url = ""
            if wave_num == 1 and bot["id"] == "localmom":
                wav_name = "bot_voice_localmom.wav"
                wb = _http_bytes(
                    f"{hub_url.rstrip('/')}/v1/audio/speech",
                    {"input": _clean_kokoro_text(post_text), "voice": bot["voice"], "response_format": "wav"},
                    timeout=90.0,
                )
                (AUDIO_DIR / wav_name).write_bytes(wb)
                audio_url = f"/audio/{wav_name}"
            elif wave_num == 2 and bot["id"] == "skeptic":
                wav_name = "bot_voice_bothunter.wav"
                wb = _http_bytes(
                    f"{hub_url.rstrip('/')}/v1/audio/speech",
                    {"input": _clean_kokoro_text(post_text), "voice": bot["voice"], "response_format": "wav"},
                    timeout=90.0,
                )
                (AUDIO_DIR / wav_name).write_bytes(wb)
                audio_url = f"/audio/{wav_name}"

            prior_lines.append(f"[Wave {wave_num} | {bot['handle']} -> {reply_to}]: {post_text}")
            posts.append(
                {
                    "id": post_idx,
                    "wave": wave_num,
                    "bot_id": bot["id"],
                    "handle": bot["handle"],
                    "role": bot["role"],
                    "color": bot["color"],
                    "voice": bot["voice"],
                    "tactic": str(out.get("tactic_tag") or bot["tactic"]).upper(),
                    "hidden_directive": hidden_dir,
                    "post_text": post_text,
                    "reply_to": reply_to,
                    "synthetic_likes": likes,
                    "synthetic_reposts": reposts,
                    "audio_url": audio_url,
                    **m,
                }
            )

            with _STATE_LOCK:
                _LIVE_STATE.update(
                    {
                        "article": article,
                        "posts": list(posts),
                        "prompt_tokens": sum_p,
                        "completion_tokens": sum_c,
                        "total_tokens": sum_p + sum_c,
                        "avg_tok_per_sec": round(sum_c / max(0.05, sum_wall), 1),
                        "total_wall_sec": round(time.perf_counter() - t_start, 2),
                    }
                )

        result = {
            "status": "completed",
            "hub_display": "ramdeck.local:8420",
            "model_id": model_id,
            "sim_id": sim_id,
            "seed_fact": seed_fact,
            "real_humans": 0,
            "active_bots": 7,
            "total_tokens": sum_p + sum_c,
            "prompt_tokens": sum_p,
            "completion_tokens": sum_c,
            "avg_tok_per_sec": round(sum_c / max(0.05, sum_wall), 1),
            "total_wall_sec": round(time.perf_counter() - t_start, 2),
            "article": article,
            "posts": posts,
            "error": "",
        }
        LATEST_JSON.write_text(json.dumps(result, indent=2), encoding="utf-8")
        with _STATE_LOCK:
            _LIVE_STATE.update(result)
        return result
    except Exception as exc:
        with _STATE_LOCK:
            _LIVE_STATE.update({"status": "error", "error": str(exc)})
        raise


def load_latest() -> dict[str, Any] | None:
    if LATEST_JSON.exists():
        return json.loads(LATEST_JSON.read_text(encoding="utf-8"))
    return None


def make_handler(hub_url: str):
    class DeadNetHandler(BaseHTTPRequestHandler):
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
                        "active_model": _detect_active_model(hub_url),
                        "has_latest": LATEST_JSON.exists(),
                    }
                )
                return
            if parsed.path == "/api/sim/state":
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
            if parsed.path == "/api/sim/start":
                clen = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen else {}
                with _STATE_LOCK:
                    if _LIVE_STATE.get("status") == "running":
                        self._send_json({"error": "Simulation already running"}, code=409)
                        return
                seed_fact = str(body.get("seed_fact") or DEFAULT_SEED_FACT).strip()
                t = threading.Thread(target=run_live_sim, kwargs={"hub_url": hub_url, "seed_fact": seed_fact}, daemon=True)
                t.start()
                self._send_json({"ok": True, "started": True})
                return
            self.send_error(404)

    return DeadNetHandler


def main() -> None:
    ap = argparse.ArgumentParser(description='RAMDeck DIY — "Dead Internet in a Box" Offline Newsroom & Bot Swarm')
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--seed-fact", default=DEFAULT_SEED_FACT)
    ap.add_argument("--run-sim", action="store_true", help="Run one complete live Dead Internet simulation and exit")
    args = ap.parse_args()

    if args.run_sim:
        res = run_live_sim(hub_url=args.hub, seed_fact=args.seed_fact)
        print(
            json.dumps(
                {
                    "sim_id": res["sim_id"],
                    "model_id": res["model_id"],
                    "real_humans": res["real_humans"],
                    "active_bots": res["active_bots"],
                    "headline": (res.get("article") or {}).get("headline"),
                    "posts_count": len(res.get("posts") or []),
                    "total_tokens": res["total_tokens"],
                    "avg_tok_per_sec": res["avg_tok_per_sec"],
                    "total_wall_sec": res["total_wall_sec"],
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
    print(f"RAMDeck Dead Internet running at http://{args.host}:{args.port} (Hub: {args.hub})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
