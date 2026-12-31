#!/usr/bin/env python3
"""RAMDeck Always-On Desktop AI Companion Server (zero Hub backend changes).

Supports three modes:
  --driver sim     Zero-hardware virtual desk simulator shifting with pan angle (default)
  --driver webcam  Uses browser webcam directly via getUserMedia on http://localhost
  --driver elegoo  Reuses an ELEGOO Smart Robot Car V4.0 pan-servo camera parked on a desk
                   with wheels strictly locked OFF (never sends wheel drive command N=2)
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import mimetypes
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
INDEX_HTML = HERE / "index.html"
_REPLY_RE = re.compile(r"\{([A-Za-z0-9_]+)_([^{}]+)\}")


def clamp_pan_deg(deg: int | float) -> int:
    return max(25, min(155, int(round(float(deg)))))


def normalize_hub_url(raw: str) -> str:
    cleaned = str(raw or "").strip().rstrip("/")
    if not cleaned:
        return "http://ramdeck.local:8420"
    if not cleaned.lower().startswith(("http://", "https://")):
        cleaned = "http://" + cleaned
    return cleaned


def _http_json(url: str, *, method: str = "GET", body: dict[str, Any] | None = None, api_key: str = "", timeout: float = 6.0) -> dict[str, Any]:
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class BaseDeskDriver:
    driver_name = "base"

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def set_pan(self, deg: int) -> dict[str, Any]:
        raise NotImplementedError

    def get_frame(self) -> tuple[bytes | None, str]:
        raise NotImplementedError

    def get_status(self) -> dict[str, Any]:
        raise NotImplementedError


class SimDeskDriver(BaseDeskDriver):
    driver_name = "sim"

    def __init__(self, sample_image: str = "") -> None:
        self._pan_deg = 90
        self._lock = threading.Lock()
        self._sample_image = Path(sample_image).expanduser() if sample_image else None

    def _sonar_for_angle(self, deg: int) -> float:
        if deg >= 120:
            return 52.0
        if deg <= 60:
            return 64.0
        return 46.0

    def set_pan(self, deg: int) -> dict[str, Any]:
        clamped = clamp_pan_deg(deg)
        with self._lock:
            self._pan_deg = clamped
        return {"ok": True, "pan_deg": clamped, "sonar_cm": self._sonar_for_angle(clamped)}

    def _render_jpeg(self, deg: int) -> bytes:
        from PIL import Image, ImageDraw, ImageFont

        w, h = 768, 432
        img = Image.new("RGB", (w, h), (10, 18, 34))
        d = ImageDraw.Draw(img)

        # Warm desk horizon & soft window glow shifting naturally with pan angle
        shift = int((deg - 90) * 3.1)
        d.rectangle([0, 0, w, 286], fill=(17, 29, 52))
        d.rectangle([0, 286, w, h], fill=(64, 45, 31))
        d.line([0, 286, w, 286], fill=(116, 86, 61), width=4)

        # Left side: ceramic coffee mug & sunlit window
        win_x = 40 + shift
        d.rounded_rectangle([win_x, 34, win_x + 170, 226], radius=10, fill=(36, 72, 108), outline=(125, 211, 252), width=3)
        mug_x = 135 + shift
        d.rounded_rectangle([mug_x, 232, mug_x + 76, 312], radius=12, fill=(236, 240, 244), outline=(148, 163, 184), width=2)
        d.arc([mug_x + 64, 248, mug_x + 98, 292], start=270, end=90, fill=(226, 232, 240), width=6)

        # Center: laptop monitor & friendly seated silhouette
        mon_x = 278 + shift
        d.rounded_rectangle([mon_x, 128, mon_x + 212, 266], radius=10, fill=(15, 23, 42), outline=(56, 189, 248), width=3)
        d.rectangle([mon_x + 18, 146, mon_x + 194, 248], fill=(21, 38, 66))
        d.rectangle([mon_x + 94, 266, mon_x + 118, 296], fill=(71, 85, 105))
        d.rounded_rectangle([mon_x + 60, 294, mon_x + 152, 306], radius=5, fill=(100, 116, 139))

        # Right side: notepad, pen & potted desk plant
        pot_x = 580 + shift
        d.polygon([(pot_x, 248), (pot_x + 76, 248), (pot_x + 64, 312), (pot_x + 12, 312)], fill=(180, 108, 72))
        d.ellipse([pot_x - 16, 178, pot_x + 44, 254], fill=(22, 163, 74))
        d.ellipse([pot_x + 26, 168, pot_x + 92, 252], fill=(16, 185, 129))
        note_x = 505 + shift
        d.polygon([(note_x, 324), (note_x + 148, 324), (note_x + 168, 392), (note_x + 18, 392)], fill=(248, 250, 252))
        for ry in (340, 354, 368, 380):
            d.line([note_x + 20, ry, note_x + 132, ry], fill=(148, 163, 184), width=2)

        try:
            fnt = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 19)
        except Exception:
            fnt = ImageFont.load_default()
        zone = "LEFT (MUG & WINDOW)" if deg >= 120 else ("RIGHT (PLANT & NOTES)" if deg <= 60 else "CENTER (DESK & MONITOR)")
        label = f"SIM DESK  {deg} deg  |  {zone}"
        bbox = d.textbbox((0, 0), label, font=fnt)
        pill_w = min(w - 36, max(360, (bbox[2] - bbox[0]) + 28))
        d.rounded_rectangle([18, h - 50, 18 + pill_w, h - 14], radius=10, fill=(5, 12, 24))
        d.text((32, h - 42), label, font=fnt, fill=(125, 211, 252))

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=84)
        return buf.getvalue()

    def get_frame(self) -> tuple[bytes | None, str]:
        if self._sample_image and self._sample_image.is_file():
            ctype = mimetypes.guess_type(self._sample_image.name)[0] or "image/jpeg"
            return self._sample_image.read_bytes(), ctype
        with self._lock:
            deg = self._pan_deg
        try:
            return self._render_jpeg(deg), "image/jpeg"
        except Exception:
            return None, "image/jpeg"

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            deg = self._pan_deg
        return {
            "driver": self.driver_name,
            "connected": True,
            "stream_connected": True,
            "pan_deg": deg,
            "sonar_cm": self._sonar_for_angle(deg),
            "wheels_locked": True,
            "last_error": "",
        }


class WebcamDeskDriver(BaseDeskDriver):
    driver_name = "webcam"

    def __init__(self) -> None:
        self._pan_deg = 90

    def set_pan(self, deg: int) -> dict[str, Any]:
        self._pan_deg = clamp_pan_deg(deg)
        return {"ok": True, "pan_deg": self._pan_deg, "sonar_cm": None}

    def get_frame(self) -> tuple[bytes | None, str]:
        return None, "image/jpeg"

    def get_status(self) -> dict[str, Any]:
        return {
            "driver": self.driver_name,
            "connected": True,
            "stream_connected": False,
            "pan_deg": self._pan_deg,
            "sonar_cm": None,
            "wheels_locked": True,
            "last_error": "",
        }


class ElegooDeskDriver(BaseDeskDriver):
    """Desk-safe ELEGOO Smart Robot Car V4.0 pan-servo & camera driver.

    By design this driver NEVER exposes or sends wheel drive commands (N=2).
    It sends only N=100 (stop/lock), N=5 (pan servo), and N=21 (ultrasonic distance).
    """

    driver_name = "elegoo"

    def __init__(self, host: str = "ramdeck-rover.local", control_port: int = 100, stream_port: int = 80, command_timeout: float = 1.6) -> None:
        self.host = host
        self.control_port = int(control_port)
        self.stream_port = int(stream_port)
        self.command_timeout = float(command_timeout)
        self._stop_event = threading.Event()
        self._tcp_lock = threading.Lock()
        self._seq_lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._seq = 0
        self._pending: dict[str, tuple[threading.Event, list[str]]] = {}
        self._connected = False
        self._stream_connected = False
        self._pan_deg = 90
        self._sonar_cm: float | None = None
        self._latest_jpeg: bytes | None = None
        self._last_error = ""
        self._tcp_thread: threading.Thread | None = None
        self._stream_thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop_event.clear()
        self._tcp_thread = threading.Thread(target=self._tcp_loop, daemon=True)
        self._stream_thread = threading.Thread(target=self._stream_loop, daemon=True)
        self._tcp_thread.start()
        self._stream_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._lock_wheels()
        self._close_sock()
        for thr in (self._tcp_thread, self._stream_thread):
            if thr is not None:
                thr.join(timeout=1.0)

    def _next_id(self) -> str:
        with self._seq_lock:
            self._seq += 1
            return str(self._seq)

    def _close_sock(self) -> None:
        with self._tcp_lock:
            s = self._sock
            self._sock = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        self._connected = False
        with self._seq_lock:
            for ev, _ in self._pending.values():
                ev.set()
            self._pending.clear()

    def _send_raw(self, payload: bytes) -> bool:
        with self._tcp_lock:
            sock = self._sock
        if sock is None:
            return False
        try:
            sock.sendall(payload)
            return True
        except Exception as exc:
            self._last_error = f"Control send failed: {exc}"
            self._close_sock()
            return False

    def _lock_wheels(self) -> bool:
        return self._send_raw(json.dumps({"H": self._next_id(), "N": 100}, separators=(",", ":")).encode("utf-8"))

    def _send_and_wait(self, cmd: dict[str, Any], timeout: float | None = None) -> str | None:
        hid = str(cmd.get("H") or self._next_id())
        payload = json.dumps({**cmd, "H": hid}, separators=(",", ":")).encode("utf-8")
        ev = threading.Event()
        box: list[str] = []
        with self._seq_lock:
            self._pending[hid] = (ev, box)
        try:
            if not self._send_raw(payload):
                return None
            ev.wait(timeout=self.command_timeout if timeout is None else timeout)
            return box[0] if box else None
        finally:
            with self._seq_lock:
                self._pending.pop(hid, None)

    def _open_tcp_once(self) -> bool:
        try:
            sock = socket.create_connection((self.host, self.control_port), timeout=2.0)
            sock.settimeout(0.4)
            with self._tcp_lock:
                self._sock = sock
            self._connected = True
            self._last_error = ""
            self._lock_wheels()
            return True
        except Exception as exc:
            self._connected = False
            self._last_error = f"Camera unit offline ({self.host}:{self.control_port}): {exc}"
            return False

    def _tcp_loop(self) -> None:
        buf = ""
        last_hb = 0.0
        while not self._stop_event.is_set():
            if not self._connected:
                if not self._open_tcp_once():
                    self._stop_event.wait(2.0)
                    continue
                buf = ""
                last_hb = 0.0
            now = time.time()
            if now - last_hb >= 1.0:
                if self._send_raw(b"{Heartbeat}"):
                    last_hb = now
                else:
                    self._stop_event.wait(1.0)
                    continue
            with self._tcp_lock:
                sock = self._sock
            if sock is None:
                self._stop_event.wait(0.2)
                continue
            try:
                chunk = sock.recv(1024)
                if not chunk:
                    self._close_sock()
                    continue
                buf += chunk.decode("utf-8", errors="ignore")
                while True:
                    s_idx = buf.find("{")
                    if s_idx < 0:
                        buf = ""
                        break
                    e_idx = buf.find("}", s_idx)
                    if e_idx < 0:
                        buf = buf[s_idx:]
                        break
                    tok = buf[s_idx : e_idx + 1]
                    buf = buf[e_idx + 1 :]
                    m = _REPLY_RE.fullmatch(tok)
                    if not m:
                        continue
                    with self._seq_lock:
                        entry = self._pending.get(m.group(1))
                    if entry is not None:
                        ev, box = entry
                        if not box:
                            box.append(m.group(2))
                        ev.set()
            except socket.timeout:
                continue
            except Exception:
                self._close_sock()

    def _stream_loop(self) -> None:
        while not self._stop_event.is_set():
            url = f"http://{self.host}:{self.stream_port}/capture"
            try:
                with urllib.request.urlopen(url, timeout=3.0) as resp:
                    jpeg = resp.read()
                if jpeg and jpeg[:2] == b"\xff\xd8":
                    with self._frame_lock:
                        self._latest_jpeg = jpeg
                    self._stream_connected = True
                    self._stop_event.wait(0.28)
                    continue
            except Exception:
                self._stream_connected = False
            self._stop_event.wait(1.2)

    def read_sonar_cm(self) -> float | None:
        if not self._connected:
            return self._sonar_cm
        raw = self._send_and_wait({"N": 21, "D1": 2})
        if raw is not None:
            try:
                self._sonar_cm = float(int(raw.strip()))
            except Exception:
                pass
        return self._sonar_cm

    def set_pan(self, deg: int) -> dict[str, Any]:
        clamped = clamp_pan_deg(deg)
        self._pan_deg = clamped
        if not self._connected:
            return {"ok": False, "pan_deg": clamped, "sonar_cm": self._sonar_cm, "error": self._last_error or "Camera unit offline"}
        self._lock_wheels()
        reply = self._send_and_wait({"N": 5, "D1": 1, "D2": clamped})
        sonar = self.read_sonar_cm()
        return {"ok": reply is not None, "pan_deg": clamped, "sonar_cm": sonar, "reply": reply}

    def get_frame(self) -> tuple[bytes | None, str]:
        with self._frame_lock:
            return self._latest_jpeg, "image/jpeg"

    def get_status(self) -> dict[str, Any]:
        return {
            "driver": self.driver_name,
            "host": self.host,
            "connected": self._connected,
            "stream_connected": self._stream_connected,
            "pan_deg": self._pan_deg,
            "sonar_cm": self._sonar_cm,
            "wheels_locked": True,
            "last_error": self._last_error,
        }


class CompanionState:
    def __init__(self, driver: BaseDeskDriver, hub_url: str, api_key: str = "") -> None:
        self.driver = driver
        self.hub_url = normalize_hub_url(hub_url)
        self.api_key = api_key.strip()
        self.lock = threading.Lock()

    def set_hub(self, hub_url: str, api_key: str | None = None) -> None:
        with self.lock:
            self.hub_url = normalize_hub_url(hub_url)
            if api_key is not None:
                self.api_key = api_key.strip()

    def hub_snapshot(self) -> dict[str, Any]:
        with self.lock:
            hub = self.hub_url
            key = self.api_key
        out: dict[str, Any] = {
            "hub_url": hub,
            "hub_online": False,
            "vision_enabled": False,
            "vision_supported": False,
            "active_model": "",
            "voiceprints": [],
            "diarizer_available": False,
            "kb_total_chunks": 0,
        }
        try:
            st = _http_json(f"{hub}/api/v1/cluster/status", api_key=key, timeout=4.0)
            vs = st.get("vision_status") or {}
            raw_model = str(vs.get("active_model_name") or (st.get("primary") or {}).get("active_model_name") or "")
            short_model = re.sub(r"-\d+-of-\d+$", "", re.sub(r"\.gguf$", "", raw_model.replace("\\", "/").split("/")[-1], flags=re.I), flags=re.I)
            out.update({
                "hub_online": True,
                "vision_enabled": st.get("vision_enabled") is not False,
                "vision_supported": bool(vs.get("vision_supported")),
                "active_model": short_model,
            })
        except Exception as exc:
            out["hub_error"] = str(exc)
            return out

        try:
            vp = _http_json(f"{hub}/api/v1/voiceprints", api_key=key, timeout=3.5)
            out["voiceprints"] = [
                {"id": p.get("id"), "name": p.get("name")}
                for p in (vp.get("voiceprints") or [])
                if isinstance(p, dict)
            ]
            out["diarizer_available"] = bool(vp.get("diarizer_available"))
        except Exception:
            pass

        try:
            kb = _http_json(f"{hub}/api/v1/kb/status", api_key=key, timeout=3.5)
            out["kb_total_chunks"] = int(kb.get("total_chunks") or 0)
        except Exception:
            pass
        return out

    def scan_and_track(self) -> dict[str, Any]:
        with self.lock:
            hub = self.hub_url
            key = self.api_key
        snap = self.hub_snapshot()
        if not snap["hub_online"] or not snap["vision_supported"] or not snap["active_model"]:
            return {"ok": False, "error": "Load a Vision-capable model on your RAMDeck Hub first."}

        angles = [("LEFT", 140), ("CENTER", 90), ("RIGHT", 40)]
        scans: list[dict[str, Any]] = []
        content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "You are a desktop AI companion panning a desk camera across 3 directions: LEFT, CENTER and RIGHT. "
                    "Briefly pick the single best direction to face (person, face, laptop workspace or main active object) "
                    "and summarize what you see in one crisp sentence. Reply strictly as JSON: "
                    '{"best_dir": "LEFT|CENTER|RIGHT", "summary": "..."}'
                ),
            }
        ]
        for label, angle in angles:
            res = self.driver.set_pan(angle)
            time.sleep(0.32 if self.driver.driver_name == "elegoo" else 0.05)
            frame, _ = self.driver.get_frame()
            if not frame:
                continue
            b64 = base64.b64encode(frame).decode("ascii")
            scans.append({"dir": label, "pan_deg": angle, "sonar_cm": res.get("sonar_cm")})
            content.append({"type": "text", "text": f"View {label} ({angle} deg):"})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

        if not scans:
            return {"ok": False, "error": "No camera frames available right now."}

        model_id = snap["active_model"]
        # Use full active model filename from cluster/status if needed
        try:
            st = _http_json(f"{hub}/api/v1/cluster/status", api_key=key, timeout=4.0)
            model_id = str((st.get("vision_status") or {}).get("active_model_name") or model_id)
        except Exception:
            pass

        payload = {
            "model": model_id,
            "messages": [{"role": "user", "content": content}],
            "temperature": 0.0,
            "max_tokens": 180,
            "use_kb": False,
            "use_web": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        t0 = time.time()
        resp = _http_json(f"{hub}/v1/chat/completions", method="POST", body=payload, api_key=key, timeout=45.0)
        elapsed_ms = int((time.time() - t0) * 1000)
        raw_txt = str(((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()

        best_dir = "CENTER"
        summary = raw_txt
        m = re.search(r"\{.*\}", raw_txt, flags=re.S)
        if m:
            try:
                parsed = json.loads(m.group(0))
                cand = str(parsed.get("best_dir") or "CENTER").strip().upper()
                if cand in {"LEFT", "CENTER", "RIGHT"}:
                    best_dir = cand
                summary = str(parsed.get("summary") or summary).strip()
            except Exception:
                pass
        else:
            for dname in ("LEFT", "RIGHT", "CENTER"):
                if dname in raw_txt.upper():
                    best_dir = dname
                    break

        target_deg = {"LEFT": 140, "CENTER": 90, "RIGHT": 40}[best_dir]
        pan_res = self.driver.set_pan(target_deg)
        return {
            "ok": True,
            "best_dir": best_dir,
            "pan_deg": target_deg,
            "sonar_cm": pan_res.get("sonar_cm"),
            "summary": summary,
            "elapsed_ms": elapsed_ms,
            "scans": scans,
        }


def make_handler(app_state: CompanionState):
    class CompanionHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or "0")
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                html_bytes = INDEX_HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return

            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return

            if path == "/api/status":
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("hub"):
                    app_state.set_hub(qs["hub"][0], qs["api_key"][0] if qs.get("api_key") else None)
                hub_info = app_state.hub_snapshot()
                drv = app_state.driver.get_status()
                self._send_json(200, {"ok": True, "driver_status": drv, **hub_info})
                return

            if path == "/api/frame.jpg":
                frame, ctype = app_state.driver.get_frame()
                if not frame:
                    self._send_json(503, {"ok": False, "error": "Camera frame not available"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype or mimetypes.guess_type("frame.jpg")[0] or "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(frame)))
                self.end_headers()
                self.wfile.write(frame)
                return

            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                self._send_json(400, {"ok": False, "error": "Invalid JSON"})
                return

            if path == "/api/hub":
                app_state.set_hub(str(body.get("hub_url") or ""), str(body.get("api_key") or ""))
                self._send_json(200, {"ok": True, **app_state.hub_snapshot()})
                return

            if path == "/api/pan":
                deg = clamp_pan_deg(body.get("deg", 90))
                res = app_state.driver.set_pan(deg)
                self._send_json(200 if res.get("ok") else 503, res)
                return

            if path == "/api/scan-track":
                try:
                    res = app_state.scan_and_track()
                    self._send_json(200 if res.get("ok") else 503, res)
                except Exception as exc:
                    self._send_json(502, {"ok": False, "error": str(exc)})
                return

            self._send_json(404, {"ok": False, "error": "Not found"})

    return CompanionHandler


def build_driver(name: str, elegoo_host: str, sample_image: str = "") -> BaseDeskDriver:
    if name == "elegoo":
        return ElegooDeskDriver(host=elegoo_host)
    if name == "webcam":
        return WebcamDeskDriver()
    return SimDeskDriver(sample_image=sample_image)


def main() -> int:
    ap = argparse.ArgumentParser(description="RAMDeck Always-On Desktop AI Companion")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8776)
    ap.add_argument("--driver", choices=["sim", "webcam", "elegoo"], default="sim")
    ap.add_argument("--elegoo-host", default="ramdeck-rover.local")
    ap.add_argument("--sample-image", default="", help="Optional local JPEG/PNG displayed in sim Desk Mode")
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--api-key", default="")
    args = ap.parse_args()

    driver = build_driver(args.driver, args.elegoo_host, sample_image=args.sample_image)
    driver.start()
    app_state = CompanionState(driver=driver, hub_url=args.hub, api_key=args.api_key)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(app_state))
    print(f"RAMDeck Desk Companion ready at http://{args.host}:{args.port}/ (driver={args.driver}, hub={app_state.hub_url})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        driver.stop()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
