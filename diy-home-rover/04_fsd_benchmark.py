#!/usr/bin/env python3
"""Step 4 — Controlled Starting-Line Timed Benchmark & Home Patrol.

Compares Raw Hub Vision AI ("before") vs your Trained Local Student ("after") from
the exact same Starting Line, saving receipts to /api/benchmark/latest so the web UI
displays the side-by-side comparison.

Usage:
  python3 04_fsd_benchmark.py --phase before --seconds 30
  python3 04_fsd_benchmark.py --phase after  --seconds 30
  python3 04_fsd_benchmark.py --phase patrol
  python3 04_fsd_benchmark.py --phase summary
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time
import urllib.request
from typing import Any


def _get_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _post_json(url: str, body: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def run_timed(rover: str, phase: str, mode: str, seconds: int) -> dict[str, Any]:
    print(f"=== Timed Run: {phase.upper()} ({mode}, {seconds}s) ===")
    res = _post_json(f"{rover}/api/mode", {"mode": mode})
    if not res.get("ok"):
        print(f"ERROR: Could not enter {mode}: {res}")
        sys.exit(2)
    decs: list[int] = []
    actions: collections.Counter[str] = collections.Counter()
    sonars: list[float] = []
    start_st = _get_json(f"{rover}/api/status")
    start_col = int(start_st.get("collision_count") or 0)
    t0 = time.time()
    last_print = -1.0
    try:
        while (time.time() - t0) < seconds:
            st = _get_json(f"{rover}/api/status")
            ds = st.get("driver_status") or {}
            el = time.time() - t0
            dec = int(st.get("last_decision_ms") or 0)
            if dec > 0 and dec < 60000:
                decs.append(dec)
            act = str(ds.get("last_action") or "stop")
            actions[act] += 1
            if isinstance(st.get("sonar_cm"), (int, float)):
                sonars.append(float(st["sonar_cm"]))
            if el - last_print >= 3.0:
                probs = st.get("last_probs") or {}
                prob_txt = ""
                if probs:
                    prob_txt = " | probs=" + " ".join(f"{k[0].upper()}:{v*100:.0f}%" for k, v in probs.items() if k != "stop")
                print(f"  t={el:5.1f}s | {act:8s} | {dec:5d} ms | sonar={st.get('sonar_cm')} cm{prob_txt}")
                last_print = el
            time.sleep(0.35)
    except KeyboardInterrupt:
        print("\nInterrupted — stopping rover...")
    finally:
        try:
            _post_json(f"{rover}/api/estop", {}, timeout=5.0)
        except Exception:
            pass
    end_st = _get_json(f"{rover}/api/status")
    decs_sorted = sorted(decs)
    p50 = decs_sorted[len(decs_sorted) // 2] if decs_sorted else 0
    avg = round(sum(decs_sorted) / len(decs_sorted), 1) if decs_sorted else 0.0
    receipt = {
        "mode": mode,
        "duration_sec": seconds,
        "samples": sum(actions.values()),
        "min_ms": decs_sorted[0] if decs_sorted else 0,
        "p50_ms": p50,
        "avg_ms": avg,
        "max_ms": decs_sorted[-1] if decs_sorted else 0,
        "min_sonar_cm": round(min(sonars), 1) if sonars else None,
        "rescues": max(0, int(end_st.get("collision_count") or 0) - start_col),
        "actions": dict(actions),
    }
    _post_json(f"{rover}/api/benchmark/record", {"phase": phase, "data": receipt})
    print(f"Saved {phase.upper()} receipt -> p50={p50} ms, avg={avg} ms, rescues={receipt['rescues']}, actions={receipt['actions']}")
    return receipt


def print_summary(rover: str) -> None:
    bm = (_get_json(f"{rover}/api/benchmark/latest") or {}).get("benchmark") or {}
    before = bm.get("before")
    after = bm.get("after")
    patrol = bm.get("patrol")
    print("=== Before vs After Timed Benchmark Summary ===")
    if before:
        print(f"  BEFORE (Raw Hub Vision) : p50={before.get('p50_ms')} ms | avg={before.get('avg_ms')} ms | rescues={before.get('rescues')} | actions={before.get('actions')}")
    else:
        print("  BEFORE : not recorded yet (--phase before)")
    if after:
        print(f"  AFTER  (Trained Student): p50={after.get('p50_ms')} ms | avg={after.get('avg_ms')} ms | rescues={after.get('rescues')} | actions={after.get('actions')}")
    else:
        print("  AFTER  : not recorded yet (--phase after)")
    if before and after and (after.get("p50_ms") or 0) > 0:
        ratio = float(before.get("p50_ms") or 0) / float(after["p50_ms"])
        print(f"  SPEEDUP                 : {ratio:,.1f}x faster response time (p50)")
    if patrol:
        print(f"  PATROL CHECK            : {patrol.get('verdict')} ({patrol.get('latency_ms')} ms) — {patrol.get('summary')}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Step 4: Starting-line timed benchmark & patrol")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="Local rover_server.py URL")
    ap.add_argument("--phase", required=True, choices=["before", "after", "patrol", "summary"])
    ap.add_argument("--seconds", type=int, default=30, help="Run duration in seconds")
    ap.add_argument("--prompt", default="Are cardboard boxes or obstacles blocking the floor ahead? Name colors and positions.")
    ap.add_argument("--save-kb", action="store_true", help="Save patrol alerts to RAMDeck Knowledge Vault")
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    if args.phase == "before":
        run_timed(rover, "before", "ai_drive", args.seconds)
    elif args.phase == "after":
        run_timed(rover, "after", "student_drive", args.seconds)
    elif args.phase == "patrol":
        print("=== Running Pan Scan + Local Home Patrol Check ===")
        scan = _post_json(f"{rover}/api/sanity-check", {"test_servo": True, "test_motors": False}, timeout=20.0)
        print(f"  Pan scan: {scan.get('servo_scan')} | On ground: {scan.get('on_ground')}")
        pr = _post_json(f"{rover}/api/patrol/run", {"prompt": args.prompt, "save_to_kb": args.save_kb}, timeout=60.0)
        print(f"  Patrol: {pr}")
        if pr.get("ok"):
            _post_json(f"{rover}/api/benchmark/record", {"phase": "patrol", "data": {**pr, "servo_scan": scan.get("servo_scan")}})
    else:
        print_summary(rover)


if __name__ == "__main__":
    main()
