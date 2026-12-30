#!/usr/bin/env python3
"""Step 10 — Natural-Language Mission Commander + Self-Improving Closed-Loop FSD.

Decomposes ONE plain-English mission prompt via your RAMDeck Hub into validated,
safe rover primitives (patrol_sweep, map_room, dual_brain_goto, multistop_route,
save_mission_kb, auto_retrain_student) and executes them sequentially with live
Knowledge Vault memory and automatic Student improvement.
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


def _post(url: str, body: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Plan and run a plain-English autonomous rover mission")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="rover_server.py base URL")
    ap.add_argument(
        "--prompt",
        default="Run a 4-sector safety check, drive smoothly with Dual-Brain FSD to the green Limes box, save a mission debrief to my Knowledge Vault, and retrain your Student model.",
    )
    ap.add_argument("--plan-only", action="store_true", help="Print the Hub-generated plan without moving")
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    try:
        if args.plan_only:
            res = _post(f"{rover}/api/mission/plan", {"prompt": args.prompt}, timeout=90.0)
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1

        print(f"Planning & launching mission: '{args.prompt}'")
        res = _post(f"{rover}/api/mission/execute", {"prompt": args.prompt, "auto_plan": True}, timeout=90.0)
        if not res.get("ok"):
            print("ERROR:", res.get("error"))
            return 1
        last_sig = ""
        while True:
            st = _get(f"{rover}/api/mission/status")
            steps = st.get("steps") or []
            sig = " | ".join(f"{s['primitive']}:{s['status']}" for s in steps)
            if sig != last_sig:
                last_sig = sig
                print(" ", sig)
            if not st.get("running"):
                if st.get("error"):
                    print("MISSION ERROR:", st["error"])
                    return 1
                print(f"MISSION COMPLETE: {st.get('mission_id')} | KB saved={st.get('kb_saved')} (chunks={st.get('kb_chunks')})")
                return 0
            time.sleep(2.5)
    except KeyboardInterrupt:
        try:
            _post(f"{rover}/api/mission/stop", {})
            _post(f"{rover}/api/estop", {})
        except Exception:
            pass
        print("\nStopped cleanly.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
