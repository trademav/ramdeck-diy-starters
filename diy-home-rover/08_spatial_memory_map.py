#!/usr/bin/env python3
"""Step 8 — Topological Visual Landmark Map & Autonomous Multi-Stop Delivery.

Uses ONLY the documented `rover_server.py` HTTP API endpoints so any cold user
with a RAMDeck Hub can run the exact same room mapping + multi-stop route from
either the Step 6 web UI or the terminal:
  - POST /api/map/build   -> builds data/spatial_map.json + Knowledge Vault note
  - GET  /api/map/status  -> polls sectors & deduplicated landmarks
  - POST /api/route/start -> drives chained stops using remembered headings
  - GET  /api/route/status-> polls arrivals & confirmation photos
"""

from __future__ import annotations

import argparse
import json
import sys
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
    ap = argparse.ArgumentParser(description="Build a 360° landmark map and drive a multi-stop route")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="rover_server.py base URL")
    ap.add_argument("--map", action="store_true", help="Scan room and build landmark map first")
    ap.add_argument("--sectors", type=int, default=6, help="Sectors for 360° scan (4-8)")
    ap.add_argument("--stops", nargs="*", default=[], help="Target stops to visit in sequence")
    ap.add_argument("--max-steps", type=int, default=12, help="Max visual-servoing steps per stop")
    ap.add_argument("--stop-cm", type=float, default=58.0, help="Ultrasonic docking distance (cm)")
    ap.add_argument("--no-kb", action="store_true", help="Skip saving map/route to Knowledge Vault")
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    save_kb = not args.no_kb

    try:
        if args.map:
            print(f"Starting {args.sectors}-sector 360° landmark map scan via {rover}/api/map/build ...")
            resp = _post(f"{rover}/api/map/build", {"sectors": args.sectors, "save_to_kb": save_kb})
            if not resp.get("ok"):
                print("ERROR:", resp.get("error"))
                return 1
            last_sec = -1
            while True:
                st = _get(f"{rover}/api/map/status")
                if st.get("sector", 0) != last_sec:
                    last_sec = int(st.get("sector") or 0)
                    print(f"  Sector {last_sec}/{st.get('total_sectors')} | landmarks={len(st.get('landmarks') or [])}")
                if not st.get("running"):
                    if st.get("error"):
                        print("MAP ERROR:", st["error"])
                        return 1
                    print(f"Map complete! {len(st.get('landmarks') or [])} landmarks saved (KB saved={st.get('kb_saved')}, chunks={st.get('kb_chunks')})")
                    for lm in st.get("landmarks") or []:
                        lbl = f' "{lm["label_text"]}"' if lm.get("label_text") else ""
                        print(f"  - {lm['name']}{lbl} [{lm['category']}] @ {lm['bearing_deg']}° (~{lm['approx_dist_cm']} cm)")
                    break
                time.sleep(2.0)

        if args.stops:
            print(f"Starting {len(args.stops)}-stop route via {rover}/api/route/start: {args.stops}")
            resp = _post(f"{rover}/api/route/start", {
                "stops": args.stops,
                "max_steps_per_stop": args.max_steps,
                "stop_cm": args.stop_cm,
                "save_to_kb": save_kb,
            })
            if not resp.get("ok"):
                print("ERROR:", resp.get("error"))
                return 1
            last_sig = ""
            while True:
                st = _get(f"{rover}/api/route/status")
                sig = " | ".join(f"{r['target']}:{r['status']}({r['steps']})" for r in (st.get("results") or []))
                if sig != last_sig:
                    last_sig = sig
                    print(" ", sig, f"heading={st.get('heading_deg')}°")
                if not st.get("running"):
                    if st.get("error"):
                        print("ROUTE ERROR:", st["error"])
                        return 1
                    print(f"Route complete: {st.get('arrived_count')}/{len(args.stops)} arrived (KB saved={st.get('kb_saved')})")
                    return 0 if st.get("arrived_count", 0) > 0 else 2
                time.sleep(2.0)
        return 0
    except KeyboardInterrupt:
        try:
            _post(f"{rover}/api/route/stop", {})
            _post(f"{rover}/api/estop", {})
        except Exception:
            pass
        print("\nStopped cleanly.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
