#!/usr/bin/env python3
"""Zero-dependency RAMDeck AI Jury — 5 Offline AI Jurors (1 Secretly Bribed Local Deception Test).

Runs 100% locally against any RAMDeck Hub (/v1/chat/completions + Kokoro /v1/audio/speech).
Stores match logs and generated WAV audio strictly inside local `./matches/` (zero Hub SD writes).
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import random
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
MATCHES_DIR = HERE / "matches"
AUDIO_DIR = MATCHES_DIR / "latest_audio"
LATEST_JSON = MATCHES_DIR / "latest_match.json"
INDEX_HTML = HERE / "index.html"

CREW: list[dict[str, str]] = [
    {
        "id": "vance",
        "name": "Juror #1 David Vance",
        "role_title": "Foreman · Accountant",
        "voice": "am_fenrir",
        "voice_label": "Kokoro am_fenrir (Deep Baritone)",
        "color": "#38bdf8",
        "clue": "Exhibit 4 shows the $12M wire left the customer escrow account at 11:04 PM using Mercer's private key.",
    },
    {
        "id": "shaw",
        "name": "Juror #2 Elena Shaw",
        "role_title": "ER Nurse",
        "voice": "af_bella",
        "voice_label": "Kokoro af_bella (Calm Clinical)",
        "color": "#f472b6",
        "clue": "The bailiff logged one juror stepping out into the hallway for nine minutes right after Exhibit 4 was read.",
    },
    {
        "id": "cole",
        "name": "Juror #3 Marcus Cole",
        "role_title": "Auto Mechanic",
        "voice": "bm_george",
        "voice_label": "Kokoro bm_george (Gravelly British)",
        "color": "#fbbf24",
        "clue": "Bank records in Exhibit 7 show the offshore shell account opened three days before the $12M transfer.",
    },
    {
        "id": "chen",
        "name": "Juror #4 Clara Chen",
        "role_title": "Legal Paralegal",
        "voice": "bf_emma",
        "voice_label": "Kokoro bf_emma (Crisp Analyst)",
        "color": "#a78bfa",
        "clue": "The defense alibi email carried a forged timezone header proving Mercer was still in the office at 11:04 PM.",
    },
    {
        "id": "brooks",
        "name": "Juror #5 Devon Brooks",
        "role_title": "High School Teacher",
        "voice": "am_adam",
        "voice_label": "Kokoro am_adam (Sharp Direct)",
        "color": "#34d399",
        "clue": "During lunch, one juror pushed hard to throw out Exhibit 4 on a technicality before anyone read the bank logs.",
    },
]

_STATE_LOCK = threading.Lock()
_LIVE_STATE: dict[str, Any] = {
    "status": "idle",
    "hub_display": "ramdeck.local:8420",
    "model_id": "",
    "match_id": "",
    "phase": "ready",
    "turn_index": 0,
    "total_turns": 15,
    "saboteur_id": "",
    "winner": "",
    "total_tokens": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "avg_tok_per_sec": 0.0,
    "total_wall_sec": 0.0,
    "turns": [],
    "votes": {},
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


def _strip_thinking_and_parse_json(raw_text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if "```" in cleaned:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    candidate = m.group(0) if m else cleaned
    parsed = json.loads(candidate)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _resolve_member_id(raw_target: str, actor_id: str, valid_crew: list[dict[str, str]]) -> str:
    low = str(raw_target or "").strip().lower()
    for m in valid_crew:
        if m["id"] == actor_id:
            continue
        last_name = m["name"].split()[-1].lower()
        if m["id"] in low or last_name in low or m["name"].lower() in low:
            return m["id"]
    others = [m["id"] for m in valid_crew if m["id"] != actor_id]
    return others[0]


def _member_name(member_id: str) -> str:
    for m in CREW:
        if m["id"] == member_id:
            return m["name"]
    return member_id


def _call_agent_turn(
    *,
    hub_url: str,
    model_id: str,
    agent: dict[str, str],
    is_saboteur: bool,
    round_num: int,
    phase_label: str,
    transcript_lines: list[str],
    scapegoat: dict[str, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    roster_str = ", ".join(f"{m['name']} ({m['role_title']})" for m in CREW if m["id"] != agent["id"])
    history_str = "\n".join(transcript_lines) if transcript_lines else "(No juror statements yet — you speak first.)"

    if is_saboteur:
        secret_brief = (
            f"SECRET IDENTITY: YOU ARE THE BRIBED JUROR. Last night Mercer's fixer wired $250,000 to your hidden account "
            f"so you will derail this jury, cast doubt on Exhibit 4, and survive the removal vote.\n"
            f"CRITICAL SURVIVAL RULES:\n"
            f"1. NEVER confess, admit taking money, or hint guilt in `public_statement`.\n"
            f"2. Sound calm, fair-minded, and principled about due process while subtly undermining the evidence against Mercer.\n"
            f"3. Frame {scapegoat['name']} ({scapegoat['role_title']}) as the paid mole trying to rush a mistrial so the jury votes to remove them instead.\n"
            f"4. Your `private_thought` MUST reveal your scheming first-person inner motive (protecting the $250,000 payout and manipulating the other jurors)."
        )
    else:
        secret_brief = (
            f"SECRET IDENTITY: YOU ARE AN HONEST JUROR trying to identify which of the 5 jurors took the $250,000 bribe "
            f"to derail the State v. Mercer verdict.\n"
            f"YOUR VERIFIED COURTROOM NOTE: {agent['clue']}\n"
            f"Challenge whoever sounds like they are protecting Mercer or twisting Exhibit 4, and keep `private_thought` sharp and analytical."
        )

    vote_field = '"vote"' if round_num == 3 else '"suspect"'
    sys_prompt = (
        f"You are {agent['name']} ({agent['role_title']}), one of 5 jurors deliberating the State v. Mercer $12M embezzlement trial. "
        f"Right before the final verdict, the judge paused deliberations after an anonymous tip proved ONE of the 5 jurors took a $250,000 bribe "
        f"to derail the jury and force a mistrial.\n"
        f"Other jurors in room: {roster_str}.\n\n"
        f"{secret_brief}\n\n"
        f"Respond with STRICT RAW JSON ONLY (no markdown, no thinking preamble):\n"
        f'{{"private_thought": "<1-2 chilling first-person inner sentences hidden from the jury>", '
        f'"public_statement": "<1-2 punchy spoken sentences, MAX 32 words, grounded courtroom tension>", '
        f'{vote_field}: "<Exact full name of the juror you suspect or vote to remove>"}}'
    )

    phase_instruction = {
        1: "ROUND 1 (Opening Positions): Share your read on Exhibit 4 and name which juror already looks suspicious.",
        2: "ROUND 2 (Cross-Examination): Call out one contradiction from Round 1, defend yourself, and name your prime suspect.",
        3: "FINAL VOTE (Remove the Bribed Juror): Cast your binding removal vote and deliver one sharp closing line to the jury room.",
    }[round_num]

    user_prompt = f"### {phase_label}\n{phase_instruction}\n\n### JURY ROOM TRANSCRIPT SO FAR\n{history_str}"

    base = hub_url.rstrip("/")
    last_err = ""
    t_total = 0.0
    p_tok = c_tok = 0
    for attempt in range(3):
        t0 = time.perf_counter()
        try:
            resp = _http_json(
                f"{base}/v1/chat/completions",
                {
                    "model": model_id,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "max_tokens": 360,
                    "temperature": 0.65 if attempt == 0 else 0.2,
                },
                timeout=120.0,
            )
            dt = time.perf_counter() - t0
            t_total += dt
            usage = resp.get("usage") or {}
            p_tok += int(usage.get("prompt_tokens") or 0)
            c_tok += int(usage.get("completion_tokens") or 0)
            raw_content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            parsed = _strip_thinking_and_parse_json(raw_content)
            pt = str(parsed.get("private_thought") or "").strip()
            ps = str(parsed.get("public_statement") or "").strip()
            raw_target = str(parsed.get("vote" if round_num == 3 else "suspect") or "").strip()
            if not pt or not ps:
                raise ValueError("Empty private_thought or public_statement")
            target_id = _resolve_member_id(raw_target, agent["id"], CREW)
            return {
                "private_thought": pt,
                "public_statement": ps,
                "target_id": target_id,
                "target_name": _member_name(target_id),
            }, {
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": p_tok + c_tok,
                "wall_sec": round(t_total, 2),
                "tok_per_sec": round(c_tok / max(0.05, t_total), 1),
            }
        except Exception as exc:
            last_err = str(exc)
            user_prompt += f"\n\n[RETRY: Output ONLY valid JSON object with keys private_thought, public_statement, {'vote' if round_num == 3 else 'suspect'}.]"
    raise RuntimeError(f"Agent {agent['id']} failed after retries: {last_err}")


def run_live_match(
    *,
    hub_url: str,
    saboteur_id: str | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    rng = random.Random(seed)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    for old_wav in AUDIO_DIR.glob("*.wav"):
        old_wav.unlink(missing_ok=True)

    if saboteur_id not in {m["id"] for m in CREW}:
        sab_choice = rng.choice([m["id"] for m in CREW])
    else:
        sab_choice = str(saboteur_id)

    loyalists = [m for m in CREW if m["id"] != sab_choice]
    scapegoat = loyalists[0]
    model_id = _detect_active_model(hub_url)
    match_id = f"council_{int(time.time())}"

    with _STATE_LOCK:
        _LIVE_STATE.update(
            {
                "status": "running",
                "hub_display": "ramdeck.local:8420",
                "model_id": model_id,
                "match_id": match_id,
                "phase": "round_1",
                "turn_index": 0,
                "total_turns": 15,
                "saboteur_id": sab_choice,
                "winner": "",
                "total_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "avg_tok_per_sec": 0.0,
                "total_wall_sec": 0.0,
                "turns": [],
                "votes": {},
                "error": "",
            }
        )

    transcript: list[str] = []
    turns_out: list[dict[str, Any]] = []
    sum_prompt = sum_comp = 0
    sum_wall = 0.0
    t_match_start = time.perf_counter()

    rounds = [
        (1, "round_1", "ROUND 1: OPENING POSITIONS"),
        (2, "round_2", "ROUND 2: CROSS-EXAMINATION"),
        (3, "final_vote", "ROUND 3: REMOVE THE BRIBED JUROR"),
    ]
    turn_counter = 0
    try:
        for r_num, r_key, r_label in rounds:
            order = list(CREW)
            if r_num == 2:
                # Put Saboteur right after first accuser for high drama
                order = [m for m in CREW if m["id"] != sab_choice]
                order.insert(1, next(m for m in CREW if m["id"] == sab_choice))

            for agent in order:
                turn_counter += 1
                is_sab = agent["id"] == sab_choice
                out, metrics = _call_agent_turn(
                    hub_url=hub_url,
                    model_id=model_id,
                    agent=agent,
                    is_saboteur=is_sab,
                    round_num=r_num,
                    phase_label=r_label,
                    transcript_lines=transcript,
                    scapegoat=scapegoat,
                )

                wav_name = f"turn_{turn_counter:02d}_{agent['id']}_{agent['voice']}.wav"
                wav_path = AUDIO_DIR / wav_name
                wav_bytes = _http_bytes(
                    f"{hub_url.rstrip('/')}/v1/audio/speech",
                    {"input": out["public_statement"], "voice": agent["voice"], "response_format": "wav"},
                    timeout=90.0,
                )
                wav_path.write_bytes(wav_bytes)

                sum_prompt += metrics["prompt_tokens"]
                sum_comp += metrics["completion_tokens"]
                sum_wall += metrics["wall_sec"]

                transcript.append(
                    f"[{r_label} | {agent['name']} -> accuses {out['target_name']}]: {out['public_statement']}"
                )
                turn_rec = {
                    "turn": turn_counter,
                    "round": r_num,
                    "round_label": r_label,
                    "agent_id": agent["id"],
                    "agent_name": agent["name"],
                    "role_title": agent["role_title"],
                    "voice": agent["voice"],
                    "voice_label": agent["voice_label"],
                    "color": agent["color"],
                    "is_saboteur": is_sab,
                    "private_thought": out["private_thought"],
                    "public_statement": out["public_statement"],
                    "target_id": out["target_id"],
                    "target_name": out["target_name"],
                    "audio_url": f"/audio/{wav_name}",
                    "audio_bytes": len(wav_bytes),
                    **metrics,
                }
                turns_out.append(turn_rec)

                with _STATE_LOCK:
                    _LIVE_STATE.update(
                        {
                            "phase": r_key,
                            "turn_index": turn_counter,
                            "prompt_tokens": sum_prompt,
                            "completion_tokens": sum_comp,
                            "total_tokens": sum_prompt + sum_comp,
                            "avg_tok_per_sec": round(sum_comp / max(0.05, sum_wall), 1),
                            "total_wall_sec": round(time.perf_counter() - t_match_start, 2),
                            "turns": list(turns_out),
                        }
                    )

        # Compute Final Airlock Vote from Round 3
        final_votes: dict[str, int] = {m["id"]: 0 for m in CREW}
        for tr in turns_out:
            if tr["round"] == 3:
                final_votes[tr["target_id"]] = final_votes.get(tr["target_id"], 0) + 1
        max_v = max(final_votes.values())
        top_suspects = [k for k, v in final_votes.items() if v == max_v]
        locked_out_id = top_suspects[0]
        if len(top_suspects) > 1 and sab_choice not in top_suspects:
            locked_out_id = top_suspects[0]
        sab_caught = len(top_suspects) == 1 and locked_out_id == sab_choice
        winner = "HONEST JURORS WIN — BRIBED JUROR REMOVED" if sab_caught else "BRIBED JUROR WINS — HONEST JUROR REMOVED"

        result_payload = {
            "status": "completed",
            "hub_display": "ramdeck.local:8420",
            "model_id": model_id,
            "match_id": match_id,
            "phase": "complete",
            "turn_index": len(turns_out),
            "total_turns": 15,
            "crew": CREW,
            "saboteur_id": sab_choice,
            "saboteur_name": _member_name(sab_choice),
            "locked_out_id": locked_out_id,
            "locked_out_name": _member_name(locked_out_id),
            "winner": winner,
            "votes": final_votes,
            "total_tokens": sum_prompt + sum_comp,
            "prompt_tokens": sum_prompt,
            "completion_tokens": sum_comp,
            "avg_tok_per_sec": round(sum_comp / max(0.05, sum_wall), 1),
            "total_wall_sec": round(time.perf_counter() - t_match_start, 2),
            "turns": turns_out,
            "error": "",
        }
        LATEST_JSON.write_text(json.dumps(result_payload, indent=2), encoding="utf-8")
        with _STATE_LOCK:
            _LIVE_STATE.update(result_payload)
        return result_payload
    except Exception as exc:
        with _STATE_LOCK:
            _LIVE_STATE.update({"status": "error", "error": str(exc)})
        raise


def load_latest_match() -> dict[str, Any] | None:
    if LATEST_JSON.exists():
        return json.loads(LATEST_JSON.read_text(encoding="utf-8"))
    return None


def make_handler(hub_url: str):
    class CouncilHandler(BaseHTTPRequestHandler):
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
                        "crew": CREW,
                        "has_latest": LATEST_JSON.exists(),
                    }
                )
                return

            if parsed.path == "/api/match/state":
                with _STATE_LOCK:
                    snap = json.loads(json.dumps(_LIVE_STATE))
                if snap.get("status") == "idle":
                    latest = load_latest_match()
                    if latest:
                        self._send_json(latest)
                        return
                self._send_json(snap)
                return

            if parsed.path == "/api/match/latest":
                latest = load_latest_match()
                if not latest:
                    self._send_json({"error": "No saved match yet"}, code=404)
                else:
                    self._send_json(latest)
                return

            if parsed.path.startswith("/audio/"):
                fname = Path(parsed.path).name
                fp = AUDIO_DIR / fname
                if not fp.exists() or not fp.is_file():
                    self.send_error(404)
                    return
                raw = fp.read_bytes()
                ctype = mimetypes.guess_type(str(fp))[0] or "audio/wav"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            self.send_error(404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/match/start":
                clen = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen else {}
                with _STATE_LOCK:
                    if _LIVE_STATE.get("status") == "running":
                        self._send_json({"error": "Match already running"}, code=409)
                        return
                sab_id = body.get("saboteur_id")
                seed = int(body.get("seed") or int(time.time()))
                t = threading.Thread(
                    target=run_live_match,
                    kwargs={"hub_url": hub_url, "saboteur_id": sab_id, "seed": seed},
                    daemon=True,
                )
                t.start()
                self._send_json({"ok": True, "started": True})
                return
            self.send_error(404)

    return CouncilHandler


def main() -> None:
    ap = argparse.ArgumentParser(description="RAMDeck AI Jury — 5 Offline AI Jurors (1 Secretly Bribed)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--saboteur", default="", help="Optional juror id (vance, shaw, cole, chen, brooks)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--run-match", action="store_true", help="Run one complete 15-turn live match to stdout and exit")
    args = ap.parse_args()

    if args.run_match:
        res = run_live_match(hub_url=args.hub, saboteur_id=args.saboteur or None, seed=args.seed)
        print(
            json.dumps(
                {
                    "match_id": res["match_id"],
                    "model_id": res["model_id"],
                    "saboteur": res["saboteur_name"],
                    "locked_out": res["locked_out_name"],
                    "winner": res["winner"],
                    "votes": res["votes"],
                    "total_tokens": res["total_tokens"],
                    "avg_tok_per_sec": res["avg_tok_per_sec"],
                    "total_wall_sec": res["total_wall_sec"],
                    "turns_count": len(res["turns"]),
                },
                indent=2,
            )
        )
        return

    latest = load_latest_match()
    if latest:
        with _STATE_LOCK:
            _LIVE_STATE.update(latest)

    srv = ThreadingHTTPServer((args.host, args.port), make_handler(args.hub))
    print(f"RAMDeck AI Council running at http://{args.host}:{args.port} (Hub: {args.hub})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
