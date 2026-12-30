#!/usr/bin/env python3
"""Step 2 — Free-Roam Exploration & Hub Teacher Grading.

Drives the rover autonomously using ultrasonic braking and pan-scan rescues while
recording camera frames and measured L/C/R clearances. Supports:
  --simultaneous : Runs Hub Vision Teacher grading in the background while driving
                   (recommended when the Hub runs on another GPU machine).
  (default)      : Collects episodes first, then grades obstacle/rescue frames.

Always triggers /api/estop on exit or Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from typing import Any


def _get_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _post_json(url: str, body: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Step 2: Free-roam exploration & Hub Teacher grading")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="Local rover_server.py URL")
    ap.add_argument("--seconds", type=int, default=150, help="Explore duration in seconds")
    ap.add_argument("--simultaneous", action="store_true", help="Grade obstacle frames live in background while roaming")
    ap.add_argument("--clear-first", action="store_true", help="Clear old episodes before starting")
    ap.add_argument("--grade-all", action="store_true", help="Grade every frame instead of only mistakes/near-obstacles")
    ap.add_argument("--max-grade", type=int, default=400, help="Maximum frames to grade after roaming")
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    if args.clear_first:
        clr = _post_json(f"{rover}/api/episodes/clear", {})
        print(f"Cleared {clr.get('removed_frames', 0)} old frames.")

    mode_label = "Simultaneous Explore + Live Hub Grading" if args.simultaneous else "Explore First, Grade After"
    print(f"=== Step 2: {mode_label} ({args.seconds}s) ===")
    try:
        res = _post_json(f"{rover}/api/mode", {"mode": "explore", "simultaneous_grade": args.simultaneous})
        if not res.get("ok"):
            print(f"ERROR: Could not start explore mode: {res}")
            sys.exit(2)
        t0 = time.time()
        last_print = 0.0
        while (time.time() - t0) < args.seconds:
            elapsed = time.time() - t0
            if elapsed - last_print >= 10.0:
                st = _get_json(f"{rover}/api/status")
                ds = st.get("driver_status") or {}
                print(
                    f"  t={elapsed:5.0f}s/{args.seconds}s | sonar={st.get('sonar_cm')} cm | "
                    f"fps={ds.get('fps')} | ep={st.get('episode_count')} | rescues={st.get('collision_count')} | "
                    f"graded={st.get('graded_count')} | {st.get('last_reason')}"
                )
                last_print = elapsed
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nInterrupted — stopping rover safely...")
    finally:
        try:
            _post_json(f"{rover}/api/estop", {}, timeout=5.0)
        except Exception:
            pass

    print("\n=== Finishing Remaining Hub Teacher Grading ===")
    _post_json(f"{rover}/api/config", {"simultaneous_grade": False})
    t_wait = time.time()
    while (time.time() - t_wait) < 60.0:
        ds_wait = _get_json(f"{rover}/api/distill/status", timeout=8.0)
        if not (ds_wait.get("grade_state") or {}).get("running"):
            break
        time.sleep(2.0)
    grade_res = _post_json(f"{rover}/api/distill/grade", {"grade_all": args.grade_all, "max_frames": args.max_grade})
    if not grade_res.get("ok"):
        print(f"  WARNING: Could not start final grading pass: {grade_res}")
    t_g = time.time()
    last_done = -1
    while (time.time() - t_g) < 1500.0:
        time.sleep(3.0)
        ds = _get_json(f"{rover}/api/distill/status", timeout=8.0)
        gs = ds.get("grade_state") or {}
        done = int(gs.get("done") or 0)
        total = int(gs.get("total") or 0)
        if done != last_done and (done % 10 == 0 or not gs.get("running")):
            print(
                f"  graded {done}/{total} | teacher={gs.get('teacher_calls', 0)} "
                f"fast_clean={gs.get('fast_kept', 0)} errors={gs.get('errors', 0)}"
            )
            last_done = done
        if not gs.get("running"):
            break

    print("\n=== Sample Teacher Corrections ===")
    gal = _get_json(f"{rover}/api/distill/graded?limit=5", timeout=8.0)
    for item in gal.get("graded") or []:
        if item.get("source") == "teacher":
            print(
                f"  [{item.get('tag')}] sonar={item.get('sonar_cm')} cm | "
                f"rover={item.get('orig_action')} -> teacher={item.get('label')} | {item.get('reason')}"
            )
    print("\nReady for Step 3: python3 03_train_student.py --epochs 20")


if __name__ == "__main__":
    main()
