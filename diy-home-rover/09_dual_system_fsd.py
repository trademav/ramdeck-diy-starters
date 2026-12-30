#!/usr/bin/env python3
"""Step 9 — System 1 + System 2 Dual-Brain FSD Head-to-Head Demo.

Uses ONLY the documented `rover_server.py` HTTP API endpoints so any cold user
with a RAMDeck Hub can run both baselines and compare real measured receipts:
  - System 2 Only (slow VLM baseline): rover stops and waits for Vision AI every step
  - Dual-Brain FSD (22 ms Student + Async Vision AI): fluid continuous steering with
    ultrasonic safety vetoes, soft semantic goal bias, and DAgger mistake logging
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from typing import Any


def _get(url: str, timeout: float = 10.0) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _post(url: str, body: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Run System 2 Only vs Dual-Brain FSD on RAMDeck Home Rover")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="rover_server.py base URL")
    ap.add_argument("--mode", choices=["vlm_only", "dual_brain"], default="dual_brain")
    ap.add_argument("--goal", default="Navigate smoothly around boxes to the green Limes box")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--stop-cm", type=float, default=55.0)
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    try:
        print(f"Starting mode={args.mode} for up to {args.seconds}s: '{args.goal}'")
        res = _post(f"{rover}/api/dual_brain/start", {
            "mode": args.mode,
            "goal": args.goal,
            "max_seconds": args.seconds,
            "stop_cm": args.stop_cm,
        })
        if not res.get("ok"):
            print("ERROR:", res.get("error"))
            return 1
        last_line = ""
        while True:
            st = _get(f"{rover}/api/dual_brain/status")
            line = (
                f"t={st.get('elapsed_s', 0):.1f}s | s1={st.get('s1_steps', 0)} "
                f"({st.get('s1_latency_ms', 0)} ms) | s2={st.get('s2_calls', 0)} "
                f"({st.get('s2_latency_ms', 0)} ms, bias={st.get('s2_bias', 'none')}) | "
                f"dagger={st.get('dagger_logged', 0)} | motion={st.get('motion_continuity_pct', 0):.0f}%"
            )
            if line != last_line:
                last_line = line
                print(" ", line)
            if not st.get("running"):
                if st.get("error"):
                    print("RUN ERROR:", st["error"])
                    return 1
                print(
                    f"DONE mode={args.mode} arrived={st.get('arrived')} "
                    f"elapsed={st.get('elapsed_s')}s s1_steps={st.get('s1_steps')} "
                    f"s2_calls={st.get('s2_calls')} motion={st.get('motion_continuity_pct')}% "
                    f"dagger={st.get('dagger_logged')}"
                )
                return 0
            time.sleep(2.0)
    except KeyboardInterrupt:
        try:
            _post(f"{rover}/api/dual_brain/stop", {})
            _post(f"{rover}/api/estop", {})
        except Exception:
            pass
        print("\nStopped cleanly.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
