#!/usr/bin/env python3
"""Local LAN receiver for daily Apple Health JSON pushed from an iOS Shortcut.

Run this on a computer inside your home network — zero third-party cloud relays.
POST /sync saves/merges daily rows straight into ~/RAMDeck/fitness_vault/daily_wellness.json.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from sync_wearable_to_json import DEFAULT_OUTPUT, merge_days


def make_handler(output_path: Path, expected_token: str) -> type[BaseHTTPRequestHandler]:
    class SyncHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                count = 0
                if output_path.exists():
                    try:
                        count = len(json.loads(output_path.read_text(encoding="utf-8")).get("days", []))
                    except Exception:
                        count = 0
                self._send_json(200, {"status": "ok", "days": count})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/sync":
                self._send_json(404, {"error": "use POST /sync"})
                return
            if expected_token:
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {expected_token}":
                    self._send_json(401, {"error": "invalid token"})
                    return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 5 * 1024 * 1024:
                    raise ValueError("invalid payload size")
                raw = json.loads(self.rfile.read(length).decode("utf-8"))
                incoming = raw if isinstance(raw, list) else (raw.get("days") if isinstance(raw.get("days"), list) else [raw])
                existing: list[dict[str, Any]] = []
                if output_path.exists():
                    prev = json.loads(output_path.read_text(encoding="utf-8"))
                    existing = prev.get("days", []) if isinstance(prev, dict) else []
                merged = merge_days(existing, incoming)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(
                    json.dumps(
                        {
                            "source": "Apple Health Shortcut (LAN)",
                            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "days": merged,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                self._send_json(200, {"status": "saved", "total_days": len(merged), "file": str(output_path)})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[sync] {self.address_string()} - {fmt % args}")

    return SyncHandler


def main() -> int:
    ap = argparse.ArgumentParser(description="Receive daily Apple Health JSON over home Wi-Fi")
    ap.add_argument("--bind", default="127.0.0.1", help="Bind address (use 0.0.0.0 on trusted home Wi-Fi)")
    ap.add_argument("--port", type=int, default=8765, help="Listening port")
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output daily_wellness.json path")
    ap.add_argument("--token", default="", help="Optional Bearer token expected from Shortcuts")
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.bind, args.port), make_handler(args.output, args.token))
    print(f"Listening on http://{args.bind}:{args.port}/sync -> {args.output}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
