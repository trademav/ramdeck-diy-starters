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
    from PIL import Image, ImageDraw
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False


def _prep_lane_jpeg(jpeg: bytes, *, max_w: int = 640, draw_lanes: bool = False) -> bytes:
    """Downscale camera JPEG and optionally overlay LEFT | CENTER | RIGHT visual guides."""
    if not _HAS_PIL or not jpeg:
        return jpeg
    try:
        im = Image.open(io.BytesIO(jpeg)).convert("RGB")
        if im.width > max_w:
            nh = max(1, int(round(im.height * (max_w / im.width))))
            im = im.resize((max_w, nh), Image.Resampling.LANCZOS)
        if draw_lanes:
            d = ImageDraw.Draw(im)
            w, h = im.size
            x1, x2 = w // 3, (2 * w) // 3
            for xx in (x1, x2):
                d.line([(xx, 0), (xx, h)], fill=(255, 230, 0), width=2)
            for lbl, cx in (("LEFT", x1 // 2), ("CENTER", w // 2), ("RIGHT", x2 + (w - x2) // 2)):
                d.rectangle([cx - 34, 4, cx + 34, 24], fill=(0, 0, 0))
                d.text((cx - 22, 8), lbl, fill=(255, 230, 0))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=86)
        return buf.getvalue()
    except Exception:
        return jpeg


def _fuzzy_landmark_match(query: str, landmarks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match a natural-language stop name against mapped room landmarks without hardcoded coordinates."""
    q_toks = [t for t in re.findall(r"[a-z0-9]+", str(query or "").lower()) if len(t) >= 2 and t not in ("the", "box", "crate", "cardboard", "find", "stop", "goto", "go", "to")]
    if not q_toks or not landmarks:
        return None
    best_lm: dict[str, Any] | None = None
    best_score = 0.0
    for lm in landmarks:
        hay = " ".join([
            str(lm.get("name") or ""),
            str(lm.get("label_text") or ""),
            str(lm.get("category") or ""),
        ]).lower()
        hay_toks = set(re.findall(r"[a-z0-9]+", hay))
        score = 0.0
        for t in q_toks:
            if t in hay_toks:
                score += 2.0
            elif t in hay:
                score += 1.2
        if str(lm.get("label_text") or "").strip():
            # Slightly prefer landmarks with printed OCR text match
            lbl_l = str(lm.get("label_text") or "").lower()
            if any(t in lbl_l for t in q_toks):
                score += 1.5
        if score > best_score:
            best_score = score
            best_lm = lm
    return best_lm if best_score >= 1.2 else None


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
        self.spatial_map_dir = self.data_dir / "spatial_map"
        self.spatial_map_dir.mkdir(parents=True, exist_ok=True)
        self.spatial_map_path = self.data_dir / "spatial_map.json"
        self.last_route_path = self.spatial_map_dir / "last_route.json"
        self.ms_per_deg = 4.67  # calibrated hardwood baseline (~1680ms / 360 deg at speed 125)
        self._map_lock = threading.Lock()
        self._map_stop = threading.Event()
        self._map_state: dict[str, Any] = self._init_map_state()
        self._route_lock = threading.Lock()
        self._route_stop = threading.Event()
        self._route_state: dict[str, Any] = {
            "running": False,
            "stops": [],
            "current_stop_idx": -1,
            "heading_deg": 0.0,
            "results": [],
            "arrived_count": 0,
            "kb_saved": False,
            "kb_chunks": 0,
            "note_id": "",
            "error": "",
            "finished_at": "",
        }
        saved_route = self._load_json_file(self.last_route_path)
        if saved_route:
            self._route_state.update({k: v for k, v in saved_route.items() if k != "running"})
        self.dual_brain_receipts_path = self.data_dir / "dual_brain_receipts.json"
        self._db_lock = threading.Lock()
        self._db_stop = threading.Event()
        self._db_receipts: dict[str, Any] = self._load_json_file(self.dual_brain_receipts_path) or {}
        self._db_state: dict[str, Any] = {
            "running": False,
            "mode": "",
            "goal": "",
            "elapsed_s": 0.0,
            "s1_steps": 0,
            "s1_action": "idle",
            "s1_latency_ms": 0,
            "s1_vetoes": 0,
            "s2_calls": 0,
            "s2_bias": "none",
            "s2_latency_ms": 0,
            "s2_note": "",
            "target_visible": False,
            "motion_continuity_pct": 0.0,
            "dagger_logged": 0,
            "arrived": False,
            "sonar_cm": None,
            "confirm_url": "",
            "error": "",
        }
        self.missions_dir = self.data_dir / "missions"
        self.missions_dir.mkdir(parents=True, exist_ok=True)
        self.latest_mission_path = self.missions_dir / "latest_mission.json"
        self._mission_lock = threading.Lock()
        self._mission_stop = threading.Event()
        saved_m = self._load_json_file(self.latest_mission_path) or {}
        self._mission_state: dict[str, Any] = {
            "running": False,
            "mission_id": str(saved_m.get("mission_id") or ""),
            "prompt": str(saved_m.get("prompt") or ""),
            "steps": list(saved_m.get("steps") or []),
            "current_idx": -1,
            "kb_saved": bool(saved_m.get("kb_saved")),
            "kb_chunks": int(saved_m.get("kb_chunks") or 0),
            "error": "",
            "finished_at": str(saved_m.get("finished_at") or ""),
        }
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

    def _init_map_state(self) -> dict[str, Any]:
        saved = self._load_json_file(self.spatial_map_path)
        if saved and isinstance(saved, dict):
            return {
                "running": False,
                "sector": len(saved.get("sectors") or []),
                "total_sectors": int(saved.get("total_sectors") or len(saved.get("sectors") or [])),
                "landmarks": list(saved.get("landmarks") or []),
                "sectors": list(saved.get("sectors") or []),
                "built_at": str(saved.get("built_at") or ""),
                "kb_saved": bool(saved.get("kb_saved")),
                "kb_chunks": int(saved.get("kb_chunks") or 0),
                "note_id": str(saved.get("note_id") or ""),
                "error": "",
            }
        return {
            "running": False,
            "sector": 0,
            "total_sectors": 0,
            "landmarks": [],
            "sectors": [],
            "built_at": "",
            "kb_saved": False,
            "kb_chunks": 0,
            "note_id": "",
            "error": "",
        }

    def get_map_status(self) -> dict[str, Any]:
        with self._map_lock:
            snap = dict(self._map_state)
            snap["landmarks"] = list(self._map_state.get("landmarks") or [])
            snap["sectors"] = list(self._map_state.get("sectors") or [])
        return {"ok": True, **snap}

    def _turn_by_deg(self, delta_deg: float, speed: int = 125) -> float:
        """Rotate by delta_deg (+right / -left) using calibrated ms_per_deg, returning deg applied."""
        d = ((float(delta_deg) + 180.0) % 360.0) - 180.0
        if abs(d) < 8.0:
            return 0.0
        action = "right" if d > 0 else "left"
        total_ms = max(120, min(1400, int(round(abs(d) * float(self.ms_per_deg)))))
        # Break large turns into bounded safe pulses (<= 650ms)
        rem = total_ms
        while rem > 0:
            chunk = min(620, rem)
            self.driver.send_cmd(action, speed=speed, duration_ms=chunk)
            time.sleep(chunk / 1000.0 + 0.35)
            rem -= chunk
        self.driver.emergency_stop()
        time.sleep(0.25)
        return d

    def start_map_build(self, *, sectors: int = 6, save_to_kb: bool = True) -> dict[str, Any]:
        n_sectors = max(4, min(8, int(sectors or 6)))
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        with self._map_lock:
            if self._map_state.get("running"):
                return {"ok": False, "error": "A 360° landmark map scan is already running."}
            self._map_stop.clear()
            self._map_state = {
                "running": True,
                "sector": 0,
                "total_sectors": n_sectors,
                "landmarks": [],
                "sectors": [],
                "built_at": "",
                "kb_saved": False,
                "kb_chunks": 0,
                "note_id": "",
                "error": "",
            }
        self.mode = "manual"
        self.driver.emergency_stop()

        def _worker() -> None:
            collected_sectors: list[dict[str, Any]] = []
            landmarks: list[dict[str, Any]] = []
            seen_keys: set[str] = set()
            try:
                step_deg = 360.0 / float(n_sectors)
                for i in range(n_sectors):
                    if self._map_stop.is_set():
                        break
                    if i > 0:
                        self._turn_by_deg(step_deg, speed=125)
                        time.sleep(0.35)
                    with self._map_lock:
                        self._map_state["sector"] = i + 1
                    sensors = self.driver.get_sensors(include_ground=False)
                    sonar_cm = sensors.get("sonar_cm")
                    jpeg, _ts = self.driver.get_frame()
                    if not jpeg:
                        raise RuntimeError(f"No camera frame available at map sector {i + 1}.")
                    fname = f"map_s{i + 1}_{int(time.time() * 1000)}.jpg"
                    (self.spatial_map_dir / fname).write_bytes(jpeg)
                    deg = int(round((360.0 * i) / float(n_sectors))) % 360
                    prep = _prep_lane_jpeg(jpeg, max_w=640, draw_lanes=False)
                    b64 = base64.b64encode(prep).decode("ascii")
                    payload = {
                        "model": "default",
                        "temperature": 0.08,
                        "max_tokens": 280,
                        "use_web": False,
                        "use_kb": False,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are a spatial mapping AI riding on a small home floor rover. "
                                    "Identify distinct navigable landmarks visible in this room photo "
                                    "(especially labeled boxes/crates, doors, furniture, or hazards). "
                                    "Reply ONLY with valid JSON: "
                                    '{"landmarks":[{"name":"short descriptive name","label_text":"exact printed text or empty",'
                                    '"bearing_offset_deg":-25,"approx_dist_cm":120,"category":"box|door|furniture|hazard"}],'
                                    '"summary":"one crisp sentence"}. Keep at most 4 landmarks.'
                                ),
                            },
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": (
                                            f"Map viewpoint heading {deg} deg | Front ultrasonic sonar: {sonar_cm} cm. "
                                            "Estimate bearing_offset_deg from -25 (left edge) to +25 (right edge), 0 = center."
                                        ),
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
                    sec_lms: list[dict[str, Any]] = []
                    for lm in (parsed.get("landmarks") or [])[:5]:
                        if not isinstance(lm, dict):
                            continue
                        name = str(lm.get("name") or "").strip()[:60]
                        label_text = str(lm.get("label_text") or "").strip()[:48]
                        if not name and not label_text:
                            continue
                        try:
                            off = max(-30.0, min(30.0, float(lm.get("bearing_offset_deg") or 0.0)))
                        except Exception:
                            off = 0.0
                        try:
                            dist_cm = max(15, min(400, int(round(float(lm.get("approx_dist_cm") or (sonar_cm if isinstance(sonar_cm, (int, float)) else 120))))))
                        except Exception:
                            dist_cm = int(round(float(sonar_cm))) if isinstance(sonar_cm, (int, float)) else 120
                        cat = str(lm.get("category") or "box").strip().lower()
                        if cat not in ("box", "door", "furniture", "hazard"):
                            cat = "box"
                        dedup_key = re.sub(r"[^a-z0-9]+", "", (label_text or name).lower())[:18]
                        bearing_deg = int(round((deg + off) % 360.0))
                        entry = {
                            "name": name or label_text,
                            "label_text": label_text,
                            "category": cat,
                            "sector": i + 1,
                            "bearing_deg": bearing_deg,
                            "approx_dist_cm": dist_cm,
                            "sonar_cm": round(float(sonar_cm), 1) if isinstance(sonar_cm, (int, float)) else None,
                            "frame_url": f"./api/map/frame/{fname}",
                        }
                        sec_lms.append(entry)
                        if dedup_key and dedup_key not in seen_keys:
                            seen_keys.add(dedup_key)
                            landmarks.append(entry)

                    rec = {
                        "sector": i + 1,
                        "heading_deg": deg,
                        "sonar_cm": round(float(sonar_cm), 1) if isinstance(sonar_cm, (int, float)) else None,
                        "summary": str(parsed.get("summary") or "")[:200],
                        "landmark_count": len(sec_lms),
                        "latency_ms": ms,
                        "frame_url": f"./api/map/frame/{fname}",
                    }
                    collected_sectors.append(rec)
                    with self._map_lock:
                        self._map_state["sectors"] = list(collected_sectors)
                        self._map_state["landmarks"] = list(landmarks)

                # Rotate gently back near heading 0° for predictable post-scan orientation
                if n_sectors > 1 and not self._map_stop.is_set():
                    self._turn_by_deg(step_deg, speed=125)

                built_at = _utc_iso()
                kb_saved = False
                kb_chunks = 0
                note_id = f"rover_map_{int(time.time())}"
                if save_to_kb and landmarks:
                    lines = [
                        f"# RAMDeck Room Topological Landmark Map ({built_at})",
                        f"- **Total Mapped Sectors:** {len(collected_sectors)}",
                        f"- **Unique Landmarks Found:** {len(landmarks)}",
                        "",
                        "## Mapped Landmarks",
                    ]
                    for lm in landmarks:
                        lbl = f' (label: "{lm["label_text"]}")' if lm.get("label_text") else ""
                        lines.append(
                            f"- **{lm['name']}**{lbl} [{lm['category']}] — heading ~{lm['bearing_deg']}°, est. {lm['approx_dist_cm']} cm"
                        )
                    kb_res = _http_json(
                        f"{self.hub_url}/api/v1/kb/note",
                        {
                            "note_id": note_id,
                            "title": f"RAMDeck Room Landmark Map ({built_at[:10]})",
                            "content": "\n".join(lines),
                            "recorded_at": built_at,
                            "source": "ramdeck_rover_map",
                            "force": True,
                        },
                        timeout=60.0,
                    )
                    kb_saved = bool(kb_res.get("ok", True))
                    kb_chunks = int(kb_res.get("chunks") or kb_res.get("total_chunks") or 0)

                saved_doc = {
                    "built_at": built_at,
                    "total_sectors": n_sectors,
                    "landmarks": landmarks,
                    "sectors": collected_sectors,
                    "kb_saved": kb_saved,
                    "kb_chunks": kb_chunks,
                    "note_id": note_id if kb_saved else "",
                }
                self.spatial_map_path.write_text(json.dumps(saved_doc, indent=2), encoding="utf-8")
                with self._map_lock:
                    self._map_state.update(saved_doc)
                    self._map_state["error"] = ""
            except Exception as exc:
                with self._map_lock:
                    self._map_state["error"] = str(exc)
            finally:
                try:
                    self.driver.emergency_stop()
                except Exception:
                    pass
                with self._map_lock:
                    self._map_state["running"] = False

        threading.Thread(target=_worker, name="rover-map-build", daemon=True).start()
        return {"ok": True, "started": True, "total_sectors": n_sectors, "save_to_kb": bool(save_to_kb)}

    def get_route_status(self) -> dict[str, Any]:
        with self._route_lock:
            snap = dict(self._route_state)
            snap["stops"] = list(self._route_state.get("stops") or [])
            snap["results"] = list(self._route_state.get("results") or [])
        return {"ok": True, **snap}

    def stop_route(self) -> dict[str, Any]:
        self._route_stop.set()
        self.driver.emergency_stop()
        return {"ok": True, "stopping": True}

    def _ask_target_grounding(self, target: str, jpeg: bytes, sonar_cm: float | None) -> tuple[dict[str, Any], int]:
        prep = _prep_lane_jpeg(jpeg, max_w=640, draw_lanes=True)
        b64 = base64.b64encode(prep).decode("ascii")
        payload = {
            "model": "default",
            "temperature": 0.05,
            "max_tokens": 170,
            "use_web": False,
            "use_kb": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are the vision brain guiding a small floor rover to a specific target object. "
                        "Vertical yellow lines divide LEFT, CENTER, and RIGHT thirds. "
                        "Reply ONLY with valid JSON: "
                        '{"visible":true/false,"zone":"left"|"center"|"right"|"none",'
                        '"bbox_x_pct":0-100,"width_pct":0-100,"distance":"far"|"medium"|"close"|"arrived"|"none",'
                        '"confidence":0.0-1.0,"read_text":"short printed text seen","evidence":"short reason"}'
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"Target stop: {target}. Front sonar: {sonar_cm} cm. "
                                "Match by distinct color, shape, and label text while rejecting decoy boxes. "
                                "Set distance='arrived' only when close up in front of the target."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
        }
        t0 = time.perf_counter()
        resp = _http_json(f"{self.hub_url}/v1/chat/completions", payload, timeout=60.0)
        ms = int((time.perf_counter() - t0) * 1000)
        txt = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        return _parse_json_object(txt), ms

    def start_multistop_route(
        self,
        *,
        stops: list[str],
        max_steps_per_stop: int = 12,
        stop_cm: float = 58.0,
        save_to_kb: bool = True,
    ) -> dict[str, Any]:
        clean_stops = [str(s).strip()[:80] for s in (stops or []) if str(s).strip()]
        if not clean_stops:
            return {"ok": False, "error": "Provide at least one target stop."}
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        with self._route_lock:
            if self._route_state.get("running"):
                return {"ok": False, "error": "A multi-stop route is already running."}
            self._route_stop.clear()
            self._route_state = {
                "running": True,
                "stops": clean_stops,
                "current_stop_idx": 0,
                "heading_deg": 0.0,
                "results": [
                    {"stop_idx": i, "target": t, "status": "pending", "steps": 0, "sonar_cm": None, "mapped_deg": None, "confirm_url": "", "evidence": "", "trace": []}
                    for i, t in enumerate(clean_stops)
                ],
                "arrived_count": 0,
                "kb_saved": False,
                "kb_chunks": 0,
                "note_id": "",
                "error": "",
                "finished_at": "",
            }
        self.mode = "manual"
        self.driver.emergency_stop()
        max_steps = max(4, min(20, int(max_steps_per_stop or 12)))
        target_stop_cm = max(30.0, min(90.0, float(stop_cm or 58.0)))

        def _worker() -> None:
            heading = 0.0
            try:
                map_doc = self._load_json_file(self.spatial_map_path) or {}
                landmarks = list(map_doc.get("landmarks") or [])
                results = list(self._route_state["results"])
                for idx, target in enumerate(clean_stops):
                    if self._route_stop.is_set():
                        break
                    res_entry = dict(results[idx])
                    res_entry["status"] = "seeking"
                    lm = _fuzzy_landmark_match(target, landmarks)
                    t_stop_start = time.time()
                    if lm is not None and isinstance(lm.get("bearing_deg"), (int, float)):
                        target_deg = float(lm["bearing_deg"])
                        res_entry["mapped_deg"] = int(round(target_deg))
                        delta = ((target_deg - heading + 180.0) % 360.0) - 180.0
                        if abs(delta) >= 12.0:
                            applied = self._turn_by_deg(delta, speed=125)
                            heading = (heading + applied) % 360.0
                    results[idx] = res_entry
                    with self._route_lock:
                        self._route_state["current_stop_idx"] = idx
                        self._route_state["heading_deg"] = round(heading, 1)
                        self._route_state["results"] = list(results)

                    miss_streak = 0
                    last_dir = "right"
                    arrived = False
                    trace: list[dict[str, Any]] = []
                    for step in range(1, max_steps + 1):
                        if self._route_stop.is_set():
                            break
                        time.sleep(0.45)
                        sensors = self.driver.get_sensors(include_ground=False)
                        sonar_val = sensors.get("sonar_cm")
                        sonar_f = float(sonar_val) if isinstance(sonar_val, (int, float)) else None
                        jpeg, _ts = self.driver.get_frame()
                        if not jpeg:
                            continue
                        try:
                            vis, lat_ms = self._ask_target_grounding(target, jpeg, sonar_f)
                        except Exception as exc:
                            vis, lat_ms = {"visible": False, "zone": "none", "error": str(exc)}, 0
                        visible = bool(vis.get("visible"))
                        zone = str(vis.get("zone") or "none").strip().lower()
                        dist = str(vis.get("distance") or "none").strip().lower()
                        conf = float(vis.get("confidence") or 0.0)
                        bbox_x = float(vis.get("bbox_x_pct") or 50.0)
                        width_pct = float(vis.get("width_pct") or 0.0)
                        is_arrived = visible and conf >= 0.50 and (
                            (dist == "arrived" and width_pct >= 28.0)
                            or width_pct >= 36.0
                            or (dist == "close" and width_pct >= 26.0 and sonar_f is not None and sonar_f <= min(target_stop_cm, 50.0))
                            or (sonar_f is not None and sonar_f <= 30.0 and zone == "center" and width_pct >= 22.0)
                        )
                        action_taken = "hold"
                        if is_arrived:
                            self.driver.emergency_stop()
                            cf_name = f"route_stop_{idx + 1}_{int(time.time() * 1000)}.jpg"
                            (self.spatial_map_dir / cf_name).write_bytes(jpeg)
                            res_entry["confirm_url"] = f"./api/map/frame/{cf_name}"
                            res_entry["evidence"] = str(vis.get("evidence") or vis.get("read_text") or "Target confirmed")[:160]
                            res_entry["sonar_cm"] = round(sonar_f, 1) if sonar_f is not None else None
                            action_taken = "arrived"
                            arrived = True
                        elif visible and conf >= 0.42:
                            miss_streak = 0
                            if zone == "left" or bbox_x < 35.0:
                                last_dir = "left"
                                dur = 200 if bbox_x < 22.0 else 140
                                self.driver.send_cmd("left", speed=125, duration_ms=dur)
                                heading = (heading - dur / self.ms_per_deg) % 360.0
                                time.sleep(dur / 1000.0 + 0.35)
                                action_taken = "left"
                            elif zone == "right" or bbox_x > 65.0:
                                last_dir = "right"
                                dur = 200 if bbox_x > 78.0 else 140
                                self.driver.send_cmd("right", speed=125, duration_ms=dur)
                                heading = (heading + dur / self.ms_per_deg) % 360.0
                                time.sleep(dur / 1000.0 + 0.35)
                                action_taken = "right"
                            elif sonar_f is not None and sonar_f <= self.brake_cm:
                                self.driver.send_cmd("backward", speed=120, duration_ms=240)
                                time.sleep(0.55)
                                self.driver.send_cmd("right", speed=125, duration_ms=240)
                                heading = (heading + 240.0 / self.ms_per_deg) % 360.0
                                time.sleep(0.55)
                                action_taken = "avoid"
                            else:
                                dur = 860 if (width_pct < 20.0 and (sonar_f is None or sonar_f > 75.0)) else (620 if width_pct < 28.0 else 320)
                                self.driver.send_cmd("forward", speed=130, duration_ms=dur)
                                time.sleep(dur / 1000.0 + 0.35)
                                action_taken = "forward"
                        else:
                            miss_streak += 1
                            if sonar_f is not None and sonar_f <= 20.0:
                                self.driver.send_cmd("backward", speed=120, duration_ms=280)
                                time.sleep(0.55)
                            scan_dir = "left" if (miss_streak == 1 and last_dir == "left") else "right"
                            dur = 300
                            self.driver.send_cmd(scan_dir, speed=125, duration_ms=dur)
                            heading = (heading + (dur if scan_dir == "right" else -dur) / self.ms_per_deg) % 360.0
                            time.sleep(dur / 1000.0 + 0.35)
                            action_taken = f"scan_{scan_dir}"

                        trace.append({
                            "step": step,
                            "elapsed_s": round(time.time() - t_stop_start, 2),
                            "heading_deg": round(heading, 1),
                            "sonar_cm": round(sonar_f, 1) if sonar_f is not None else None,
                            "visible": visible,
                            "bbox_x_pct": round(bbox_x, 1),
                            "width_pct": round(width_pct, 1),
                            "confidence": round(conf, 2),
                            "action": action_taken,
                            "latency_ms": lat_ms,
                        })
                        res_entry["steps"] = step
                        res_entry["sonar_cm"] = round(sonar_f, 1) if sonar_f is not None else None
                        res_entry["trace"] = trace
                        res_entry["status"] = "arrived" if arrived else "seeking"
                        results[idx] = dict(res_entry)
                        with self._route_lock:
                            self._route_state["heading_deg"] = round(heading, 1)
                            self._route_state["results"] = list(results)
                            self._route_state["arrived_count"] = sum(1 for r in results if r["status"] == "arrived")
                        if arrived:
                            # Back up gently after docking so the next stop has wide turning & visual clearance
                            if idx < len(clean_stops) - 1:
                                self.driver.send_cmd("backward", speed=125, duration_ms=620)
                                time.sleep(0.95)
                                self.driver.emergency_stop()
                            break
                    if not arrived:
                        res_entry["status"] = "stopped" if self._route_stop.is_set() else "missed"
                        results[idx] = dict(res_entry)
                        with self._route_lock:
                            self._route_state["results"] = list(results)

                arrived_count = sum(1 for r in results if r["status"] == "arrived")
                finished_at = _utc_iso()
                kb_saved = False
                kb_chunks = 0
                note_id = f"rover_route_{int(time.time())}"
                if save_to_kb:
                    lines = [
                        f"# RAMDeck Multi-Stop Delivery Route ({finished_at})",
                        f"- **Arrived:** {arrived_count}/{len(clean_stops)} stops",
                        "",
                    ]
                    for r in results:
                        lines.append(
                            f"- Stop {r['stop_idx'] + 1} **{r['target']}**: {r['status'].upper()} "
                            f"({r['steps']} steps, sonar {r['sonar_cm']} cm, mapped {r['mapped_deg']}°) — {r['evidence']}"
                        )
                    kb_res = _http_json(
                        f"{self.hub_url}/api/v1/kb/note",
                        {
                            "note_id": note_id,
                            "title": f"RAMDeck Multi-Stop Route ({arrived_count}/{len(clean_stops)} Arrived)",
                            "content": "\n".join(lines),
                            "recorded_at": finished_at,
                            "source": "ramdeck_rover_route",
                            "force": True,
                        },
                        timeout=60.0,
                    )
                    kb_saved = bool(kb_res.get("ok", True))
                    kb_chunks = int(kb_res.get("chunks") or kb_res.get("total_chunks") or 0)

                final_doc = {
                    "stops": clean_stops,
                    "results": results,
                    "arrived_count": arrived_count,
                    "heading_deg": round(heading, 1),
                    "kb_saved": kb_saved,
                    "kb_chunks": kb_chunks,
                    "note_id": note_id if kb_saved else "",
                    "finished_at": finished_at,
                    "error": "",
                }
                self.last_route_path.write_text(json.dumps(final_doc, indent=2), encoding="utf-8")
                with self._route_lock:
                    self._route_state.update(final_doc)
            except Exception as exc:
                with self._route_lock:
                    self._route_state["error"] = str(exc)
            finally:
                try:
                    self.driver.emergency_stop()
                except Exception:
                    pass
                with self._route_lock:
                    self._route_state["running"] = False

        threading.Thread(target=_worker, name="rover-multistop-route", daemon=True).start()
        return {"ok": True, "started": True, "stops": clean_stops, "save_to_kb": bool(save_to_kb)}

    def get_dual_brain_status(self) -> dict[str, Any]:
        with self._db_lock:
            snap = dict(self._db_state)
        return {"ok": True, **snap, "receipts": dict(self._db_receipts)}

    def get_dual_brain_receipts(self) -> dict[str, Any]:
        with self._db_lock:
            return {"ok": True, "receipts": dict(self._db_receipts)}

    def stop_dual_brain(self) -> dict[str, Any]:
        self._db_stop.set()
        self.driver.emergency_stop()
        return {"ok": True, "stopping": True}

    def _ask_dual_brain_intent(self, goal: str, jpeg: bytes, sonar_cm: float | None) -> tuple[dict[str, Any], int]:
        prep = _prep_lane_jpeg(jpeg, max_w=640, draw_lanes=True)
        b64 = base64.b64encode(prep).decode("ascii")
        payload = {
            "model": "default",
            "temperature": 0.05,
            "max_tokens": 160,
            "use_web": False,
            "use_kb": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are the high-level System 2 planner for a dual-brain autonomous floor rover. "
                        "Vertical yellow lines divide LEFT, CENTER, and RIGHT thirds. "
                        "Reply ONLY with valid JSON: "
                        '{"goal_bias":"left"|"right"|"forward"|"stop","target_visible":true/false,'
                        '"bbox_x_pct":0-100,"width_pct":0-100,"arrived":true/false,'
                        '"confidence":0.0-1.0,"semantic_note":"short 6-10 word steering reason"}'
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"Goal: {goal}. Front sonar: {sonar_cm} cm. "
                                "Pick goal_bias to steer safely toward the goal around boxes. "
                                "Set arrived=true only when genuinely close up in front of the target."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
        }
        t0 = time.perf_counter()
        resp = _http_json(f"{self.hub_url}/v1/chat/completions", payload, timeout=60.0)
        ms = int((time.perf_counter() - t0) * 1000)
        txt = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        return _parse_json_object(txt), ms

    def _log_dagger_frame(self, jpeg: bytes, sonar_cm: float | None, s1_action: str, s2_bias: str, note: str) -> None:
        if s2_bias not in ("left", "right", "forward", "backward"):
            return
        try:
            fname = f"dagger_{int(time.time() * 1000)}.jpg"
            (self.frames_dir / fname).write_bytes(jpeg)
            ep_row = {
                "ts": _utc_iso(),
                "frame": fname,
                "sonar_cm": round(float(sonar_cm), 1) if isinstance(sonar_cm, (int, float)) else 150.0,
                "action": s1_action,
                "tag": "dual_brain_dagger",
                "source": "dual_brain_dagger",
            }
            gr_row = {
                "ts": _utc_iso(),
                "frame": fname,
                "sonar_cm": round(float(sonar_cm), 1) if isinstance(sonar_cm, (int, float)) else 150.0,
                "orig_action": s1_action,
                "label": s2_bias,
                "reason": str(note or "System 2 steering correction")[:180],
                "source": "teacher",
                "tag": "dual_brain_dagger",
            }
            with self.episodes_log.open("a", encoding="utf-8") as ef:
                ef.write(json.dumps(ep_row) + "\n")
            with self.graded_log.open("a", encoding="utf-8") as gf:
                gf.write(json.dumps(gr_row) + "\n")
            self.episode_count += 1
        except Exception:
            pass

    def start_dual_brain(
        self,
        *,
        goal: str,
        mode: str = "dual_brain",
        max_seconds: int = 60,
        stop_cm: float = 52.0,
    ) -> dict[str, Any]:
        run_mode = str(mode or "dual_brain").strip().lower()
        if run_mode not in ("dual_brain", "vlm_only"):
            return {"ok": False, "error": "Mode must be 'dual_brain' or 'vlm_only'."}
        clean_goal = str(goal or "").strip()[:140] or "Navigate smoothly around boxes to the green Limes box"
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        secs = max(10, min(150, int(max_seconds or 60)))
        with self._db_lock:
            if self._db_state.get("running"):
                return {"ok": False, "error": "A Dual-Brain FSD run is already active."}
            self._db_stop.clear()
            self._db_state = {
                "running": True,
                "mode": run_mode,
                "goal": clean_goal,
                "elapsed_s": 0.0,
                "s1_steps": 0,
                "s1_action": "starting",
                "s1_latency_ms": 0,
                "s1_vetoes": 0,
                "s2_calls": 0,
                "s2_bias": "none",
                "s2_latency_ms": 0,
                "s2_note": "Waiting for first System 2 plan...",
                "target_visible": False,
                "motion_continuity_pct": 0.0,
                "dagger_logged": 0,
                "arrived": False,
                "sonar_cm": None,
                "confirm_url": "",
                "error": "",
            }
        self.mode = "manual"
        self.driver.emergency_stop()

        def _worker() -> None:
            t_start = time.time()
            active_motion_s = 0.0
            s1_steps = 0
            s1_vetoes = 0
            s2_calls = 0
            dagger_logged = 0
            arrived = False
            confirm_url = ""
            s2_lock = threading.Lock()
            shared_intent: dict[str, Any] = {
                "goal_bias": "none",
                "target_visible": False,
                "width_pct": 0.0,
                "arrived": False,
                "confidence": 0.0,
                "latency_ms": 0,
                "semantic_note": "Initial scan...",
                "ts": 0.0,
            }
            s1_lat_samples: list[int] = []
            s2_lat_samples: list[int] = []

            def _s2_planner() -> None:
                nonlocal s2_calls
                while not self._db_stop.is_set() and (time.time() - t_start) < secs:
                    jpeg, _ts = self.driver.get_frame()
                    if not jpeg:
                        time.sleep(0.3)
                        continue
                    sonar_now = self.last_sonar_cm
                    try:
                        vis, ms = self._ask_dual_brain_intent(clean_goal, jpeg, sonar_now)
                        bias = str(vis.get("goal_bias") or "forward").strip().lower()
                        if bias not in ("left", "right", "forward", "stop"):
                            bias = "forward"
                        s2_calls += 1
                        s2_lat_samples.append(ms)
                        with s2_lock:
                            shared_intent.update({
                                "goal_bias": bias,
                                "target_visible": bool(vis.get("target_visible")),
                                "width_pct": float(vis.get("width_pct") or 0.0),
                                "arrived": bool(vis.get("arrived")),
                                "confidence": float(vis.get("confidence") or 0.0),
                                "latency_ms": ms,
                                "semantic_note": str(vis.get("semantic_note") or "")[:120],
                                "ts": time.time(),
                                "frame_jpg": jpeg,
                            })
                    except Exception as exc:
                        with s2_lock:
                            shared_intent["semantic_note"] = f"Planner retry: {str(exc)[:60]}"
                        time.sleep(0.8)

            s2_thr: threading.Thread | None = None
            try:
                if run_mode == "dual_brain":
                    s2_thr = threading.Thread(target=_s2_planner, name="rover-s2-planner", daemon=True)
                    s2_thr.start()
                last_dagger_ts = 0.0
                predictor = self._ensure_student_predictor() if run_mode == "dual_brain" else None

                while not self._db_stop.is_set() and (time.time() - t_start) < secs:
                    sensors = self.driver.get_sensors(include_ground=False)
                    sonar_v = sensors.get("sonar_cm")
                    sonar_f = float(sonar_v) if isinstance(sonar_v, (int, float)) else None
                    if sonar_f is not None:
                        self.last_sonar_cm = sonar_f
                    jpeg, _ts = self.driver.get_frame()
                    if not jpeg:
                        time.sleep(0.1)
                        continue

                    if run_mode == "vlm_only":
                        # Honest stop-and-wait System 2 baseline
                        self.driver.emergency_stop()
                        try:
                            vis, ms = self._ask_dual_brain_intent(clean_goal, jpeg, sonar_f)
                        except Exception as exc:
                            vis, ms = {"goal_bias": "stop", "semantic_note": str(exc)[:60]}, 0
                        s2_calls += 1
                        s2_lat_samples.append(ms)
                        bias = str(vis.get("goal_bias") or "forward").strip().lower()
                        if bias not in ("left", "right", "forward", "stop"):
                            bias = "forward"
                        w_pct = float(vis.get("width_pct") or 0.0)
                        is_arr = bool(vis.get("arrived")) and w_pct >= 26.0 or (bool(vis.get("target_visible")) and w_pct >= 34.0)
                        if is_arr:
                            cf = f"dual_vlm_confirm_{int(time.time() * 1000)}.jpg"
                            (self.spatial_map_dir / cf).write_bytes(jpeg)
                            confirm_url = f"./api/map/frame/{cf}"
                            arrived = True
                            break
                        action = bias if bias != "stop" else "right"
                        if action == "forward" and sonar_f is not None and sonar_f <= self.brake_cm:
                            action = "right"
                            s1_vetoes += 1
                        dur_ms = 420 if action == "forward" else 220
                        self.driver.send_cmd(action, speed=125, duration_ms=dur_ms)
                        active_motion_s += dur_ms / 1000.0
                        s1_steps += 1
                        time.sleep(dur_ms / 1000.0 + 0.1)
                        self.driver.emergency_stop()
                        with self._db_lock:
                            elapsed = max(0.1, time.time() - t_start)
                            self._db_state.update({
                                "elapsed_s": round(elapsed, 2),
                                "s1_steps": s1_steps,
                                "s1_action": action,
                                "s1_latency_ms": ms,
                                "s1_vetoes": s1_vetoes,
                                "s2_calls": s2_calls,
                                "s2_bias": bias,
                                "s2_latency_ms": ms,
                                "s2_note": str(vis.get("semantic_note") or "")[:120],
                                "target_visible": bool(vis.get("target_visible")),
                                "motion_continuity_pct": round(min(100.0, (active_motion_s / elapsed) * 100.0), 1),
                                "sonar_cm": round(sonar_f, 1) if sonar_f is not None else None,
                            })
                    else:
                        # System 1 fast fluid loop (~22 ms) + non-blocking System 2 bias + hard sonar safety veto
                        t_s1 = time.perf_counter()
                        with s2_lock:
                            intent_snap = dict(shared_intent)
                        s2_bias = str(intent_snap.get("goal_bias") or "none")
                        s2_vis = bool(intent_snap.get("target_visible"))
                        s2_w = float(intent_snap.get("width_pct") or 0.0)
                        s2_arr = bool(intent_snap.get("arrived"))
                        s2_age = time.time() - float(intent_snap.get("ts") or 0.0)

                        if s2_vis and ((s2_arr and s2_w >= 26.0) or s2_w >= 34.0 or (sonar_f is not None and sonar_f <= stop_cm and s2_w >= 24.0)):
                            self.driver.emergency_stop()
                            cf = f"dual_fsd_confirm_{int(time.time() * 1000)}.jpg"
                            (self.spatial_map_dir / cf).write_bytes(jpeg)
                            confirm_url = f"./api/map/frame/{cf}"
                            arrived = True
                            break

                        raw_action = "forward"
                        if predictor is not None:
                            try:
                                pred_act, probs = predictor.predict(jpeg, sonar_f if sonar_f is not None else 150.0)
                                s1_ms = int(round((time.perf_counter() - t_s1) * 1000))
                                raw_action = str(pred_act or "forward")
                                # Apply soft System 2 semantic goal bias if recent (< 20s)
                                if isinstance(probs, dict) and s2_age < 20.0 and s2_bias in ("left", "right", "forward"):
                                    boosted = dict(probs)
                                    boosted[s2_bias] = float(boosted.get(s2_bias, 0.0)) + 0.45
                                    action = max(boosted, key=lambda k: boosted[k])
                                else:
                                    action = raw_action
                            except Exception:
                                s1_ms = int(round((time.perf_counter() - t_s1) * 1000))
                                action = s2_bias if (s2_age < 20.0 and s2_bias in ("left", "right", "forward")) else "forward"
                        else:
                            s1_ms = int(round((time.perf_counter() - t_s1) * 1000))
                            action = s2_bias if (s2_age < 20.0 and s2_bias in ("left", "right", "forward")) else "forward"

                        s1_lat_samples.append(max(1, s1_ms))

                        # DAgger logging when System 2 disagrees with System 1's raw reflex
                        if (
                            s2_age < 3.0
                            and float(intent_snap.get("ts") or 0.0) > last_dagger_ts
                            and s2_bias in ("left", "right", "forward")
                            and s2_bias != raw_action
                        ):
                            last_dagger_ts = float(intent_snap["ts"])
                            self._log_dagger_frame(
                                intent_snap.get("frame_jpg") or jpeg,
                                sonar_f,
                                raw_action,
                                s2_bias,
                                str(intent_snap.get("semantic_note") or ""),
                            )
                            dagger_logged += 1

                        # Hard System 1 ultrasonic safety veto ALWAYS overrides System 2
                        if action == "forward" and sonar_f is not None and sonar_f <= self.brake_cm:
                            s1_vetoes += 1
                            action = "backward" if sonar_f <= 16.0 else "right"
                        if action == "backward" and sonar_f is not None and sonar_f > 60.0:
                            action = s2_bias if s2_bias in ("left", "right", "forward") else "forward"

                        # Smooth measured cruise so async System 2 tracks target without overshooting
                        dur_ms = 220 if action == "forward" else 160
                        self.driver.send_cmd(action, speed=118, duration_ms=dur_ms)
                        active_motion_s += dur_ms / 1000.0
                        s1_steps += 1
                        time.sleep(max(0.08, dur_ms / 1000.0 + 0.02))
                        with self._db_lock:
                            elapsed = max(0.1, time.time() - t_start)
                            self._db_state.update({
                                "elapsed_s": round(elapsed, 2),
                                "s1_steps": s1_steps,
                                "s1_action": action,
                                "s1_latency_ms": max(1, s1_ms),
                                "s1_vetoes": s1_vetoes,
                                "s2_calls": s2_calls,
                                "s2_bias": s2_bias,
                                "s2_latency_ms": int(intent_snap.get("latency_ms") or 0),
                                "s2_note": str(intent_snap.get("semantic_note") or "")[:120],
                                "target_visible": s2_vis,
                                "motion_continuity_pct": round(min(100.0, (active_motion_s / elapsed) * 100.0), 1),
                                "dagger_logged": dagger_logged,
                                "sonar_cm": round(sonar_f, 1) if sonar_f is not None else None,
                            })

                elapsed = max(0.1, time.time() - t_start)
                receipt = {
                    "mode": run_mode,
                    "goal": clean_goal,
                    "elapsed_s": round(elapsed, 2),
                    "s1_steps": s1_steps,
                    "s1_median_ms": sorted(s1_lat_samples)[len(s1_lat_samples) // 2] if s1_lat_samples else (sorted(s2_lat_samples)[len(s2_lat_samples) // 2] if s2_lat_samples else 0),
                    "s1_vetoes": s1_vetoes,
                    "s2_calls": s2_calls,
                    "s2_median_ms": sorted(s2_lat_samples)[len(s2_lat_samples) // 2] if s2_lat_samples else 0,
                    "motion_continuity_pct": round(min(100.0, (active_motion_s / elapsed) * 100.0), 1),
                    "dagger_logged": dagger_logged,
                    "arrived": arrived,
                    "confirm_url": confirm_url,
                    "recorded_at": _utc_iso(),
                }
                with self._db_lock:
                    self._db_receipts[run_mode] = receipt
                    self._db_state.update({
                        "elapsed_s": receipt["elapsed_s"],
                        "arrived": arrived,
                        "confirm_url": confirm_url,
                        "motion_continuity_pct": receipt["motion_continuity_pct"],
                        "dagger_logged": dagger_logged,
                        "error": "",
                    })
                    try:
                        self.dual_brain_receipts_path.write_text(json.dumps(self._db_receipts, indent=2), encoding="utf-8")
                    except Exception:
                        pass
            except Exception as exc:
                with self._db_lock:
                    self._db_state["error"] = str(exc)
            finally:
                self._db_stop.set()
                try:
                    self.driver.emergency_stop()
                except Exception:
                    pass
                with self._db_lock:
                    self._db_state["running"] = False

        threading.Thread(target=_worker, name="rover-dual-brain", daemon=True).start()
        return {"ok": True, "started": True, "mode": run_mode, "goal": clean_goal, "max_seconds": secs}

    _ALLOWED_MISSION_PRIMITIVES = (
        "patrol_sweep",
        "map_room",
        "dual_brain_goto",
        "multistop_route",
        "save_mission_kb",
        "auto_retrain_student",
    )

    def _validate_mission_steps(self, raw_steps: list[Any]) -> list[dict[str, Any]]:
        clean: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_steps or []):
            if not isinstance(item, dict):
                continue
            prim = str(item.get("primitive") or "").strip().lower()
            if prim not in self._ALLOWED_MISSION_PRIMITIVES:
                raise ValueError(f"Unsupported mission primitive: '{prim}'")
            params = item.get("params") if isinstance(item.get("params"), dict) else {}
            clean.append({
                "idx": idx,
                "primitive": prim,
                "label": str(item.get("label") or prim.replace("_", " ").title())[:80],
                "params": params,
                "status": "pending",
                "summary": "",
                "elapsed_s": 0.0,
                "proof_url": "",
            })
        return clean

    def plan_mission(self, prompt: str) -> dict[str, Any]:
        q = str(prompt or "").strip()
        if not q:
            return {"ok": False, "error": "Enter a mission prompt first."}
        if not self.hub_url:
            return {"ok": False, "error": "No Hub URL configured."}
        payload = {
            "model": "default",
            "temperature": 0.1,
            "max_tokens": 350,
            "use_web": False,
            "use_kb": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are the Mission Commander for a home floor rover. "
                        "Decompose the user's plain-English mission into an ordered JSON array of safe rover steps. "
                        "Use ONLY these exact primitives: "
                        "patrol_sweep (params: {sectors: 4}), "
                        "map_room (params: {sectors: 6}), "
                        "dual_brain_goto (params: {goal: string, max_seconds: 45}), "
                        "multistop_route (params: {stops: [string]}), "
                        "save_mission_kb (params: {title: string}), "
                        "auto_retrain_student (params: {epochs: 12}). "
                        'Reply ONLY with valid JSON: {"steps":[{"primitive":"...","label":"short human label","params":{...}}]}.'
                    ),
                },
                {"role": "user", "content": q},
            ],
        }
        try:
            resp = _http_json(f"{self.hub_url}/v1/chat/completions", payload, timeout=60.0)
            txt = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            parsed = _parse_json_object(txt)
            raw_steps = parsed.get("steps") or []
            if not isinstance(raw_steps, list) or not raw_steps:
                raise RuntimeError("Hub returned an empty mission plan.")
            steps = self._validate_mission_steps(raw_steps)
            return {"ok": True, "prompt": q, "steps": steps}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"Mission planning failed: {exc}"}

    def get_mission_status(self) -> dict[str, Any]:
        with self._mission_lock:
            snap = dict(self._mission_state)
            snap["steps"] = [dict(s) for s in (self._mission_state.get("steps") or [])]
        return {"ok": True, **snap}

    def stop_mission(self) -> dict[str, Any]:
        self._mission_stop.set()
        self._db_stop.set()
        self._route_stop.set()
        self._map_stop.set()
        self.driver.emergency_stop()
        return {"ok": True, "stopping": True}

    def start_mission(
        self,
        *,
        prompt: str = "",
        auto_plan: bool = True,
        steps: list[Any] | None = None,
    ) -> dict[str, Any]:
        with self._mission_lock:
            if self._mission_state.get("running"):
                return {"ok": False, "error": "A mission is already running."}
        if steps is not None:
            try:
                clean_steps = self._validate_mission_steps(steps)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            clean_prompt = str(prompt or "Custom mission").strip()
        elif auto_plan:
            planned = self.plan_mission(prompt)
            if not planned.get("ok"):
                return planned
            clean_steps = list(planned["steps"])
            clean_prompt = str(planned["prompt"])
        else:
            return {"ok": False, "error": "Provide steps or enable auto_plan."}

        mission_id = f"mission_{int(time.time())}"
        with self._mission_lock:
            self._mission_stop.clear()
            self._mission_state = {
                "running": True,
                "mission_id": mission_id,
                "prompt": clean_prompt,
                "steps": clean_steps,
                "current_idx": 0,
                "kb_saved": False,
                "kb_chunks": 0,
                "error": "",
                "finished_at": "",
            }
        self.mode = "manual"
        self.driver.emergency_stop()

        def _wait_flag(getter, timeout_s: float) -> dict[str, Any]:
            t_end = time.time() + timeout_s
            while time.time() < t_end and not self._mission_stop.is_set():
                st = getter()
                if not st.get("running"):
                    return st
                time.sleep(1.0)
            return getter()

        def _worker() -> None:
            step_list = list(clean_steps)
            kb_saved = False
            kb_chunks = 0
            try:
                for i, st in enumerate(step_list):
                    if self._mission_stop.is_set():
                        st["status"] = "stopped"
                        continue
                    prim = st["primitive"]
                    params = st.get("params") or {}
                    st["status"] = "running"
                    with self._mission_lock:
                        self._mission_state["current_idx"] = i
                        self._mission_state["steps"] = [dict(x) for x in step_list]
                    t0 = time.time()

                    if prim == "patrol_sweep":
                        n_sec = max(2, min(6, int(params.get("sectors") or 4)))
                        res = self.start_patrol_sweep(sectors=n_sec, save_to_kb=False)
                        if not res.get("ok"):
                            raise RuntimeError(res.get("error") or "patrol_sweep failed")
                        final = _wait_flag(self.get_patrol_sweep_status, 240.0)
                        st["summary"] = f"{final.get('overall_verdict')} · {final.get('alert_count', 0)}/{len(final.get('sectors') or [])} flagged"
                        secs = final.get("sectors") or []
                        if secs:
                            st["proof_url"] = str(secs[0].get("frame_url") or "")

                    elif prim == "map_room":
                        n_sec = max(4, min(8, int(params.get("sectors") or 6)))
                        res = self.start_map_build(sectors=n_sec, save_to_kb=False)
                        if not res.get("ok"):
                            raise RuntimeError(res.get("error") or "map_room failed")
                        final = _wait_flag(self.get_map_status, 300.0)
                        st["summary"] = f"Mapped {len(final.get('landmarks') or [])} landmarks"
                        secs = final.get("sectors") or []
                        if secs:
                            st["proof_url"] = str(secs[0].get("frame_url") or "")

                    elif prim == "dual_brain_goto":
                        goal = str(params.get("goal") or "Navigate to the green Limes box")
                        m_sec = max(15, min(90, int(params.get("max_seconds") or 45)))
                        res = self.start_dual_brain(goal=goal, mode="dual_brain", max_seconds=m_sec)
                        if not res.get("ok"):
                            raise RuntimeError(res.get("error") or "dual_brain_goto failed")
                        final = _wait_flag(self.get_dual_brain_status, m_sec + 25.0)
                        st["summary"] = (
                            f"{'Arrived' if final.get('arrived') else 'Explored'} · "
                            f"{final.get('s1_steps', 0)} steps · {final.get('motion_continuity_pct', 0)}% moving · "
                            f"{final.get('dagger_logged', 0)} DAgger"
                        )
                        st["proof_url"] = str(final.get("confirm_url") or "")

                    elif prim == "multistop_route":
                        stops = params.get("stops") or ["Limes box"]
                        res = self.start_multistop_route(stops=list(stops), max_steps_per_stop=12, save_to_kb=False)
                        if not res.get("ok"):
                            raise RuntimeError(res.get("error") or "multistop_route failed")
                        final = _wait_flag(self.get_route_status, 360.0)
                        st["summary"] = f"{final.get('arrived_count', 0)}/{len(stops)} stops arrived"
                        rlist = final.get("results") or []
                        if rlist and rlist[-1].get("confirm_url"):
                            st["proof_url"] = str(rlist[-1]["confirm_url"])

                    elif prim == "auto_retrain_student":
                        ep = max(4, min(30, int(params.get("epochs") or 12)))
                        prev_meta = self._load_student_meta() or {}
                        prev_acc = prev_meta.get("best_val_acc") or prev_meta.get("val_acc")
                        if _distill is None or not getattr(_distill, "TORCH_AVAILABLE", False):
                            st["summary"] = "Skipped (PyTorch unavailable)"
                        else:
                            res = self.start_student_training(epochs=ep)
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error") or "auto_retrain_student failed")
                            t_end = time.time() + 180.0
                            while time.time() < t_end and not self._mission_stop.is_set():
                                with self._job_lock:
                                    t_st = dict(self._train_state)
                                if not t_st.get("running"):
                                    break
                                time.sleep(1.5)
                            tr = t_st.get("result") or {}
                            new_acc = tr.get("best_val_acc") or tr.get("val_acc")
                            if prev_acc is not None and new_acc is not None:
                                st["summary"] = f"Retrained ({ep} ep): {float(prev_acc)*100:.1f}% → {float(new_acc)*100:.1f}% holdout"
                            elif new_acc is not None:
                                st["summary"] = f"Retrained ({ep} ep): {float(new_acc)*100:.1f}% holdout"
                            else:
                                st["summary"] = f"Retrained Student ({ep} ep)"

                    elif prim == "save_mission_kb":
                        title = str(params.get("title") or f"RAMDeck Rover Mission Debrief ({_utc_iso()[:10]})")[:80]
                        lines = [
                            f"# {title}",
                            f"- **Mission ID:** {mission_id}",
                            f"- **Prompt:** {clean_prompt}",
                            f"- **Completed At:** {_utc_iso()}",
                            "",
                            "## Completed Steps",
                        ]
                        for prev in step_list[:i]:
                            lines.append(f"- **{prev['label']}** (`{prev['primitive']}`): {prev['summary']} ({prev['elapsed_s']:.1f}s)")
                        kb_res = _http_json(
                            f"{self.hub_url}/api/v1/kb/note",
                            {
                                "note_id": mission_id,
                                "title": title,
                                "content": "\n".join(lines),
                                "recorded_at": _utc_iso(),
                                "source": "ramdeck_rover_mission",
                                "force": True,
                            },
                            timeout=60.0,
                        )
                        kb_saved = bool(kb_res.get("ok", True))
                        kb_chunks = int(kb_res.get("chunks") or kb_res.get("total_chunks") or 0)
                        st["summary"] = f"Saved to Knowledge Vault ({kb_chunks} chunks)"

                    st["elapsed_s"] = round(time.time() - t0, 1)
                    st["status"] = "done"
                    with self._mission_lock:
                        self._mission_state["steps"] = [dict(x) for x in step_list]
                        self._mission_state["kb_saved"] = kb_saved
                        self._mission_state["kb_chunks"] = kb_chunks

                finished_at = _utc_iso()
                final_doc = {
                    "mission_id": mission_id,
                    "prompt": clean_prompt,
                    "steps": step_list,
                    "kb_saved": kb_saved,
                    "kb_chunks": kb_chunks,
                    "finished_at": finished_at,
                    "error": "",
                }
                self.latest_mission_path.write_text(json.dumps(final_doc, indent=2), encoding="utf-8")
                with self._mission_lock:
                    self._mission_state.update(final_doc)
            except Exception as exc:
                with self._mission_lock:
                    self._mission_state["error"] = str(exc)
            finally:
                try:
                    self.driver.emergency_stop()
                except Exception:
                    pass
                with self._mission_lock:
                    self._mission_state["running"] = False

        threading.Thread(target=_worker, name="rover-mission-exec", daemon=True).start()
        return {"ok": True, "started": True, "mission_id": mission_id, "steps": clean_steps}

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
            if path == "/api/map/status":
                self._send_json(200, ctrl.get_map_status())
                return
            if path.startswith("/api/map/frame/"):
                fname = urllib.request.unquote(path[len("/api/map/frame/"):])
                if not fname or pathlib.Path(fname).name != fname or ".." in fname or "/" in fname or "\\" in fname or not fname.lower().endswith(".jpg"):
                    self._send_json(400, {"ok": False, "error": "Invalid map frame filename."})
                    return
                target = ctrl.spatial_map_dir / fname
                if not target.exists() or not target.is_file():
                    self._send_json(404, {"ok": False, "error": "Map frame not found."})
                    return
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=300")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/route/status":
                self._send_json(200, ctrl.get_route_status())
                return
            if path == "/api/dual_brain/status":
                self._send_json(200, ctrl.get_dual_brain_status())
                return
            if path == "/api/dual_brain/receipts":
                self._send_json(200, ctrl.get_dual_brain_receipts())
                return
            if path == "/api/mission/status":
                self._send_json(200, ctrl.get_mission_status())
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
            if path == "/api/map/build":
                res = ctrl.start_map_build(
                    sectors=int(body.get("sectors", 6)),
                    save_to_kb=bool(body.get("save_to_kb", True)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/route/start":
                raw_stops = body.get("stops")
                if isinstance(raw_stops, str):
                    stops = [s.strip() for s in raw_stops.split(",") if s.strip()]
                elif isinstance(raw_stops, list):
                    stops = [str(s).strip() for s in raw_stops if str(s).strip()]
                else:
                    stops = []
                res = ctrl.start_multistop_route(
                    stops=stops,
                    max_steps_per_stop=int(body.get("max_steps_per_stop", 12)),
                    stop_cm=float(body.get("stop_cm", 58.0)),
                    save_to_kb=bool(body.get("save_to_kb", True)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/route/stop":
                self._send_json(200, ctrl.stop_route())
                return
            if path == "/api/dual_brain/start":
                res = ctrl.start_dual_brain(
                    goal=str(body.get("goal") or ""),
                    mode=str(body.get("mode") or "dual_brain"),
                    max_seconds=int(body.get("max_seconds", 60)),
                    stop_cm=float(body.get("stop_cm", 52.0)),
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/dual_brain/stop":
                self._send_json(200, ctrl.stop_dual_brain())
                return
            if path == "/api/mission/plan":
                res = ctrl.plan_mission(str(body.get("prompt") or ""))
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/mission/execute":
                res = ctrl.start_mission(
                    prompt=str(body.get("prompt") or ""),
                    auto_plan=bool(body.get("auto_plan", True)),
                    steps=body.get("steps") if isinstance(body.get("steps"), list) else None,
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/mission/stop":
                self._send_json(200, ctrl.stop_mission())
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
