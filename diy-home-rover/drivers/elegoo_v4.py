from __future__ import annotations

import json
import re
import socket
import threading
import time
import urllib.request
from typing import Any

from .base import RobotDriver

ACTION_TO_D1 = {
    "left": 1,
    "right": 2,
    "forward": 3,
    "backward": 4,
    "reverse": 4,
}

_REPLY_RE = re.compile(r"\{([A-Za-z0-9\-]+)_([^}]*)\}")


def clamp_duration_ms(value: Any) -> int:
    try:
        ms = int(value)
    except Exception:
        ms = 350
    return max(50, min(1200, ms))


def clamp_speed(value: Any) -> int:
    try:
        spd = int(value)
    except Exception:
        spd = 110
    return max(0, min(200, spd))


def clamp_pan_deg(value: Any) -> int:
    try:
        deg = int(round(float(value)))
    except Exception:
        deg = 90
    return max(20, min(160, deg))


class ElegooV4Driver(RobotDriver):
    """Stock ELEGOO Smart Robot Car V4.0 driver over AP/LAN TCP :100 and MJPEG :81/stream."""

    driver_name = "elegoo"

    def __init__(
        self,
        host: str = "192.168.4.1",
        control_port: int = 100,
        stream_port: int = 80,
        stream_path: str = "/Test",
        capture_port: int | None = None,
        command_timeout: float = 1.5,
        vflip: bool | None = None,
        hmirror: bool | None = None,
    ) -> None:
        self.host = str(host or "192.168.4.1").strip()
        self.control_port = int(control_port)
        self.stream_port = int(stream_port)
        self.stream_path = str(stream_path or "/Test") if str(stream_path or "").startswith("/") else f"/{stream_path}"
        self.capture_port = int(capture_port) if capture_port is not None else 80
        self.command_timeout = float(command_timeout)
        self.vflip = None if vflip is None else bool(vflip)
        self.hmirror = None if hmirror is None else bool(hmirror)

        self._stop_event = threading.Event()
        self._tcp_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._tcp_thread: threading.Thread | None = None
        self._stream_thread: threading.Thread | None = None

        self._connected = False
        self._stream_connected = False
        self._last_error = ""
        self._last_tcp_rx = 0.0

        self._seq_lock = threading.Lock()
        self._seq = 0
        self._pending: dict[str, tuple[threading.Event, list[str]]] = {}

        self._frame_lock = threading.Lock()
        self._latest_jpeg: bytes | None = None
        self._latest_frame_ts = 0.0
        self._fps_ts_window: list[float] = []

        self._pan_deg = 90
        self._last_sonar_cm: float | None = None
        self._last_on_ground: bool | None = None
        self._last_action = "stop"
        self._last_cmd_ts = 0.0

    def connect(self) -> dict[str, Any]:
        self.disconnect()
        self._stop_event.clear()
        self._last_error = ""
        self._open_tcp_once()
        self._tcp_thread = threading.Thread(target=self._tcp_loop, name="elegoo-tcp", daemon=True)
        self._stream_thread = threading.Thread(target=self._stream_loop, name="elegoo-mjpeg", daemon=True)
        self._tcp_thread.start()
        self._stream_thread.start()
        return self.status()

    def disconnect(self) -> None:
        self._stop_event.set()
        if self._connected:
            try:
                self._send_raw_json({"H": self._next_id(), "N": 100})
            except Exception:
                pass
        self._close_sock()
        for thr in (self._tcp_thread, self._stream_thread):
            if thr and thr.is_alive() and thr is not threading.current_thread():
                thr.join(timeout=1.0)
        self._tcp_thread = None
        self._stream_thread = None
        self._connected = False
        self._stream_connected = False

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
            for ev, _box in self._pending.values():
                ev.set()
            self._pending.clear()

    def _open_tcp_once(self) -> bool:
        try:
            sock = socket.create_connection((self.host, self.control_port), timeout=2.0)
            sock.settimeout(0.4)
            with self._tcp_lock:
                if self._sock is not None:
                    try:
                        self._sock.close()
                    except Exception:
                        pass
                self._sock = sock
            self._connected = True
            self._last_error = ""
            return True
        except Exception as exc:
            self._connected = False
            self._last_error = f"Control connection failed ({self.host}:{self.control_port}): {exc}"
            return False

    def _send_raw_bytes(self, payload: bytes) -> bool:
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

    def _send_raw_json(self, doc: dict[str, Any]) -> bool:
        return self._send_raw_bytes(json.dumps(doc, separators=(",", ":")).encode("utf-8"))

    def _send_and_wait(self, doc: dict[str, Any], timeout: float | None = None) -> str | None:
        if not self._connected and not self._open_tcp_once():
            return None
        hid = str(doc.get("H") or self._next_id())
        doc = {**doc, "H": hid}
        ev = threading.Event()
        box: list[str] = []
        with self._seq_lock:
            self._pending[hid] = (ev, box)
        try:
            if not self._send_raw_json(doc):
                return None
            ev.wait(timeout=self.command_timeout if timeout is None else timeout)
            return box[0] if box else None
        finally:
            with self._seq_lock:
                self._pending.pop(hid, None)

    def _handle_tcp_buffer(self, buf: str) -> str:
        while True:
            start = buf.find("{")
            if start < 0:
                return ""
            end = buf.find("}", start)
            if end < 0:
                return buf[start:]
            token = buf[start : end + 1]
            buf = buf[end + 1 :]
            self._last_tcp_rx = time.time()
            if token == "{Heartbeat}":
                continue
            m = _REPLY_RE.fullmatch(token)
            if not m:
                continue
            hid, val = m.group(1), m.group(2)
            with self._seq_lock:
                entry = self._pending.get(hid)
            if entry is not None:
                ev, box = entry
                if not box:
                    box.append(val)
                ev.set()

    def _tcp_loop(self) -> None:
        buf = ""
        last_hb = 0.0
        while not self._stop_event.is_set():
            if not self._connected:
                if not self._open_tcp_once():
                    self._stop_event.wait(1.5)
                    continue
                buf = ""
                last_hb = 0.0

            now = time.time()
            if now - last_hb >= 1.0:
                if self._send_raw_bytes(b"{Heartbeat}"):
                    last_hb = now
                else:
                    self._stop_event.wait(0.8)
                    continue

            with self._tcp_lock:
                sock = self._sock
            if sock is None:
                self._stop_event.wait(0.2)
                continue
            try:
                chunk = sock.recv(1024)
                if not chunk:
                    self._last_error = "Control connection closed by car."
                    self._close_sock()
                    self._stop_event.wait(0.8)
                    continue
                buf = self._handle_tcp_buffer(buf + chunk.decode("utf-8", errors="ignore"))
            except socket.timeout:
                continue
            except Exception as exc:
                self._last_error = f"Control socket error: {exc}"
                self._close_sock()
                self._stop_event.wait(0.8)

    def _record_frame(self, jpeg: bytes) -> None:
        now = time.time()
        with self._frame_lock:
            self._latest_jpeg = jpeg
            self._latest_frame_ts = now
            self._fps_ts_window.append(now)
            cutoff = now - 3.0
            self._fps_ts_window = [t for t in self._fps_ts_window if t >= cutoff]

    def _current_fps(self) -> float:
        now = time.time()
        with self._frame_lock:
            cutoff = now - 3.0
            ts = [t for t in self._fps_ts_window if t >= cutoff]
            if len(ts) < 2:
                return 0.0
            span = max(0.001, ts[-1] - ts[0])
            return round((len(ts) - 1) / span, 1)

    def _try_capture_fallback(self) -> bool:
        cap_url = f"http://{self.host}:{self.capture_port}/capture"
        try:
            with urllib.request.urlopen(cap_url, timeout=2.0) as resp:
                data = resp.read()
            if data and data.startswith(b"\xff\xd8") and b"\xff\xd9" in data:
                self._record_frame(data)
                self._stream_connected = True
                return True
        except Exception:
            pass
        return False

    def _apply_camera_orientation(self) -> None:
        for var, setting in (("vflip", self.vflip), ("hmirror", self.hmirror)):
            if setting is None:
                continue
            val = 1 if setting else 0
            ctrl_url = f"http://{self.host}:{self.capture_port}/control?var={var}&val={val}"
            try:
                with urllib.request.urlopen(ctrl_url, timeout=2.0) as _resp:
                    _resp.read(64)
            except Exception:
                pass

    def _stream_loop(self) -> None:
        primary_url = f"http://{self.host}:{self.stream_port}{self.stream_path}"
        candidates = [primary_url]
        alt_url = f"http://{self.host}:81/stream"
        if alt_url not in candidates:
            candidates.append(alt_url)
        while not self._stop_event.is_set():
            got_any_frame = False
            last_stream_err = ""
            self._apply_camera_orientation()
            for stream_url in candidates:
                if self._stop_event.is_set():
                    break
                try:
                    req = urllib.request.Request(stream_url, headers={"User-Agent": "RAMDeck-Rover/1.0"})
                    with urllib.request.urlopen(req, timeout=3.0) as resp:
                        self._stream_connected = True
                        raw = bytearray()
                        while not self._stop_event.is_set():
                            chunk = resp.read(4096)
                            if not chunk:
                                break
                            raw.extend(chunk)
                            if len(raw) > 512_000:
                                del raw[:-128_000]
                            while True:
                                s_idx = raw.find(b"\xff\xd8")
                                if s_idx < 0:
                                    break
                                e_idx = raw.find(b"\xff\xd9", s_idx + 2)
                                if e_idx < 0:
                                    if s_idx > 0:
                                        del raw[:s_idx]
                                    break
                                jpeg = bytes(raw[s_idx : e_idx + 2])
                                del raw[: e_idx + 2]
                                if len(jpeg) > 512:
                                    self._record_frame(jpeg)
                                    self._last_error = ""
                                    got_any_frame = True
                    if got_any_frame:
                        break
                except Exception as exc:
                    self._stream_connected = False
                    last_stream_err = f"Camera stream unavailable ({stream_url}): {exc}"
            if not got_any_frame and not self._stop_event.is_set():
                self._stream_connected = False
                if not self._try_capture_fallback() and last_stream_err:
                    self._last_error = self._last_error or last_stream_err
                self._stop_event.wait(0.8)

    def get_frame(self) -> tuple[bytes | None, float]:
        with self._frame_lock:
            return self._latest_jpeg, self._latest_frame_ts

    def get_sensors(self, include_ground: bool = True) -> dict[str, Any]:
        sonar_cm = self._last_sonar_cm
        on_ground = self._last_on_ground
        if self._connected:
            raw_dist = self._send_and_wait({"N": 21, "D1": 2}, timeout=self.command_timeout)
            if raw_dist is not None:
                try:
                    sonar_cm = float(int(raw_dist.strip()))
                    self._last_sonar_cm = sonar_cm
                except Exception:
                    pass
            if include_ground or self._last_on_ground is None:
                raw_gnd = self._send_and_wait({"N": 23}, timeout=self.command_timeout)
                if raw_gnd is not None:
                    txt = raw_gnd.strip().lower()
                    if txt in ("true", "false"):
                        # ELEGOO firmware sends "false" when on ground, "true" when lifted off ground.
                        on_ground = (txt == "false")
                        self._last_on_ground = on_ground
        return {
            "sonar_cm": sonar_cm,
            "on_ground": on_ground,
            "pan_deg": self._pan_deg,
            "connected": self._connected,
            "stream_connected": self._stream_connected,
            "fps": self._current_fps(),
        }

    def send_cmd(
        self,
        action: str,
        speed: int = 110,
        duration_ms: int = 350,
        pan_deg: int | None = None,
    ) -> dict[str, Any]:
        act = str(action or "stop").strip().lower()
        spd = clamp_speed(speed)
        dur = clamp_duration_ms(duration_ms)
        reply: str | None = None

        if pan_deg is not None:
            deg = clamp_pan_deg(pan_deg)
            self._pan_deg = deg
            reply = self._send_and_wait({"N": 5, "D1": 1, "D2": deg}, timeout=self.command_timeout)
            if act == "stop":
                self._last_action = "pan"
                self._last_cmd_ts = time.time()
                return {"ok": reply is not None, "action": "pan", "pan_deg": deg, "reply": reply}

        if act == "stop":
            return self.emergency_stop()

        d1 = ACTION_TO_D1.get(act)
        if d1 is None:
            return {"ok": False, "error": f"Unknown action: {act}"}

        reply = self._send_and_wait(
            {"N": 2, "D1": d1, "D2": spd, "T": dur},
            timeout=self.command_timeout,
        )
        self._last_action = act
        self._last_cmd_ts = time.time()
        return {
            "ok": self._connected,
            "action": act,
            "d1": d1,
            "speed": spd,
            "duration_ms": dur,
            "reply": reply,
        }

    def emergency_stop(self) -> dict[str, Any]:
        ok = False
        if self._connected:
            ok = self._send_raw_json({"H": self._next_id(), "N": 100})
        self._last_action = "stop"
        self._last_cmd_ts = time.time()
        return {"ok": ok or not self._connected, "action": "stop"}

    def scan_pan(self) -> dict[str, float | None]:
        results: dict[str, float | None] = {}
        for label, angle in (("left_cm", 140), ("center_cm", 90), ("right_cm", 40)):
            self.send_cmd("stop", speed=0, duration_ms=50, pan_deg=angle)
            time.sleep(0.28)
            raw = self._send_and_wait({"N": 21, "D1": 2}, timeout=self.command_timeout)
            try:
                results[label] = float(int(str(raw).strip())) if raw is not None else None
            except Exception:
                results[label] = None
        self.send_cmd("stop", speed=0, duration_ms=50, pan_deg=90)
        return results

    def status(self) -> dict[str, Any]:
        return {
            "driver": self.driver_name,
            "host": self.host,
            "control_port": self.control_port,
            "stream_port": self.stream_port,
            "connected": self._connected,
            "stream_connected": self._stream_connected,
            "fps": self._current_fps(),
            "pan_deg": self._pan_deg,
            "sonar_cm": self._last_sonar_cm,
            "on_ground": self._last_on_ground,
            "last_action": self._last_action,
            "last_error": self._last_error,
        }
