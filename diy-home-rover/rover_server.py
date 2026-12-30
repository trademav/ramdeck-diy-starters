#!/usr/bin/env python3
"""RAMDeck Autonomous Home Rover local bridge server.

Connects to an ELEGOO Smart Robot Car V4.0 (or built-in room simulator),
auto-registers inside RAMDeck Hub Dashboard (/vision/rover/), and exposes
safe bounded controls, autonomous exploration logging, AI driving, and
plain-English Home Patrol checklists.
"""

from __future__ import annotations

import argparse
import base64
import collections
import io
import json
import os
import pathlib
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from drivers import ElegooV4Driver, RobotDriver, SimulatorDriver  # noqa: E402
try:
    import teacher_distill as _distill  # noqa: E402
except Exception:
    _distill = None  # type: ignore[assignment]

try:
    from PIL import Image
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False


def _utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _detect_local_ip_for_url(target_url: str) -> str:
    host = "8.8.8.8"
    port = 80
    m = re.match(r"^https?://([^/:]+)(?::(\d+))?", str(target_url or ""))
    if m:
        host = m.group(1)
        port = int(m.group(2) or (443 if target_url.startswith("https") else 80))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((host, port))
        return sock.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        sock.close()


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    method: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method or ("POST" if payload is not None else "GET"),
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _jpeg_gray_delta(a: bytes | None, b: bytes | None) -> float | None:
    if not a or not b or not _HAS_PIL:
        return None
    try:
        ia = Image.open(io.BytesIO(a)).convert("L").resize((48, 36))
        ib = Image.open(io.BytesIO(b)).convert("L").resize((48, 36))
        pa = list(ia.getdata())
        pb = list(ib.getdata())
        if not pa or len(pa) != len(pb):
            return None
        return sum(abs(x - y) for x, y in zip(pa, pb)) / float(len(pa))
    except Exception:
        return None


def _parse_json_object(raw: str) -> dict[str, Any]:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        m = re.search(r"\{[\s\S]*\}", txt)
        if not m:
            return {}
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}


class RoverController:
    def __init__(
        self,
        *,
        hub_url: str,
        data_dir: pathlib.Path,
        driver_kind: str = "sim",
        elegoo_host: str = "192.168.4.1",
        elegoo_vflip: bool = False,
    ) -> None:
        self.hub_url = str(hub_url or "").strip().rstrip("/")
        self.data_dir = pathlib.Path(data_dir)
        self.episodes_dir = self.data_dir / "episodes"
        self.frames_dir = self.episodes_dir / "frames"
        self.episodes_log = self.episodes_dir / "frames.jsonl"
        self.graded_log = self.episodes_dir / "graded.jsonl"
        self.models_dir = self.data_dir / "models"
        self.student_model_path = self.models_dir / "rover_student.pt"
        self.student_meta_path = self.models_dir / "rover_student_meta.json"
        self.calibration_path = self.data_dir / "calibration.json"
        self.benchmarks_dir = self.data_dir / "benchmarks"
        self.benchmark_path = self.benchmarks_dir / "latest.json"
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.benchmarks_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self.elegoo_host = str(elegoo_host or "192.168.4.1").strip()
        self.elegoo_vflip = bool(elegoo_vflip)
        self.driver: RobotDriver = self._make_driver(driver_kind, self.elegoo_host)
        self.mode = "manual"  # manual | explore | ai_drive | student_drive
        self.brake_cm = 25.0
        self.speed_cap = 115
        self.pulse_ms = 350
        self.floor_type = "hardwood"
        self.calibrated_at: str | None = None
        self.simultaneous_grade = False
        self._load_calibration()

        self.last_reason = "Ready in manual mode."
        self.last_sonar_cm: float | None = None
        self.last_decision_ms = 0
        self.last_probs: dict[str, float] = {}
        self.last_confidence: float = 0.0
        self.last_pan_scan: dict[str, float | None] = {"left_cm": None, "center_cm": None, "right_cm": None}
        self._student_tick: int = 0
        self.episode_count = self._count_existing_episodes()
        self.collision_count = 0
        self.stuck_count = 0

        self._student_predictor: Any = None
        self._job_lock = threading.Lock()
        self._grade_stop = threading.Event()
        self._train_stop = threading.Event()
        self._grade_state: dict[str, Any] = {"running": False, "done": 0, "total": 0, "teacher_calls": 0, "fast_kept": 0, "errors": 0, "error": ""}
        self._train_state: dict[str, Any] = {"running": False, "epoch": 0, "total_epochs": 0, "train_loss": 0.0, "train_acc": 0.0, "val_acc": 0.0, "history": [], "error": ""}
        self.tinyml_bench_path = self.models_dir / "tinyml_benchmark.json"
        self.tinyml_runs_path = self.models_dir / "tinyml_runs.json"
        self.patrol_dir = self.data_dir / "patrol"
        self.patrol_dir.mkdir(parents=True, exist_ok=True)
        self._patrol_sweep_lock = threading.Lock()
        self._patrol_sweep_state: dict[str, Any] = {
            "running": False,
            "sector": 0,
            "total_sectors": 0,
            "overall_verdict": "",
            "alert_count": 0,
            "kb_saved": False,
            "kb_chunks": 0,
            "note_id": "",
            "sectors": [],
            "error": "",
            "finished_at": "",
        }
        self._tinyml_lock = threading.Lock()
        self._tinyml_state: dict[str, Any] = {
            "distilling": False,
            "running": False,
            "phase": "idle",
            "mode": "",
            "error": "",
            "benchmark": self._load_json_file(self.tinyml_bench_path),
            "chip_benchmark": None,
            "runs": self._load_json_file(self.tinyml_runs_path) or {},
        }

        self._recent_frames: collections.deque[dict[str, Any]] = collections.deque(maxlen=6)
        self._last_forward_frame: bytes | None = None
        self._low_delta_streak = 0
        self._stop_event = threading.Event()
        self._loop_thread: threading.Thread | None = None
        self._sim_grade_thread: threading.Thread | None = None

    def _make_driver(self, kind: str, host: str) -> RobotDriver:
        if str(kind or "").strip().lower() == "elegoo":
            if self.elegoo_vflip:
                return ElegooV4Driver(host=host, vflip=True, hmirror=False)
            return ElegooV4Driver(host=host)
        return SimulatorDriver()

    def _count_jsonl_lines(self, path: pathlib.Path) -> int:
        if not path.exists():
            return 0
        try:
            with path.open("r", encoding="utf-8") as fh:
                return sum(1 for ln in fh if ln.strip())
        except Exception:
            return 0

    def _count_existing_episodes(self) -> int:
        return self._count_jsonl_lines(self.episodes_log)

    def _load_student_meta(self) -> dict[str, Any] | None:
        if not self.student_meta_path.exists():
            return None
        try:
            obj = json.loads(self.student_meta_path.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None

    def _ensure_student_predictor(self) -> Any:
        if self._student_predictor is not None:
            return self._student_predictor
        if _distill is None or not getattr(_distill, "TORCH_AVAILABLE", False):
            return None
        if not self.student_model_path.exists():
            return None
        try:
            self._student_predictor = _distill.StudentPredictor(self.student_model_path)
            return self._student_predictor
        except Exception:
            return None

    def _load_calibration(self) -> None:
        if not self.calibration_path.exists():
            return
        try:
            obj = json.loads(self.calibration_path.read_text(encoding="utf-8"))
            if not isinstance(obj, dict):
                return
            if "brake_cm" in obj:
                self.brake_cm = max(12.0, min(80.0, float(obj["brake_cm"])))
            if "speed_cap" in obj:
                self.speed_cap = max(50, min(200, int(obj["speed_cap"])))
            if "pulse_ms" in obj:
                self.pulse_ms = max(80, min(1000, int(obj["pulse_ms"])))
            if obj.get("floor_type"):
                self.floor_type = str(obj["floor_type"]).strip().lower()[:32]
            if obj.get("calibrated_at"):
                self.calibrated_at = str(obj["calibrated_at"])
        except Exception:
            pass

    def get_calibration(self) -> dict[str, Any]:
        return {
            "ok": True,
            "brake_cm": self.brake_cm,
            "speed_cap": self.speed_cap,
            "pulse_ms": self.pulse_ms,
            "floor_type": self.floor_type,
            "calibrated_at": self.calibrated_at,
            "saved": self.calibration_path.exists(),
        }

    def save_calibration(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "brake_cm" in body:
                try:
                    self.brake_cm = max(12.0, min(80.0, float(body["brake_cm"])))
                except Exception:
                    pass
            if "speed_cap" in body:
                try:
                    self.speed_cap = max(50, min(200, int(body["speed_cap"])))
                except Exception:
                    pass
            if "pulse_ms" in body:
                try:
                    self.pulse_ms = max(80, min(1000, int(body["pulse_ms"])))
                except Exception:
                    pass
            if body.get("floor_type"):
                self.floor_type = str(body["floor_type"]).strip().lower()[:32]
            self.calibrated_at = _utc_iso()
            payload = {
                "brake_cm": self.brake_cm,
                "speed_cap": self.speed_cap,
                "pulse_ms": self.pulse_ms,
                "floor_type": self.floor_type,
                "calibrated_at": self.calibrated_at,
            }
            self.calibration_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return {"ok": True, **payload, "saved": True}

    def get_benchmark_latest(self) -> dict[str, Any]:
        if not self.benchmark_path.exists():
            return {"ok": True, "benchmark": None}
        try:
            obj = json.loads(self.benchmark_path.read_text(encoding="utf-8"))
            return {"ok": True, "benchmark": obj if isinstance(obj, dict) else None}
        except Exception:
            return {"ok": True, "benchmark": None}

    def record_benchmark(self, body: dict[str, Any]) -> dict[str, Any]:
        phase = str(body.get("phase") or "").strip().lower()
        data = body.get("data")
        if phase not in ("before", "after", "patrol") or not isinstance(data, dict):
            return {"ok": False, "error": "Provide phase ('before'|'after'|'patrol') and dict data."}
        with self._lock:
            existing: dict[str, Any] = {}
            if self.benchmark_path.exists():
                try:
                    raw = json.loads(self.benchmark_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        existing = raw
                except Exception:
                    existing = {}
            existing[phase] = {**data, "recorded_at": _utc_iso()}
            existing["updated_at"] = _utc_iso()
            self.benchmark_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        return {"ok": True, "benchmark": existing}

    def start(self) -> None:
        self.driver.connect()
        self._stop_event.clear()
        self._loop_thread = threading.Thread(target=self._autonomy_loop, name="rover-loop", daemon=True)
        self._loop_thread.start()
        self._sim_grade_thread = threading.Thread(target=self._simultaneous_grade_loop, name="rover-sim-grade", daemon=True)
        self._sim_grade_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.driver.emergency_stop()
        for thr in (self._loop_thread, self._sim_grade_thread):
            if thr and thr.is_alive():
                thr.join(timeout=1.5)
        self.driver.disconnect()

    def _simultaneous_grade_loop(self) -> None:
        """Asynchronously grade newly captured mistake/obstacle frames while exploring."""
        while not self._stop_event.is_set():
            self._stop_event.wait(2.5)
            if self._stop_event.is_set():
                break
            if self.mode != "explore" or not self.simultaneous_grade:
                continue
            if _distill is None or not self.hub_url:
                continue
            with self._job_lock:
                if self._grade_state.get("running"):
                    continue
                self._grade_state = {
                    **self._grade_state,
                    "running": True,
                    "error": "",
                    "mode": "simultaneous",
                }
            try:
                res = _distill.auto_grade_episodes(
                    self.episodes_log,
                    self.frames_dir,
                    self.graded_log,
                    self.hub_url,
                    grade_all=False,
                    brake_cm=self.brake_cm,
                    max_frames=4,
                    progress_cb=lambda p: self._update_grade_state(p),
                    stop_event=self._stop_event,
                )
                with self._job_lock:
                    self._grade_state["running"] = False
                    self._grade_state["result"] = res
            except Exception as exc:
                with self._job_lock:
                    self._grade_state["running"] = False
                    self._grade_state["error"] = str(exc)

    def switch_driver(self, kind: str, elegoo_host: str | None = None) -> dict[str, Any]:
        target_kind = str(kind or "sim").strip().lower()
        if target_kind not in ("sim", "elegoo"):
            return {"ok": False, "error": "Driver must be 'sim' or 'elegoo'."}
        with self._lock:
            self.mode = "manual"
            if elegoo_host:
                self.elegoo_host = str(elegoo_host).strip()
            old = self.driver
            old.disconnect()
            self.driver = self._make_driver(target_kind, self.elegoo_host)
            self._recent_frames.clear()
            self._last_forward_frame = None
            self._low_delta_streak = 0
            st = self.driver.connect()
            self.last_reason = f"Switched to {'ELEGOO V4.0' if target_kind == 'elegoo' else 'Room Simulator'}."
        return {"ok": True, "driver": target_kind, "status": st}

    def set_mode(self, mode: str, *, simultaneous_grade: bool | None = None) -> dict[str, Any]:
        clean = str(mode or "manual").strip().lower()
        if clean not in ("manual", "explore", "ai_drive", "student_drive"):
            return {"ok": False, "error": "Mode must be manual, explore, ai_drive, or student_drive."}
        if clean == "student_drive":
            if _distill is None or not getattr(_distill, "TORCH_AVAILABLE", False):
                return {"ok": False, "error": "PyTorch is required for Trained Student mode."}
            if not self.student_model_path.exists():
                return {"ok": False, "error": "No trained student model yet. Grade frames and train first."}
            if self._ensure_student_predictor() is None:
                return {"ok": False, "error": "Could not load the trained student checkpoint."}
        with self._lock:
            if simultaneous_grade is not None:
                self.simultaneous_grade = bool(simultaneous_grade)
            self.mode = clean
            self._low_delta_streak = 0
            self._last_forward_frame = None
            if clean == "manual":
                self.driver.emergency_stop()
                self.last_reason = "Switched to manual mode."
            elif clean == "explore":
                self.last_reason = (
                    "Autonomous exploration + live Hub grading started."
                    if self.simultaneous_grade
                    else "Autonomous exploration started."
                )
            elif clean == "student_drive":
                self.last_reason = "Trained Student live drive started."
            else:
                self.last_reason = "AI Live Drive started."
        return {"ok": True, "mode": clean, "simultaneous_grade": self.simultaneous_grade}

    def update_config(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "brake_cm" in body:
                try:
                    self.brake_cm = max(12.0, min(80.0, float(body["brake_cm"])))
                except Exception:
                    pass
            if "speed_cap" in body:
                try:
                    self.speed_cap = max(50, min(200, int(body["speed_cap"])))
                except Exception:
                    pass
            if "pulse_ms" in body:
                try:
                    self.pulse_ms = max(80, min(1000, int(body["pulse_ms"])))
                except Exception:
                    pass
            if "simultaneous_grade" in body:
                self.simultaneous_grade = bool(body["simultaneous_grade"])
            return {
                "ok": True,
                "brake_cm": self.brake_cm,
                "speed_cap": self.speed_cap,
                "pulse_ms": self.pulse_ms,
                "simultaneous_grade": self.simultaneous_grade,
            }

    def _log_episode(
        self,
        *,
        jpeg: bytes | None,
        sonar_cm: float | None,
        action: str,
        tag: str,
        reason: str,
        scan_left_cm: float | None = None,
        scan_right_cm: float | None = None,
        rescue_turn: str | None = None,
    ) -> None:
        frame_name = ""
        if jpeg:
            frame_name = f"{int(time.time() * 1000)}_{tag}_{uuid.uuid4().hex[:6]}.jpg"
            try:
                (self.frames_dir / frame_name).write_bytes(jpeg)
            except Exception:
                frame_name = ""
        rec: dict[str, Any] = {
            "ts": _utc_iso(),
            "driver": self.driver.driver_name,
            "mode": self.mode,
            "sonar_cm": sonar_cm,
            "action": action,
            "tag": tag,
            "reason": reason,
            "frame": frame_name,
        }
        if scan_left_cm is not None:
            rec["scan_left_cm"] = round(float(scan_left_cm), 1)
        if scan_right_cm is not None:
            rec["scan_right_cm"] = round(float(scan_right_cm), 1)
        if rescue_turn:
            rec["rescue_turn"] = str(rescue_turn)
        try:
            with self.episodes_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
            self.episode_count += 1
        except Exception:
            pass

    def execute_manual_cmd(
        self,
        action: str,
        *,
        speed: int | None = None,
        duration_ms: int | None = None,
        pan_deg: int | None = None,
    ) -> dict[str, Any]:
        act = str(action or "stop").strip().lower()
        spd = min(self.speed_cap, int(speed)) if speed is not None else self.speed_cap
        dur = min(1000, max(50, int(duration_ms))) if duration_ms is not None else self.pulse_ms
        if act == "forward":
            sensors = self.driver.get_sensors()
            sonar = sensors.get("sonar_cm")
            if isinstance(sonar, (int, float)):
                self.last_sonar_cm = float(sonar)
                if sonar < self.brake_cm:
                    self.driver.emergency_stop()
                    self.last_reason = f"Safety brake blocked forward move ({sonar:.1f} cm < {self.brake_cm:.0f} cm)."
                    return {
                        "ok": False,
                        "blocked_by_sonar": True,
                        "sonar_cm": sonar,
                        "error": self.last_reason,
                    }
        res = self.driver.send_cmd(act, speed=spd, duration_ms=dur, pan_deg=pan_deg)
        if act == "stop" and pan_deg is None:
            self.last_reason = "Stopped."
        elif pan_deg is not None and act == "stop":
            self.last_reason = f"Camera panned to {pan_deg} deg."
        else:
            self.last_reason = f"Commanded {act} ({dur} ms)."
        return res

    def emergency_stop(self) -> dict[str, Any]:
        with self._lock:
            self.mode = "manual"
            res = self.driver.emergency_stop()
            self.last_reason = "Emergency stop triggered. Returned to manual mode."
        return res

    def _run_avoidance_rescue(self, tag: str, reason: str) -> None:
        self.driver.emergency_stop()
        if tag == "collision":
            self.collision_count += 1
        elif tag == "stuck":
            self.stuck_count += 1
        scan = self.driver.scan_pan()
        self.last_pan_scan = dict(scan)
        left_cm = scan.get("left_cm")
        right_cm = scan.get("right_cm")
        left_val = float(left_cm) if isinstance(left_cm, (int, float)) else 0.0
        right_val = float(right_cm) if isinstance(right_cm, (int, float)) else 0.0
        turn = "left" if left_val >= right_val else "right"
        # Save preceding context frames enriched with empirical left/right sonar geometry
        while self._recent_frames:
            snap = self._recent_frames.popleft()
            self._log_episode(
                jpeg=snap.get("jpeg"),
                sonar_cm=snap.get("sonar_cm"),
                action=str(snap.get("action") or "forward"),
                tag=tag,
                reason=reason,
                scan_left_cm=left_cm if isinstance(left_cm, (int, float)) else None,
                scan_right_cm=right_cm if isinstance(right_cm, (int, float)) else None,
                rescue_turn=turn,
            )
        self.driver.send_cmd("backward", speed=min(115, self.speed_cap), duration_ms=380)
        time.sleep(0.42)
        self.last_reason = f"{reason} Backing up and turning {turn} (L={left_val:.0f} cm, R={right_val:.0f} cm)."
        self.driver.send_cmd(turn, speed=min(125, self.speed_cap), duration_ms=420)
        time.sleep(0.46)
        self._last_forward_frame = None
        self._low_delta_streak = 0

    def _ask_hub_vision_action(self, jpeg: bytes, sonar_cm: float | None) -> tuple[str, str, int]:
        if not self.hub_url:
            return "stop", "No Hub URL configured.", 0
        b64 = base64.b64encode(jpeg).decode("ascii")
        sonar_txt = f"{sonar_cm:.0f} cm" if isinstance(sonar_cm, (int, float)) else "unknown"
        payload = {
            "model": "default",
            "temperature": 0.0,
            "max_tokens": 80,
            "use_web": False,
            "use_kb": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are steering a small indoor robot rover. Reply with ONLY valid JSON: "
                        '{"action":"forward|left|right|backward|stop","reason":"short phrase"}. '
                        "Choose forward only when the path ahead looks clear."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Front ultrasonic distance: {sonar_txt}. Pick the safest next step."},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
        }
        t0 = time.perf_counter()
        try:
            resp = _http_json(f"{self.hub_url}/v1/chat/completions", payload, timeout=45.0)
            ms = int((time.perf_counter() - t0) * 1000)
            txt = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            parsed = _parse_json_object(txt)
            act = str(parsed.get("action") or "stop").strip().lower()
            if act not in ("forward", "left", "right", "backward", "stop"):
                act = "stop"
            reason = str(parsed.get("reason") or "AI vision step.")[:140]
            return act, reason, ms
        except Exception as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            return "stop", f"Hub vision unavailable: {exc}", ms

    def _autonomy_loop(self) -> None:
        while not self._stop_event.is_set():
            mode = self.mode
            if mode == "manual":
                self._stop_event.wait(0.25)
                continue

            if mode == "student_drive":
                jpeg, frame_ts = self.driver.get_frame()
                frame_age = (time.time() - frame_ts) if frame_ts else 999.0
                if not jpeg or not frame_ts or frame_age > 2.5:
                    self.driver.emergency_stop()
                    self.last_reason = f"Camera stream paused ({frame_age:.1f}s old) — motors halted for safety."
                    self._stop_event.wait(0.25)
                    continue
                include_gnd = (self._student_tick % 5 == 0)
                self._student_tick += 1
                try:
                    sensors = self.driver.get_sensors(include_ground=include_gnd)
                except TypeError:
                    sensors = self.driver.get_sensors()
                sonar = sensors.get("sonar_cm")
                if isinstance(sonar, (int, float)):
                    self.last_sonar_cm = float(sonar)
                if isinstance(sonar, (int, float)) and sonar < self.brake_cm:
                    self._run_avoidance_rescue("collision", f"Obstacle at {sonar:.1f} cm.")
                    continue
                pred = self._ensure_student_predictor()
                if pred is None:
                    self.mode = "manual"
                    self.driver.emergency_stop()
                    self.last_reason = "Student model unavailable. Returned to manual."
                    continue
                if self._last_forward_frame:
                    delta = _jpeg_gray_delta(self._last_forward_frame, jpeg)
                    if delta is not None and delta < 2.2:
                        self._low_delta_streak += 1
                    else:
                        self._low_delta_streak = 0
                    if self._low_delta_streak >= 3:
                        self._run_avoidance_rescue("stuck", "Student stalled across 3 steps.")
                        continue
                if hasattr(pred, "predict_with_probs"):
                    action, conf, lat_ms, probs = pred.predict_with_probs(jpeg, sonar if isinstance(sonar, (int, float)) else None)
                else:
                    action, conf, lat_ms = pred.predict(jpeg, sonar if isinstance(sonar, (int, float)) else None)
                    probs = {action: round(float(conf), 4)}
                self.last_decision_ms = int(round(lat_ms))
                self.last_confidence = float(conf)
                self.last_probs = probs
                if action == "forward" and isinstance(sonar, (int, float)) and sonar < self.brake_cm:
                    self._run_avoidance_rescue("collision", f"Student predicted forward at {sonar:.1f} cm.")
                    continue
                if action == "forward":
                    self._last_forward_frame = jpeg
                    dur_ms = max(360, min(500, self.pulse_ms + 120))
                    spd = min(145, self.speed_cap)
                    wait_s = 0.11
                elif action in ("left", "right"):
                    self._last_forward_frame = None
                    self._low_delta_streak = 0
                    dur_ms = 240
                    spd = min(135, self.speed_cap)
                    wait_s = 0.14
                else:
                    self._last_forward_frame = None
                    self._low_delta_streak = 0
                    dur_ms = 280
                    spd = min(120, self.speed_cap)
                    wait_s = 0.18
                self._recent_frames.append({"jpeg": jpeg, "sonar_cm": sonar, "action": action})
                self.driver.send_cmd(action, speed=spd, duration_ms=dur_ms)
                self.last_reason = f"Student ({lat_ms:.1f} ms): {action} ({conf * 100:.0f}%)"
                self._stop_event.wait(wait_s)
                continue

            sensors = self.driver.get_sensors()
            sonar = sensors.get("sonar_cm")
            if isinstance(sonar, (int, float)):
                self.last_sonar_cm = float(sonar)
            jpeg, _ts = self.driver.get_frame()

            if isinstance(sonar, (int, float)) and sonar < self.brake_cm:
                self._run_avoidance_rescue("collision", f"Obstacle at {sonar:.1f} cm.")
                continue

            if mode == "explore":
                if jpeg and self._last_forward_frame:
                    delta = _jpeg_gray_delta(self._last_forward_frame, jpeg)
                    if delta is not None and delta < 2.2:
                        self._low_delta_streak += 1
                    else:
                        self._low_delta_streak = 0
                    if self._low_delta_streak >= 3:
                        self._run_avoidance_rescue("stuck", "No visible motion across 3 forward steps.")
                        continue
                self._recent_frames.append({"jpeg": jpeg, "sonar_cm": sonar, "action": "forward"})
                self._last_forward_frame = jpeg
                self.driver.send_cmd("forward", speed=min(105, self.speed_cap), duration_ms=min(350, self.pulse_ms))
                self._log_episode(
                    jpeg=jpeg,
                    sonar_cm=sonar,
                    action="forward",
                    tag="explore",
                    reason="Clear path ahead.",
                )
                self.last_reason = (
                    f"Exploring forward (sonar {sonar:.0f} cm)."
                    if isinstance(sonar, (int, float))
                    else "Exploring forward."
                )
                self._stop_event.wait(0.42)
                continue

            # ai_drive mode
            if not jpeg:
                self.last_reason = "Waiting for camera frame..."
                self._stop_event.wait(0.5)
                continue
            action, reason, ms = self._ask_hub_vision_action(jpeg, sonar if isinstance(sonar, (int, float)) else None)
            self.last_decision_ms = ms
            if action == "forward" and isinstance(sonar, (int, float)) and sonar < self.brake_cm:
                self._run_avoidance_rescue("collision", f"AI requested forward but sonar read {sonar:.1f} cm.")
                continue
            self._recent_frames.append({"jpeg": jpeg, "sonar_cm": sonar, "action": action})
            self.driver.send_cmd(action, speed=min(105, self.speed_cap), duration_ms=min(320, self.pulse_ms))
            self.last_reason = f"AI ({ms} ms): {action} — {reason}"
            self._stop_event.wait(0.35)

    def run_sanity_check(self, *, test_servo: bool = False, test_motors: bool = False) -> dict[str, Any]:
        with self._lock:
            self.mode = "manual"
        self.driver.emergency_stop()
        sensors = self.driver.get_sensors()
        jpeg, frame_ts = self.driver.get_frame()
        report: dict[str, Any] = {
            "ok": True,
            "driver": self.driver.driver_name,
            "tcp_connected": bool(sensors.get("connected")),
            "stream_connected": bool(sensors.get("stream_connected")),
            "camera_frame_bytes": len(jpeg) if jpeg else 0,
            "camera_frame_age_sec": round(max(0.0, time.time() - frame_ts), 2) if frame_ts else None,
            "sonar_cm": sensors.get("sonar_cm"),
            "on_ground": sensors.get("on_ground"),
            "pan_deg": sensors.get("pan_deg"),
        }
        if test_servo:
            report["servo_scan"] = self.driver.scan_pan()
        if test_motors:
            self.driver.send_cmd("forward", speed=85, duration_ms=180)
            time.sleep(0.25)
            self.driver.emergency_stop()
            report["motor_nudge"] = "180ms low-speed forward pulse executed and stopped"
        return report

    def run_onboard_test(self, *, run_maneuvers: bool = False, speed: int = 95, duration_ms: int = 200) -> dict[str, Any]:
        """Run full onboarding check: sensors, camera, pan sweep, and safe basic maneuvers."""
        with self._lock:
            self.mode = "manual"
        self.driver.emergency_stop()
        sensors = self.driver.get_sensors(include_ground=True) if hasattr(self.driver, "get_sensors") else self.driver.get_sensors()
        jpeg, frame_ts = self.driver.get_frame()
        scan = self.driver.scan_pan()
        self.last_pan_scan = dict(scan)
        spd = max(60, min(self.speed_cap, int(speed)))
        dur = max(100, min(400, int(duration_ms)))
        maneuvers: list[dict[str, Any]] = []
        if run_maneuvers:
            sonar_now = sensors.get("sonar_cm")
            for act in ("forward", "backward", "left", "right"):
                if act == "forward" and isinstance(sonar_now, (int, float)) and float(sonar_now) < self.brake_cm:
                    maneuvers.append({"action": act, "ok": False, "skipped": True, "reason": f"Blocked by sonar ({sonar_now:.1f} cm < {self.brake_cm:.0f} cm)"})
                    continue
                r = self.driver.send_cmd(act, speed=spd, duration_ms=dur)
                maneuvers.append({"action": act, "ok": bool(r.get("ok")), "skipped": False})
                time.sleep(max(0.22, dur / 1000.0 + 0.08))
            self.driver.emergency_stop()
            self.last_reason = "Onboarding basic maneuver check complete."
        return {
            "ok": True,
            "driver": self.driver.driver_name,
            "tcp_connected": bool(sensors.get("connected")),
            "stream_connected": bool(sensors.get("stream_connected")),
            "fps": sensors.get("fps"),
            "camera_frame_bytes": len(jpeg) if jpeg else 0,
            "camera_frame_age_sec": round(max(0.0, time.time() - frame_ts), 2) if frame_ts else None,
            "sonar_cm": sensors.get("sonar_cm"),
            "on_ground": sensors.get("on_ground"),
            "servo_scan": scan,
            "maneuvers": maneuvers,
        }

    def recent_graded(self, limit: int = 24) -> list[dict[str, Any]]:
        """Return recent graded records prioritizing Teacher corrections for gallery display."""
        if not self.graded_log.exists():
            return []
        try:
            rows = []
            for ln in self.graded_log.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except Exception:
                    continue
            ep_geo: dict[str, dict[str, Any]] = {}
            if self.episodes_log.exists():
                for ln in self.episodes_log.read_text(encoding="utf-8").splitlines():
                    if not ln.strip():
                        continue
                    try:
                        ep = json.loads(ln)
                        fn = str(ep.get("frame") or "")
                        if fn:
                            ep_geo[fn] = ep
                    except Exception:
                        continue
            rows.reverse()
            teacher_rows = [r for r in rows if str(r.get("source") or "") == "teacher"]
            other_rows = [r for r in rows if str(r.get("source") or "") != "teacher"]
            picked = (teacher_rows + other_rows)[: max(1, min(60, int(limit)))]
            out: list[dict[str, Any]] = []
            for r in picked:
                fn = str(r.get("frame") or "")
                geo = ep_geo.get(fn, {})
                out.append({
                    "frame": fn,
                    "frame_url": f"./api/episodes/frame/{fn}" if fn else "",
                    "sonar_cm": r.get("sonar_cm"),
                    "orig_action": r.get("orig_action") or "forward",
                    "tag": r.get("tag") or "explore",
                    "label": r.get("label") or "",
                    "reason": r.get("reason") or "",
                    "zones": r.get("zones"),
                    "source": r.get("source") or "",
                    "scan_left_cm": geo.get("scan_left_cm"),
                    "scan_right_cm": geo.get("scan_right_cm"),
                })
            return out
        except Exception:
            return []

    def run_patrol_check(self, prompt: str, *, save_to_kb: bool = False) -> dict[str, Any]:
        question = str(prompt or "").strip()
        if not question:
            return {"ok": False, "error": "Enter a patrol question first."}
        jpeg, _ts = self.driver.get_frame()
        if not jpeg:
            return {"ok": False, "error": "No camera frame available right now."}
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        b64 = base64.b64encode(jpeg).decode("ascii")
        payload = {
            "model": "default",
            "temperature": 0.1,
            "max_tokens": 180,
            "use_web": False,
            "use_kb": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are checking a live home rover camera photo. Reply with ONLY valid JSON: "
                        '{"verdict":"PASS|ALERT","summary":"one concise plain-English sentence"}. '
                        "Use ALERT only if the photo clearly shows the problem asked about."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Check: {question}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
        }
        t0 = time.perf_counter()
        try:
            resp = _http_json(f"{self.hub_url}/v1/chat/completions", payload, timeout=45.0)
            ms = int((time.perf_counter() - t0) * 1000)
            raw = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            parsed = _parse_json_object(raw)
            verdict = str(parsed.get("verdict") or "PASS").strip().upper()
            if verdict not in ("PASS", "ALERT"):
                verdict = "PASS"
            summary = str(parsed.get("summary") or raw.strip() or "Checked current frame.")[:300]
            kb_saved = False
            if save_to_kb:
                try:
                    _http_json(
                        f"{self.hub_url}/api/v1/kb/note",
                        {
                            "note_id": f"rover_{int(time.time())}",
                            "title": f"Rover Patrol ({verdict}): {question[:55]}",
                            "content": f"Verdict: {verdict}\nQuestion: {question}\nSummary: {summary}\nTime: {_utc_iso()}",
                            "recorded_at": _utc_iso(),
                            "source": "ramdeck_rover",
                            "force": True,
                        },
                        timeout=60.0,
                    )
                    kb_saved = True
                except Exception:
                    kb_saved = False
            return {
                "ok": True,
                "verdict": verdict,
                "summary": summary,
                "latency_ms": ms,
                "kb_saved": kb_saved,
                "checked_at": _utc_iso(),
            }
        except Exception as exc:
            return {"ok": False, "error": f"Hub vision request failed: {exc}"}

    def get_patrol_sweep_status(self) -> dict[str, Any]:
        with self._patrol_sweep_lock:
            snap = dict(self._patrol_sweep_state)
            snap["sectors"] = list(self._patrol_sweep_state.get("sectors") or [])
        return {"ok": True, **snap}

    def start_patrol_sweep(
        self,
        *,
        sectors: int = 4,
        save_to_kb: bool = True,
        checks: list[str] | None = None,
    ) -> dict[str, Any]:
        n_sectors = max(2, min(8, int(sectors or 4)))
        checklist = [str(c).strip() for c in (checks or []) if str(c).strip()] or [
            "Are any doors open or cracked open?",
            "Are there any water leaks, puddles, or spills on the floor?",
            "Are there loose cables, cords, shoes, or tripping hazards on the walkway?",
            "Are any cardboard boxes or bulky items blocking the center path?",
        ]
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        with self._patrol_sweep_lock:
            if self._patrol_sweep_state.get("running"):
                return {"ok": False, "error": "A 360° patrol sweep is already running."}
            self._patrol_sweep_state = {
                "running": True,
                "sector": 0,
                "total_sectors": n_sectors,
                "overall_verdict": "",
                "alert_count": 0,
                "kb_saved": False,
                "kb_chunks": 0,
                "note_id": "",
                "sectors": [],
                "error": "",
                "finished_at": "",
            }
        self.mode = "manual"
        self.driver.emergency_stop()

        def _worker() -> None:
            collected: list[dict[str, Any]] = []
            try:
                turn_ms = max(260, min(650, int(round(1680.0 / float(n_sectors)))))
                for i in range(n_sectors):
                    if i > 0:
                        self.driver.send_cmd("right", speed=125, duration_ms=turn_ms)
                        time.sleep(turn_ms / 1000.0 + 0.55)
                        self.driver.emergency_stop()
                        time.sleep(0.25)
                    with self._patrol_sweep_lock:
                        self._patrol_sweep_state["sector"] = i + 1
                    sensors = self.driver.get_sensors(include_ground=False)
                    sonar_cm = sensors.get("sonar_cm")
                    jpeg, _ts = self.driver.get_frame()
                    if not jpeg:
                        raise RuntimeError(f"No camera frame available at sector {i + 1}.")
                    fname = f"sector_{i + 1}_{int(time.time() * 1000)}.jpg"
                    (self.patrol_dir / fname).write_bytes(jpeg)
                    deg = int(round((360.0 * i) / float(n_sectors)))
                    b64 = base64.b64encode(jpeg).decode("ascii")
                    checks_txt = "\n".join(f"{k + 1}. {c}" for k, c in enumerate(checklist))
                    payload = {
                        "model": "default",
                        "temperature": 0.1,
                        "max_tokens": 220,
                        "use_web": False,
                        "use_kb": False,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are a private home-patrol inspector riding on a floor rover. "
                                    "Evaluate the checklist strictly from what is visible in the photo. "
                                    "Reply ONLY with valid JSON: "
                                    '{"verdict":"PASS"|"ALERT","doors_windows":"brief status",'
                                    '"hazards":["short item"],"summary":"one concise factual sentence"}'
                                ),
                            },
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": f"Patrol viewpoint ~{deg} deg | Front ultrasonic distance: {sonar_cm} cm.\nChecklist:\n{checks_txt}",
                                    },
                                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                                ],
                            },
                        ],
                    }
                    t0 = time.perf_counter()
                    resp = _http_json(f"{self.hub_url}/v1/chat/completions", payload, timeout=90.0)
                    ms = int((time.perf_counter() - t0) * 1000)
                    raw = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
                    parsed = _parse_json_object(raw)
                    verdict = str(parsed.get("verdict") or "PASS").strip().upper()
                    if verdict not in ("PASS", "ALERT"):
                        verdict = "PASS"
                    rec = {
                        "sector": i + 1,
                        "approx_deg": deg,
                        "sonar_cm": round(float(sonar_cm), 1) if isinstance(sonar_cm, (int, float)) else None,
                        "verdict": verdict,
                        "doors_windows": str(parsed.get("doors_windows") or "Not visible")[:140],
                        "hazards": [str(h)[:80] for h in (parsed.get("hazards") or [])][:4],
                        "summary": str(parsed.get("summary") or "Checked sector.")[:240],
                        "latency_ms": ms,
                        "frame_url": f"./api/patrol/frame/{fname}",
                    }
                    collected.append(rec)
                    with self._patrol_sweep_lock:
                        self._patrol_sweep_state["sectors"] = list(collected)
                        self._patrol_sweep_state["alert_count"] = sum(1 for r in collected if r["verdict"] == "ALERT")

                alert_count = sum(1 for r in collected if r["verdict"] == "ALERT")
                overall = "ALERT" if alert_count > 0 else "PASS"
                ts_label = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
                note_id = f"rover_patrol_{int(time.time())}"
                kb_saved = False
                kb_chunks = 0
                if save_to_kb:
                    water_hit = any(
                        "water" in (r["summary"] + " " + " ".join(r["hazards"])).lower()
                        or "leak" in (r["summary"] + " " + " ".join(r["hazards"])).lower()
                        or "spill" in (r["summary"] + " " + " ".join(r["hazards"])).lower()
                        for r in collected
                        if r["verdict"] == "ALERT"
                    )
                    md_lines = [
                        f"# RAMDeck Home Rover Patrol Report ({ts_label})",
                        f"- **Overall Verdict:** {overall} ({alert_count}/{len(collected)} sectors flagged)",
                        f"- **Water Leaks or Spills Detected:** {'ALERT — inspect floor' if water_hit else 'No water leaks or spills detected (PASS across all inspected viewpoints)'}",
                        "",
                        "## Sector Findings",
                    ]
                    for r in collected:
                        hz = ", ".join(r["hazards"]) if r["hazards"] else "None"
                        md_lines.append(
                            f"- **Sector {r['sector']} (~{r['approx_deg']}°) — {r['verdict']}** "
                            f"(Sonar: {r['sonar_cm']} cm): {r['summary']} "
                            f"Doors/Blinds: {r['doors_windows']}. Hazards: {hz}."
                        )
                    kb_res = _http_json(
                        f"{self.hub_url}/api/v1/kb/note",
                        {
                            "note_id": note_id,
                            "title": f"RAMDeck Home Rover Patrol Report ({ts_label})",
                            "content": "\n".join(md_lines),
                            "recorded_at": _utc_iso(),
                            "source": "ramdeck_rover_patrol",
                            "force": True,
                        },
                        timeout=60.0,
                    )
                    kb_saved = bool(kb_res.get("ok", True))
                    kb_chunks = int(kb_res.get("chunks") or kb_res.get("total_chunks") or 0)

                with self._patrol_sweep_lock:
                    self._patrol_sweep_state.update({
                        "overall_verdict": overall,
                        "alert_count": alert_count,
                        "kb_saved": kb_saved,
                        "kb_chunks": kb_chunks,
                        "note_id": note_id if kb_saved else "",
                        "finished_at": _utc_iso(),
                        "error": "",
                    })
            except Exception as exc:
                with self._patrol_sweep_lock:
                    self._patrol_sweep_state["error"] = str(exc)
            finally:
                try:
                    self.driver.emergency_stop()
                except Exception:
                    pass
                with self._patrol_sweep_lock:
                    self._patrol_sweep_state["running"] = False

        threading.Thread(target=_worker, name="rover-patrol-sweep", daemon=True).start()
        return {"ok": True, "started": True, "total_sectors": n_sectors, "save_to_kb": bool(save_to_kb)}

    def recent_episodes(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.episodes_log.exists():
            return []
        try:
            lines = self.episodes_log.read_text(encoding="utf-8").splitlines()
            out = []
            for ln in lines[-max(1, min(100, limit)) :]:
                if ln.strip():
                    out.append(json.loads(ln))
            out.reverse()
            return out
        except Exception:
            return []

    def start_auto_grade(self, *, grade_all: bool = False, max_frames: int = 250) -> dict[str, Any]:
        if _distill is None:
            return {"ok": False, "error": "Distillation module unavailable."}
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        with self._job_lock:
            if self._grade_state.get("running"):
                return {"ok": False, "error": "Auto-grading is already running."}
            self._grade_stop.clear()
            self._grade_state = {
                "running": True,
                "done": 0,
                "total": 0,
                "teacher_calls": 0,
                "fast_kept": 0,
                "errors": 0,
                "error": "",
            }

        def _worker() -> None:
            try:
                res = _distill.auto_grade_episodes(
                    self.episodes_log,
                    self.frames_dir,
                    self.graded_log,
                    self.hub_url,
                    grade_all=bool(grade_all),
                    brake_cm=self.brake_cm,
                    max_frames=int(max_frames),
                    progress_cb=lambda p: self._update_grade_state(p),
                    stop_event=self._grade_stop,
                )
                with self._job_lock:
                    self._grade_state["running"] = False
                    self._grade_state["result"] = res
            except Exception as exc:
                with self._job_lock:
                    self._grade_state["running"] = False
                    self._grade_state["error"] = str(exc)

        threading.Thread(target=_worker, name="rover-grade", daemon=True).start()
        return {"ok": True, "started": True}

    def _update_grade_state(self, prog: dict[str, Any]) -> None:
        with self._job_lock:
            self._grade_state.update(prog)

    def start_student_training(self, *, epochs: int = 12) -> dict[str, Any]:
        if _distill is None or not getattr(_distill, "TORCH_AVAILABLE", False):
            return {"ok": False, "error": "PyTorch and torchvision are required to train the student model."}
        with self._job_lock:
            if self._train_state.get("running"):
                return {"ok": False, "error": "Student training is already running."}
            self._train_stop.clear()
            self._train_state = {
                "running": True,
                "epoch": 0,
                "total_epochs": max(1, int(epochs)),
                "train_loss": 0.0,
                "train_acc": 0.0,
                "val_acc": 0.0,
                "history": [],
                "error": "",
            }

        def _worker() -> None:
            try:
                res = _distill.train_student(
                    self.graded_log,
                    self.frames_dir,
                    self.student_model_path,
                    self.student_meta_path,
                    epochs=max(1, int(epochs)),
                    progress_cb=lambda p: self._update_train_state(p),
                    stop_event=self._train_stop,
                )
                with self._job_lock:
                    self._train_state["running"] = False
                    if res.get("ok"):
                        self._student_predictor = None
                        self._train_state["result"] = res
                    else:
                        self._train_state["error"] = str(res.get("error") or "Training failed.")
            except Exception as exc:
                with self._job_lock:
                    self._train_state["running"] = False
                    self._train_state["error"] = str(exc)

        threading.Thread(target=_worker, name="rover-train", daemon=True).start()
        return {"ok": True, "started": True}

    def _update_train_state(self, prog: dict[str, Any]) -> None:
        with self._job_lock:
            self._train_state.update(prog)

    def clear_episodes(self) -> dict[str, Any]:
        with self._lock:
            self.mode = "manual"
            self.driver.emergency_stop()
            self._recent_frames.clear()
            self._last_forward_frame = None
            self._low_delta_streak = 0
            for log_file in (self.episodes_log, self.graded_log):
                try:
                    if log_file.exists():
                        log_file.unlink()
                except Exception:
                    pass
            removed = 0
            try:
                for jpg in self.frames_dir.glob("*.jpg"):
                    jpg.unlink()
                    removed += 1
            except Exception:
                pass
            self.episode_count = 0
            self.collision_count = 0
            self.stuck_count = 0
            self.last_reason = "Cleared episode logs and returned to manual mode."
        return {"ok": True, "removed_frames": removed}

    def distill_status(self) -> dict[str, Any]:
        torch_ok = bool(_distill and getattr(_distill, "TORCH_AVAILABLE", False))
        device = _distill.detect_device() if _distill is not None else "unavailable"
        meta = self._load_student_meta()
        with self._job_lock:
            g_state = dict(self._grade_state)
            t_state = dict(self._train_state)
        return {
            "ok": True,
            "torch_available": torch_ok,
            "device": device,
            "simultaneous_grade": self.simultaneous_grade,
            "episode_count": self.episode_count,
            "graded_count": self._count_jsonl_lines(self.graded_log),
            "grade_state": g_state,
            "train_state": t_state,
            "student_ready": bool(torch_ok and self.student_model_path.exists()),
            "student_meta": meta,
        }

    def full_status(self) -> dict[str, Any]:
        drv = self.driver.status()
        sonar = drv.get("sonar_cm")
        if isinstance(sonar, (int, float)):
            self.last_sonar_cm = float(sonar)
        _jpeg, frame_ts = self.driver.get_frame()
        frame_age = round(max(0.0, time.time() - frame_ts), 2) if frame_ts else None
        torch_ok = bool(_distill and getattr(_distill, "TORCH_AVAILABLE", False))
        return {
            "ok": True,
            "mode": self.mode,
            "simultaneous_grade": self.simultaneous_grade,
            "hub_url": self.hub_url,
            "brake_cm": self.brake_cm,
            "speed_cap": self.speed_cap,
            "pulse_ms": self.pulse_ms,
            "floor_type": self.floor_type,
            "calibrated_at": self.calibrated_at,
            "last_reason": self.last_reason,
            "last_decision_ms": self.last_decision_ms,
            "last_probs": dict(self.last_probs),
            "last_confidence": round(self.last_confidence, 4),
            "last_pan_scan": dict(self.last_pan_scan),
            "on_ground": drv.get("on_ground"),
            "pan_deg": drv.get("pan_deg"),
            "frame_age_sec": frame_age,
            "episode_count": self.episode_count,
            "graded_count": self._count_jsonl_lines(self.graded_log),
            "student_ready": bool(torch_ok and self.student_model_path.exists()),
            "collision_count": self.collision_count,
            "stuck_count": self.stuck_count,
            "driver_status": drv,
            "sonar_cm": self.last_sonar_cm,
        }

    def _load_json_file(self, path: pathlib.Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None

    def get_tinyml_status(self) -> dict[str, Any]:
        with self._tinyml_lock:
            snap = {
                "distilling": bool(self._tinyml_state.get("distilling")),
                "running": bool(self._tinyml_state.get("running")),
                "phase": str(self._tinyml_state.get("phase") or "idle"),
                "mode": str(self._tinyml_state.get("mode") or ""),
                "error": str(self._tinyml_state.get("error") or ""),
                "benchmark": self._tinyml_state.get("benchmark"),
                "chip_benchmark": self._tinyml_state.get("chip_benchmark"),
                "runs": dict(self._tinyml_state.get("runs") or {}),
            }
        return {
            "ok": True,
            **snap,
            "graded_count": self._count_jsonl_lines(self.graded_log),
            "elegoo_connected": self.driver.driver_name == "elegoo",
            "elegoo_host": self.elegoo_host,
        }

    def start_tinyml_distill(self, epochs: int = 60, lr: float = 0.002) -> dict[str, Any]:
        graded = self._count_jsonl_lines(self.graded_log)
        if graded < 10:
            return {"ok": False, "error": f"Need at least 10 graded frames before distilling (have {graded})."}
        with self._tinyml_lock:
            if self._tinyml_state.get("distilling") or self._tinyml_state.get("running"):
                return {"ok": False, "error": "An on-chip brain job is already running."}
            self._tinyml_state["distilling"] = True
            self._tinyml_state["phase"] = "distilling"
            self._tinyml_state["error"] = ""

        def _worker() -> None:
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("distill_onchip_tinyml", HERE / "07_distill_onchip_tinyml.py")
                if spec is None or spec.loader is None:
                    raise RuntimeError("Could not load 07_distill_onchip_tinyml.py")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                header_out = HERE / "firmware" / "elegoo_v4_home_wifi" / "tinyml_student_weights.h"
                parity_out = self.models_dir / "tinyml_parity_vectors.json"
                res = mod.run_distill(
                    data_dir=self.data_dir,
                    header_out=header_out,
                    epochs=max(2, min(150, int(epochs))),
                    lr=max(1e-5, min(0.05, float(lr))),
                    parity_out=parity_out,
                )
                with self._tinyml_lock:
                    self._tinyml_state["benchmark"] = res
                    self._tinyml_state["error"] = ""
            except Exception as exc:
                with self._tinyml_lock:
                    self._tinyml_state["error"] = str(exc)
            finally:
                with self._tinyml_lock:
                    self._tinyml_state["distilling"] = False
                    self._tinyml_state["phase"] = "idle"

        threading.Thread(target=_worker, name="rover-tinyml-distill", daemon=True).start()
        return {"ok": True, "started": True, "epochs": epochs, "lr": lr}

    def run_tinyml_chip_benchmark(self) -> dict[str, Any]:
        if self.driver.driver_name != "elegoo":
            return {"ok": False, "error": "Connect the ELEGOO V4.0 car first to benchmark the chip."}
        with self._tinyml_lock:
            if self._tinyml_state.get("distilling") or self._tinyml_state.get("running"):
                return {"ok": False, "error": "Wait for the current on-chip job to finish."}
            self._tinyml_state["running"] = True
            self._tinyml_state["phase"] = "benchmarking"
            self._tinyml_state["error"] = ""
        self.mode = "manual"
        self.driver.emergency_stop()
        try:
            self.driver.disconnect()
            time.sleep(0.4)
            url = f"http://{self.elegoo_host}/tinyml/benchmark"
            data = _http_json(url, timeout=22.0)
            with self._tinyml_lock:
                if data.get("ok"):
                    self._tinyml_state["chip_benchmark"] = data
                    self._tinyml_state["error"] = ""
                else:
                    self._tinyml_state["error"] = str(data.get("error") or "Chip benchmark failed.")
            return data if isinstance(data, dict) else {"ok": False, "error": "Invalid benchmark response."}
        except Exception as exc:
            msg = f"Chip benchmark failed ({self.elegoo_host}): {exc}"
            with self._tinyml_lock:
                self._tinyml_state["error"] = msg
            return {"ok": False, "error": msg}
        finally:
            try:
                self.driver.connect()
            except Exception:
                pass
            with self._tinyml_lock:
                self._tinyml_state["running"] = False
                self._tinyml_state["phase"] = "idle"

    def start_tinyml_onchip_run(
        self,
        *,
        mode: str = "trained",
        seconds: int = 20,
        wifi_off: bool = True,
    ) -> dict[str, Any]:
        run_mode = str(mode or "trained").strip().lower()
        if run_mode not in ("trained", "untrained"):
            return {"ok": False, "error": "Mode must be 'trained' or 'untrained'."}
        if self.driver.driver_name != "elegoo":
            return {"ok": False, "error": "Connect the ELEGOO V4.0 car first to run on-chip driving."}
        secs = max(5, min(45, int(seconds)))
        with self._tinyml_lock:
            if self._tinyml_state.get("distilling") or self._tinyml_state.get("running"):
                return {"ok": False, "error": "An on-chip brain job is already running."}
            self._tinyml_state["running"] = True
            self._tinyml_state["mode"] = run_mode
            self._tinyml_state["phase"] = "starting"
            self._tinyml_state["error"] = ""
        self.mode = "manual"
        self.driver.emergency_stop()

        def _worker() -> None:
            try:
                self.driver.disconnect()
                time.sleep(0.4)
                flag = 1 if wifi_off else 0
                start_url = f"http://{self.elegoo_host}/tinyml/start?seconds={secs}&wifi_off={flag}&mode={run_mode}"
                start_resp = _http_json(start_url, timeout=8.0)
                if not start_resp.get("ok"):
                    raise RuntimeError(str(start_resp.get("error") or "Rover refused /tinyml/start."))
                with self._tinyml_lock:
                    self._tinyml_state["phase"] = "driving_offline" if wifi_off else "driving_onchip"
                t_wait_end = time.time() + secs + 35.0
                time.sleep(secs + 1.0 if wifi_off else secs + 0.5)
                with self._tinyml_lock:
                    self._tinyml_state["phase"] = "reconnecting"
                log_data: dict[str, Any] | None = None
                while time.time() < t_wait_end:
                    try:
                        cand = _http_json(f"http://{self.elegoo_host}/tinyml/log", timeout=4.0)
                        if cand.get("ok") and not cand.get("running"):
                            log_data = cand
                            break
                    except Exception:
                        pass
                    time.sleep(1.5)
                if log_data is None:
                    raise RuntimeError("Timed out waiting for rover to reconnect and return /tinyml/log.")
                log_data["recorded_at"] = _utc_iso()
                with self._tinyml_lock:
                    runs = dict(self._tinyml_state.get("runs") or {})
                    runs[run_mode] = log_data
                    self._tinyml_state["runs"] = runs
                    self._tinyml_state["error"] = ""
                    try:
                        self.tinyml_runs_path.write_text(json.dumps(runs, indent=2), encoding="utf-8")
                    except Exception:
                        pass
            except Exception as exc:
                with self._tinyml_lock:
                    self._tinyml_state["error"] = str(exc)
            finally:
                try:
                    self.driver.connect()
                except Exception:
                    pass
                with self._tinyml_lock:
                    self._tinyml_state["running"] = False
                    self._tinyml_state["phase"] = "idle"

        threading.Thread(target=_worker, name="rover-tinyml-run", daemon=True).start()
        return {"ok": True, "started": True, "mode": run_mode, "seconds": secs, "wifi_off": bool(wifi_off)}


def _start_hub_registration_loop(
    register_hub_url: str,
    upstream_url: str,
    stop_event: threading.Event,
) -> None:
    base = (register_hub_url or "").strip().rstrip("/")
    if not base:
        return
    payload = json.dumps({
        "app_id": "rover",
        "upstream_url": upstream_url,
        "title": "Autonomous Home Rover",
        "description": "Private AI rover control, patrol checklists, and obstacle-avoidance collector",
        "node_name": socket.gethostname(),
    }).encode("utf-8")

    def _loop() -> None:
        while not stop_event.is_set():
            try:
                req = urllib.request.Request(
                    f"{base}/api/v1/vision/register",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3.0):
                    pass
            except Exception:
                pass
            stop_event.wait(60.0)

    threading.Thread(target=_loop, name="rover-hub-reg", daemon=True).start()


def make_handler(ctrl: RoverController):
    html_bytes = (HERE / "index.html").read_bytes()

    class RoverHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            try:
                ln = int(self.headers.get("Content-Length") or "0")
                if ln <= 0:
                    return {}
                raw = self.rfile.read(min(ln, 1_000_000))
                obj = json.loads(raw.decode("utf-8", errors="replace"))
                return obj if isinstance(obj, dict) else {}
            except Exception:
                return {}

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html_bytes)
                return
            if path == "/api/status":
                self._send_json(200, ctrl.full_status())
                return
            if path == "/api/episodes":
                self._send_json(200, {"ok": True, "episodes": ctrl.recent_episodes(25)})
                return
            if path.startswith("/api/episodes/frame/"):
                fname = urllib.request.unquote(path[len("/api/episodes/frame/"):])
                if not fname or pathlib.Path(fname).name != fname or ".." in fname or "/" in fname or "\\" in fname or not fname.lower().endswith(".jpg"):
                    self._send_json(400, {"ok": False, "error": "Invalid frame filename."})
                    return
                target = ctrl.frames_dir / fname
                if not target.exists() or not target.is_file():
                    self._send_json(404, {"ok": False, "error": "Frame not found."})
                    return
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=300")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/distill/status":
                self._send_json(200, ctrl.distill_status())
                return
            if path == "/api/distill/graded":
                qs = urllib.parse.parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
                try:
                    lim = int((qs.get("limit") or ["24"])[0])
                except Exception:
                    lim = 24
                self._send_json(200, {"ok": True, "graded": ctrl.recent_graded(lim)})
                return
            if path == "/api/calibration":
                self._send_json(200, ctrl.get_calibration())
                return
            if path == "/api/benchmark/latest":
                self._send_json(200, ctrl.get_benchmark_latest())
                return
            if path == "/api/tinyml/status":
                self._send_json(200, ctrl.get_tinyml_status())
                return
            if path == "/api/patrol/sweep/status":
                self._send_json(200, ctrl.get_patrol_sweep_status())
                return
            if path.startswith("/api/patrol/frame/"):
                fname = urllib.request.unquote(path[len("/api/patrol/frame/"):])
                if not fname or pathlib.Path(fname).name != fname or ".." in fname or "/" in fname or "\\" in fname or not fname.lower().endswith(".jpg"):
                    self._send_json(400, {"ok": False, "error": "Invalid patrol frame filename."})
                    return
                target = ctrl.patrol_dir / fname
                if not target.exists() or not target.is_file():
                    self._send_json(404, {"ok": False, "error": "Patrol frame not found."})
                    return
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=300")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/frame.jpg":
                jpeg, _ts = ctrl.driver.get_frame()
                if not jpeg:
                    self._send_json(503, {"ok": False, "error": "No camera frame yet."})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpeg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpeg)
                return
            if path == "/api/stream.mjpg":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    while True:
                        jpeg, _ts = ctrl.driver.get_frame()
                        if jpeg:
                            part = (
                                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                + str(len(jpeg)).encode("ascii")
                                + b"\r\n\r\n"
                                + jpeg
                                + b"\r\n"
                            )
                            self.wfile.write(part)
                            self.wfile.flush()
                        time.sleep(0.14)
                except Exception:
                    return
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            body = self._read_json()
            if path == "/api/driver":
                res = ctrl.switch_driver(str(body.get("driver") or "sim"), body.get("elegoo_host"))
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/mode":
                sim_g = body.get("simultaneous_grade") if "simultaneous_grade" in body else None
                res = ctrl.set_mode(str(body.get("mode") or "manual"), simultaneous_grade=sim_g)
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/cmd":
                res = ctrl.execute_manual_cmd(
                    str(body.get("action") or "stop"),
                    speed=body.get("speed"),
                    duration_ms=body.get("duration_ms"),
                    pan_deg=body.get("pan_deg"),
                )
                self._send_json(200 if res.get("ok") else 409, res)
                return
            if path == "/api/estop":
                self._send_json(200, ctrl.emergency_stop())
                return
            if path == "/api/pan":
                deg = body.get("pan_deg", 90)
                res = ctrl.execute_manual_cmd("stop", pan_deg=deg)
                self._send_json(200, res)
                return
            if path == "/api/config":
                self._send_json(200, ctrl.update_config(body))
                return
            if path == "/api/calibration":
                self._send_json(200, ctrl.save_calibration(body))
                return
            if path == "/api/onboard/test":
                res = ctrl.run_onboard_test(
                    run_maneuvers=bool(body.get("run_maneuvers", False)),
                    speed=int(body.get("speed", 95)),
                    duration_ms=int(body.get("duration_ms", 200)),
                )
                self._send_json(200, res)
                return
            if path == "/api/benchmark/record":
                res = ctrl.record_benchmark(body)
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/sanity-check":
                res = ctrl.run_sanity_check(
                    test_servo=bool(body.get("test_servo", False)),
                    test_motors=bool(body.get("test_motors", False)),
                )
                self._send_json(200, res)
                return
            if path == "/api/patrol/run":
                res = ctrl.run_patrol_check(
                    str(body.get("prompt") or ""),
                    save_to_kb=bool(body.get("save_to_kb", False)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/patrol/sweep":
                res = ctrl.start_patrol_sweep(
                    sectors=int(body.get("sectors", 4)),
                    save_to_kb=bool(body.get("save_to_kb", True)),
                    checks=body.get("checks") if isinstance(body.get("checks"), list) else None,
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/distill/grade":
                res = ctrl.start_auto_grade(
                    grade_all=bool(body.get("grade_all", False)),
                    max_frames=int(body.get("max_frames", 250)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/distill/train":
                res = ctrl.start_student_training(epochs=int(body.get("epochs", 12)))
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/tinyml/distill":
                res = ctrl.start_tinyml_distill(
                    epochs=int(body.get("epochs", 60)),
                    lr=float(body.get("lr", 0.002)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/tinyml/benchmark":
                res = ctrl.run_tinyml_chip_benchmark()
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/tinyml/run":
                res = ctrl.start_tinyml_onchip_run(
                    mode=str(body.get("mode") or "trained"),
                    seconds=int(body.get("seconds", 20)),
                    wifi_off=bool(body.get("wifi_off", True)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/episodes/clear":
                self._send_json(200, ctrl.clear_episodes())
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

    return RoverHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="RAMDeck Autonomous Home Rover bridge")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8772, help="Bind port (default: 8772)")
    parser.add_argument(
        "--hub",
        default=os.environ.get("RAMDECK_HUB_URL", "http://ramdeck.local:8420"),
        help="RAMDeck Hub URL",
    )
    parser.add_argument("--driver", choices=["sim", "elegoo"], default="sim", help="Initial driver")
    parser.add_argument("--elegoo-host", default="192.168.4.1", help="ELEGOO V4.0 AP or LAN IP")
    parser.add_argument(
        "--elegoo-vflip",
        action="store_true",
        help="Flip ELEGOO ESP32-S3 camera vertically upright via /control vflip=1,hmirror=0 before streaming",
    )
    parser.add_argument("--data-dir", default=str(HERE / "data"), help="Directory for episode logs")
    parser.add_argument("--no-register", action="store_true", help="Skip Hub /vision/rover/ registration")
    args = parser.parse_args()

    ctrl = RoverController(
        hub_url=args.hub,
        data_dir=pathlib.Path(args.data_dir),
        driver_kind=args.driver,
        elegoo_host=args.elegoo_host,
        elegoo_vflip=args.elegoo_vflip,
    )
    ctrl.start()

    reg_stop = threading.Event()
    if not args.no_register and args.hub:
        adv_host = _detect_local_ip_for_url(args.hub) if args.host in ("0.0.0.0", "::") else args.host
        _start_hub_registration_loop(args.hub, f"http://{adv_host}:{args.port}", reg_stop)

    server = ThreadingHTTPServer((args.host, args.port), make_handler(ctrl))
    print(f"RAMDeck Rover ready at http://{args.host}:{args.port}/ (driver={args.driver}, hub={args.hub})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        reg_stop.set()
        ctrl.stop()
        server.server_close()


if __name__ == "__main__":
    main()
