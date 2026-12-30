from __future__ import annotations

import io
import math
import threading
import time
from typing import Any

from .base import RobotDriver

try:
    from PIL import Image, ImageDraw
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False

# Minimal valid 1x1 JPEG fallback if Pillow is absent
_MIN_JPEG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00"
    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
    b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
    b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01"
    b"\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01"
    b"\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08"
    b"\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xfb\xd3\xff\xd9"
)


class SimulatorDriver(RobotDriver):
    """Zero-hardware 400x300 cm room simulator for testing Rover controls, patrol, and collection."""

    driver_name = "sim"

    def __init__(self) -> None:
        self.room_w = 400.0
        self.room_h = 300.0
        self.obstacles: list[tuple[float, float, float, float, str]] = [
            (95.0, 65.0, 145.0, 115.0, "Box A"),
            (235.0, 55.0, 295.0, 125.0, "Box B"),
            (130.0, 190.0, 195.0, 245.0, "Box C"),
            (295.0, 185.0, 350.0, 240.0, "Box D"),
        ]
        self._lock = threading.Lock()
        self._x = 55.0
        self._y = 150.0
        self._heading_deg = 0.0
        self._pan_deg = 90
        self._last_action = "stop"
        self._connected = True
        self._rover_radius = 12.0
        self._latest_jpeg: bytes = b""
        self._latest_ts: float = 0.0
        self._render_frame()

    def connect(self) -> dict[str, Any]:
        with self._lock:
            self._connected = True
            self._render_frame()
        return self.status()

    def disconnect(self) -> None:
        with self._lock:
            self._last_action = "stop"
            self._connected = False

    def _point_hits_obstacle(self, x: float, y: float, margin: float = 0.0) -> bool:
        if x < margin or x > self.room_w - margin or y < margin or y > self.room_h - margin:
            return True
        for x0, y0, x1, y1, _label in self.obstacles:
            if (x0 - margin) <= x <= (x1 + margin) and (y0 - margin) <= y <= (y1 + margin):
                return True
        return False

    def _raycast_cm(self, angle_deg: float, max_cm: float = 200.0) -> float:
        rad = math.radians(angle_deg)
        dx = math.cos(rad)
        dy = math.sin(rad)
        step = 2.0
        d = 4.0
        while d <= max_cm:
            px = self._x + dx * d
            py = self._y + dy * d
            if self._point_hits_obstacle(px, py, margin=1.0):
                return round(d, 1)
            d += step
        return max_cm

    def _look_angle_deg(self) -> float:
        # pan_deg: 90=straight, 140=left (-50 deg in y-down coords), 40=right (+50 deg)
        return self._heading_deg - (self._pan_deg - 90.0)

    def _render_frame(self) -> None:
        now = time.time()
        if not _HAS_PIL:
            self._latest_jpeg = _MIN_JPEG
            self._latest_ts = now
            return

        w, h = 320, 240
        img = Image.new("RGB", (w, h), (15, 23, 42))
        draw = ImageDraw.Draw(img)

        # Left half: pseudo first-person camera perspective
        fp_w = 160
        draw.rectangle([0, 0, fp_w, 120], fill=(24, 34, 56))
        draw.rectangle([0, 120, fp_w, h], fill=(38, 49, 68))
        look_ang = self._look_angle_deg()
        num_cols = 32
        col_w = fp_w / num_cols
        fov = 60.0
        for i in range(num_cols):
            rel = ((i + 0.5) / num_cols - 0.5) * fov
            dist = self._raycast_cm(look_ang + rel, max_cm=220.0)
            corrected = max(8.0, dist * math.cos(math.radians(rel)))
            wall_h = min(190.0, 2400.0 / corrected)
            shade = max(55, min(225, int(235 - corrected * 0.85)))
            color = (int(shade * 0.28), int(shade * 0.72), int(shade * 0.62)) if dist < 40 else (int(shade * 0.48), int(shade * 0.58), int(shade * 0.74))
            if dist < 26:
                color = (225, 82, 74)
            x0 = int(i * col_w)
            x1 = int((i + 1) * col_w) + 1
            y0 = int(120 - wall_h / 2)
            y1 = int(120 + wall_h / 2)
            draw.rectangle([x0, y0, x1, y1], fill=color)
        draw.line([(0, 120), (fp_w, 120)], fill=(148, 163, 184), width=1)
        draw.text((8, 6), "CAM VIEW (SIM)", fill=(226, 232, 240))

        # Right half: top-down room minimap
        mx0, my0, mw, mh = 166, 28, 148, 111
        sx = mw / self.room_w
        sy = mh / self.room_h
        draw.rectangle([mx0, my0, mx0 + mw, my0 + mh], fill=(22, 32, 50), outline=(71, 85, 105), width=2)
        for ox0, oy0, ox1, oy1, _lbl in self.obstacles:
            draw.rectangle(
                [mx0 + ox0 * sx, my0 + oy0 * sy, mx0 + ox1 * sx, my0 + oy1 * sy],
                fill=(180, 130, 82),
                outline=(226, 184, 128),
            )
        rx = mx0 + self._x * sx
        ry = my0 + self._y * sy
        sonar = self._raycast_cm(look_ang, max_cm=200.0)
        rad = math.radians(look_ang)
        bx = mx0 + (self._x + math.cos(rad) * sonar) * sx
        by = my0 + (self._y + math.sin(rad) * sonar) * sy
        beam_col = (248, 113, 113) if sonar < 28 else (52, 211, 153)
        draw.line([(rx, ry), (bx, by)], fill=beam_col, width=2)
        draw.ellipse([rx - 5, ry - 5, rx + 5, ry + 5], fill=(16, 185, 129), outline=(255, 255, 255))
        draw.text((168, 6), "ROOM MAP", fill=(226, 232, 240))
        draw.text((168, 152), f"Sonar: {sonar:.1f} cm", fill=beam_col)
        draw.text((168, 170), f"Heading: {self._heading_deg % 360:.0f} deg", fill=(203, 213, 225))
        draw.text((168, 188), f"Pan: {self._pan_deg} deg", fill=(203, 213, 225))
        draw.text((168, 206), f"Last: {self._last_action}", fill=(148, 163, 184))

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=78)
        self._latest_jpeg = buf.getvalue()
        self._latest_ts = now

    def get_frame(self) -> tuple[bytes | None, float]:
        with self._lock:
            self._render_frame()
            return self._latest_jpeg, self._latest_ts

    def get_sensors(self, include_ground: bool = True) -> dict[str, Any]:
        with self._lock:
            sonar = self._raycast_cm(self._look_angle_deg(), max_cm=200.0)
            return {
                "sonar_cm": sonar,
                "on_ground": True,
                "pan_deg": self._pan_deg,
                "connected": self._connected,
                "stream_connected": self._connected,
                "fps": 12.0 if self._connected else 0.0,
            }

    def send_cmd(
        self,
        action: str,
        speed: int = 110,
        duration_ms: int = 350,
        pan_deg: int | None = None,
    ) -> dict[str, Any]:
        act = str(action or "stop").strip().lower()
        dur = max(50, min(1200, int(duration_ms)))
        spd = max(0, min(200, int(speed)))
        with self._lock:
            if pan_deg is not None:
                self._pan_deg = max(20, min(160, int(round(float(pan_deg)))))
            step_cm = (spd / 120.0) * (dur / 1000.0) * 58.0
            turn_deg = (spd / 120.0) * (dur / 1000.0) * 115.0
            blocked = False
            if act == "forward":
                rad = math.radians(self._heading_deg)
                nx = self._x + math.cos(rad) * step_cm
                ny = self._y + math.sin(rad) * step_cm
                if not self._point_hits_obstacle(nx, ny, margin=self._rover_radius):
                    self._x, self._y = nx, ny
                else:
                    blocked = True
            elif act in ("backward", "reverse"):
                rad = math.radians(self._heading_deg)
                nx = self._x - math.cos(rad) * step_cm
                ny = self._y - math.sin(rad) * step_cm
                if not self._point_hits_obstacle(nx, ny, margin=self._rover_radius):
                    self._x, self._y = nx, ny
                else:
                    blocked = True
            elif act == "left":
                self._heading_deg = (self._heading_deg - turn_deg) % 360.0
            elif act == "right":
                self._heading_deg = (self._heading_deg + turn_deg) % 360.0
            elif act == "stop":
                pass
            else:
                return {"ok": False, "error": f"Unknown action: {act}"}
            self._last_action = "pan" if (act == "stop" and pan_deg is not None) else act
            self._render_frame()
            sonar = self._raycast_cm(self._look_angle_deg(), max_cm=200.0)
            return {
                "ok": True,
                "action": self._last_action,
                "blocked": blocked,
                "sonar_cm": sonar,
                "x": round(self._x, 1),
                "y": round(self._y, 1),
                "heading_deg": round(self._heading_deg, 1),
                "pan_deg": self._pan_deg,
            }

    def emergency_stop(self) -> dict[str, Any]:
        with self._lock:
            self._last_action = "stop"
            self._render_frame()
        return {"ok": True, "action": "stop"}

    def status(self) -> dict[str, Any]:
        sensors = self.get_sensors()
        with self._lock:
            return {
                "driver": self.driver_name,
                "host": "simulator",
                "connected": self._connected,
                "stream_connected": self._connected,
                "fps": sensors["fps"],
                "pan_deg": self._pan_deg,
                "sonar_cm": sensors["sonar_cm"],
                "on_ground": True,
                "x": round(self._x, 1),
                "y": round(self._y, 1),
                "heading_deg": round(self._heading_deg, 1),
                "last_action": self._last_action,
                "last_error": "",
            }
