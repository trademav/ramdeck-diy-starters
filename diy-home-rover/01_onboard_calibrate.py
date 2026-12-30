#!/usr/bin/env python3
"""Step 1 — Onboard & Calibrate your RAMDeck Home Rover.

Verifies:
  1. Your RAMDeck Hub is reachable and reports Vision readiness.
  2. The rover control link, camera FPS, ultrasonic distance, ground sensor, and pan sweep work.
  3. Optional bounded basic maneuvers (forward, backward, left, right, emergency stop).
  4. Saves your chosen floor profile (hardwood, carpet, tile) into data/calibration.json.
"""

from __future__ import annotations

import argparse
import json
import sys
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


FLOOR_PRESETS = {
    "hardwood": {"speed_cap": 130, "brake_cm": 28.0, "pulse_ms": 340},
    "tile": {"speed_cap": 125, "brake_cm": 28.0, "pulse_ms": 340},
    "carpet": {"speed_cap": 155, "brake_cm": 26.0, "pulse_ms": 380},
}


def main() -> None:
    ap = argparse.ArgumentParser(description="Step 1: Onboard & calibrate your RAMDeck Home Rover")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="Local rover_server.py URL")
    ap.add_argument("--hub", default="http://ramdeck.local:8420", help="RAMDeck Hub URL")
    ap.add_argument("--floor", choices=["hardwood", "tile", "carpet"], default="hardwood")
    ap.add_argument("--speed-cap", type=int, default=None, help="Override preset speed cap (50-200)")
    ap.add_argument("--brake-cm", type=float, default=None, help="Override preset brake distance (12-80)")
    ap.add_argument("--pulse-ms", type=int, default=None, help="Override preset pulse ms (80-1000)")
    ap.add_argument("--skip-motors", action="store_true", help="Skip basic wheel maneuver check")
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    hub = args.hub.rstrip("/")
    preset = FLOOR_PRESETS[args.floor]
    speed_cap = args.speed_cap if args.speed_cap is not None else preset["speed_cap"]
    brake_cm = args.brake_cm if args.brake_cm is not None else preset["brake_cm"]
    pulse_ms = args.pulse_ms if args.pulse_ms is not None else preset["pulse_ms"]

    print("=== Step 1: Checking RAMDeck Hub Vision Readiness ===")
    try:
        cs = _get_json(f"{hub}/api/v1/cluster/status", timeout=8.0)
        vs = cs.get("vision_status") or {}
        print(f"  Hub healthy: {cs.get('engine_healthy')} | Vision ready: {vs.get('hub_vlm_ok')}")
        print(f"  Active Teacher model: {vs.get('active_model_name') or 'None'} (node: {vs.get('active_node_id') or '—'})")
        if not vs.get("hub_vlm_ok"):
            print("  NOTE: Load a Vision model in the RAMDeck Dashboard before Step 2 Teacher grading.")
    except Exception as exc:
        print(f"  WARNING: Could not reach Hub ({hub}): {exc}")

    print("\n=== Step 2: Running Rover Hardware & Pan Sweep Check ===")
    try:
        res = _post_json(
            f"{rover}/api/onboard/test",
            {
                "run_maneuvers": not args.skip_motors,
                "speed": min(110, speed_cap),
                "duration_ms": 200,
            },
            timeout=25.0,
        )
    except Exception as exc:
        print(f"  ERROR: Could not reach rover server at {rover}: {exc}")
        sys.exit(2)

    print(f"  Driver: {res.get('driver')} | Control TCP: {res.get('tcp_connected')} | Stream: {res.get('stream_connected')}")
    print(f"  Camera FPS: {res.get('fps')} | Frame size: {res.get('camera_frame_bytes')} bytes | Age: {res.get('camera_frame_age_sec')}s")
    print(f"  Sonar: {res.get('sonar_cm')} cm | On ground: {res.get('on_ground')}")
    scan = res.get("servo_scan") or {}
    print(f"  Pan sweep -> Left: {scan.get('left_cm')} cm | Center: {scan.get('center_cm')} cm | Right: {scan.get('right_cm')} cm")
    if res.get("maneuvers"):
        print("  Basic maneuvers:")
        for m in res["maneuvers"]:
            state = "SKIPPED" if m.get("skipped") else ("OK" if m.get("ok") else "FAIL")
            extra = f" ({m['reason']})" if m.get("reason") else ""
            print(f"    - {m.get('action'):8s}: {state}{extra}")

    print("\n=== Step 3: Saving Floor Calibration ===")
    cal = _post_json(
        f"{rover}/api/calibration",
        {
            "floor_type": args.floor,
            "speed_cap": speed_cap,
            "brake_cm": brake_cm,
            "pulse_ms": pulse_ms,
        },
        timeout=10.0,
    )
    print(f"  Saved: floor={cal.get('floor_type')} speed_cap={cal.get('speed_cap')} brake_cm={cal.get('brake_cm')} pulse_ms={cal.get('pulse_ms')}")
    print("\nReady for Step 2: python3 02_explore_and_grade.py --simultaneous --seconds 150")


if __name__ == "__main__":
    main()
