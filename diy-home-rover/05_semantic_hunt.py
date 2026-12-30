#!/usr/bin/env python3
"""Step 5 — Zero-Shot Semantic Room Audit & Target-Seeking ("Go Find [Anything]").

Uses your local Vision AI on the RAMDeck Hub (no cloud APIs, zero retraining) to do
two things ultrasonic sensors cannot do and cloud robot vacuums do not do privately:
  1. --mode audit : Rotates ~360 deg in 8 sectors, reads objects, box text, doors/blinds,
                    and floor hazards, then renders `room_audit_radar.png` (1920x1080).
  2. --mode hunt  : Scans for any natural-language target (e.g. "green cardboard box
                    labeled Limes"), steers straight to it using visual servoing +
                    ultrasonic safety, stops in front, and saves `confirmation.jpg`.

Always calls /api/estop on exit or Ctrl+C.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import math
import pathlib
import re
import sys
import time
import urllib.request
from typing import Any

from PIL import Image, ImageDraw, ImageFont

FONT_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FONT_REG = "/System/Library/Fonts/Supplemental/Arial.ttf"


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    for p in ((FONT_BOLD, FONT_REG) if bold else (FONT_REG, FONT_BOLD)):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _get_bytes(url: str, timeout: float = 8.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _get_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    return json.loads(_get_bytes(url, timeout=timeout).decode("utf-8", errors="replace"))


def _post_json(url: str, body: dict[str, Any], timeout: float = 45.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _parse_json_obj(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    m = re.search(r"\{.*\}", raw, flags=re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}


def _prep_jpeg(raw: bytes, *, max_w: int = 640, draw_lanes: bool = False) -> bytes:
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if im.width > max_w:
        nh = max(1, int(round(im.height * (max_w / im.width))))
        im = im.resize((max_w, nh), Image.Resampling.LANCZOS)
    if draw_lanes:
        d = ImageDraw.Draw(im)
        w, h = im.size
        x1, x2 = w // 3, (2 * w) // 3
        for xx in (x1, x2):
            d.line([(xx, 0), (xx, h)], fill=(255, 230, 0), width=2)
        f = _font(18)
        for lbl, cx in (("LEFT", x1 // 2), ("CENTER", w // 2), ("RIGHT", x2 + (w - x2) // 2)):
            bb = d.textbbox((0, 0), lbl, font=f)
            tw = bb[2] - bb[0]
            d.rectangle([cx - tw // 2 - 6, 4, cx + tw // 2 + 6, 28], fill=(0, 0, 0))
            d.text((cx - tw // 2, 6), lbl, fill=(255, 230, 0), font=f)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=86)
    return buf.getvalue()


def _ask_hub_vision(hub: str, jpeg: bytes, system_prompt: str, user_prompt: str, max_tokens: int = 220) -> tuple[dict[str, Any], int, str]:
    b64 = base64.b64encode(jpeg).decode("ascii")
    payload = {
        "model": "default",
        "temperature": 0.05,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
    }
    t0 = time.perf_counter()
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = _post_json(f"{hub.rstrip('/')}/v1/chat/completions", payload, timeout=45.0)
            ms = int((time.perf_counter() - t0) * 1000)
            txt = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            return _parse_json_obj(txt), ms, txt
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(2.0)
    assert last_exc is not None
    raise last_exc


def _read_sonar(rover: str) -> float | None:
    try:
        sc = _post_json(f"{rover}/api/sanity-check", {"test_servo": False, "test_motors": False}, timeout=10.0)
        val = sc.get("sonar_cm")
        if isinstance(val, (int, float)):
            return float(val)
    except Exception:
        pass
    try:
        st = _get_json(f"{rover}/api/status", timeout=5.0)
        val = st.get("sonar_cm")
        if isinstance(val, (int, float)):
            return float(val)
    except Exception:
        pass
    return None


def _cmd(rover: str, action: str, speed: int = 130, duration_ms: int = 340) -> dict[str, Any]:
    return _post_json(
        f"{rover}/api/cmd",
        {"action": action, "speed": int(speed), "duration_ms": int(duration_ms)},
        timeout=10.0,
    )


def _cover(im: Image.Image, tw: int, th: int) -> Image.Image:
    sw, sh = im.size
    sc = max(tw / sw, th / sh)
    nw, nh = max(tw, int(round(sw * sc))), max(th, int(round(sh * sc)))
    r = im.convert("RGB").resize((nw, nh), Image.Resampling.LANCZOS)
    return r.crop(((nw - tw) // 2, (nh - th) // 2, (nw - tw) // 2 + tw, (nh - th) // 2 + th))


def _ellipsize(text: str, max_chars: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= max_chars:
        return s
    return s[: max_chars - 1].rstrip(" ,;:-") + "…"


def _render_radar(sectors: list[dict[str, Any]], out_path: pathlib.Path) -> None:
    W, H = 1920, 1080
    canvas = Image.new("RGB", (W, H), (8, 13, 25))
    d = ImageDraw.Draw(canvas)
    # Header (shifted right to leave clean clearance if a brand badge sits top-left)
    d.rounded_rectangle([28, 18, W - 28, 98], radius=18, fill=(15, 23, 42), outline=(56, 189, 248), width=3)
    d.text((54, 34), "360° OFFLINE VISUAL ROOM AUDIT  ·  RAMDeck Local Vision AI", font=_font(33), fill=(255, 255, 255))
    d.text((W - 430, 41), "Cloud API: $0.00  ·  8 Sectors", font=_font(26), fill=(34, 197, 94))

    # Central compass ring — draw ALL spokes FIRST so opaque center badge sits cleanly on top
    cx, cy = W // 2, H // 2 + 28
    card_w, card_h = 418, 286
    positions = [
        (751, 114),   # 0° (top-center)
        (1240, 130),  # 45° (top-right)
        (1474, 444),  # 90° (mid-right)
        (1240, 756),  # 135° (bot-right)
        (751, 774),   # 180° (bot-center)
        (262, 756),   # 225° (bot-left)
        (28, 444),    # 270° (mid-left)
        (262, 130),   # 315° (top-left)
    ]

    for r_px, col in ((140, (30, 41, 59)), (210, (24, 34, 52))):
        d.ellipse([cx - r_px, cy - r_px, cx + r_px, cy - r_px + r_px * 2], outline=col, width=3)
    for i in range(min(8, len(sectors))):
        x, y = positions[i]
        d.line([(cx, cy), (x + card_w // 2, y + card_h // 2)], fill=(38, 55, 84), width=3)

    # Center opaque badge over spokes
    d.ellipse([cx - 64, cy - 64, cx + 64, cy + 64], fill=(12, 19, 36), outline=(255, 230, 0), width=4)
    f_deg = _font(30)
    f_rv = _font(19)
    bd = d.textbbox((0, 0), "360°", font=f_deg)
    br = d.textbbox((0, 0), "ROVER", font=f_rv)
    d.text((cx - (bd[2] - bd[0]) // 2, cy - 28), "360°", font=f_deg, fill=(255, 230, 0))
    d.text((cx - (br[2] - br[0]) // 2, cy + 10), "ROVER", font=f_rv, fill=(226, 232, 240))

    for i, sec in enumerate(sectors[:8]):
        x, y = positions[i]
        d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=16, fill=(15, 23, 42), outline=(56, 189, 248), width=2)
        fp = pathlib.Path(sec["frame_path"])
        if fp.exists():
            im = _cover(Image.open(fp), card_w - 16, 152)
            canvas.paste(im, (x + 8, y + 36))
        deg = sec.get("approx_deg", i * 45)
        sonar = sec.get("sonar_cm")
        s_txt = f"{sonar:.0f} cm" if isinstance(sonar, (int, float)) else "—"
        d.text((x + 12, y + 8), f"S{i+1} · {deg}°  |  Sonar: {s_txt}  |  {sec.get('latency_ms', 0)/1000:.1f}s", font=_font(18), fill=(255, 230, 0))
        vis = sec.get("vision") or {}
        objs = ", ".join(str(o) for o in (vis.get("objects") or [])[:4]) or "none listed"
        txts = ", ".join(str(t) for t in (vis.get("text_read") or [])[:3])
        haz = ", ".join(str(h) for h in (vis.get("floor_hazards") or [])[:2])
        d.text((x + 12, y + 196), _ellipsize(f"Obj: {objs}", 46), font=_font(16), fill=(241, 245, 249))
        if txts:
            d.text((x + 12, y + 220), _ellipsize(f"Text: {txts}", 44), font=_font(16), fill=(56, 189, 248))
        else:
            d.text((x + 12, y + 220), _ellipsize(f"Doors: {str(vis.get('doors_windows') or '—')}", 46), font=_font(15, bold=False), fill=(148, 163, 184))
        if haz:
            d.text((x + 12, y + 244), _ellipsize(f"Hazard: {haz}", 44), font=_font(16), fill=(251, 113, 133))
        else:
            d.text((x + 12, y + 244), _ellipsize(str(vis.get("summary") or ""), 48), font=_font(15, bold=False), fill=(203, 213, 225))
    canvas.save(out_path, format="PNG")
    print(f"Saved radar map: {out_path}")


def run_audit(rover: str, hub: str, out_dir: pathlib.Path) -> int:
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    print(f"=== 360° Offline Visual Room Audit ({hub}) ===")
    try:
        init_sonar = _read_sonar(rover)
        print(f"Initial sonar: {init_sonar} cm")
        if isinstance(init_sonar, (int, float)) and init_sonar < 30:
            print("Backing up slightly for 360° turn clearance...")
            _cmd(rover, "backward", speed=130, duration_ms=250)
            time.sleep(0.7)

        sys_p = (
            "You are an offline home-room visual auditor riding on a small floor rover. "
            "Respond ONLY with valid JSON: "
            '{"objects": ["short noun", ...], "text_read": ["exact printed words", ...], '
            '"doors_windows": "brief status", "floor_hazards": ["hazard or empty"], '
            '"summary": "one concise sentence"}'
        )
        sectors: list[dict[str, Any]] = []
        for idx in range(8):
            if idx > 0:
                _cmd(rover, "right", speed=130, duration_ms=340)
            time.sleep(0.85)
            raw = _get_bytes(f"{rover}/api/frame.jpg", timeout=8.0)
            sonar = _read_sonar(rover)
            fp = frames_dir / f"sector_{idx + 1:02d}.jpg"
            fp.write_bytes(raw)
            jpg = _prep_jpeg(raw, max_w=640, draw_lanes=False)
            user_p = f"Sector {idx+1}/8 (~{idx*45} deg). Front sonar: {sonar} cm. List visible objects, exact readable text/labels on boxes, door/window blind status, and any floor hazards (wires, shoes, boxes)."
            try:
                vis, ms, raw_txt = _ask_hub_vision(hub, jpg, sys_p, user_p, max_tokens=220)
            except Exception as exc:
                vis, ms, raw_txt = {"error": str(exc)}, 0, ""
            sec = {
                "sector": idx + 1,
                "approx_deg": idx * 45,
                "ts": round(time.time(), 3),
                "sonar_cm": sonar,
                "latency_ms": ms,
                "frame_path": str(fp),
                "vision": vis,
                "raw_text": raw_txt[:300],
            }
            sectors.append(sec)
            print(f"  S{idx+1} ({idx*45:3d}°) | sonar={sonar} cm | {ms} ms | objs={vis.get('objects')} | text={vis.get('text_read')}")
        (out_dir / "audit_log.json").write_text(json.dumps({"hub": hub, "sectors": sectors}, indent=2) + "\n", encoding="utf-8")
        _render_radar(sectors, out_dir / "room_audit_radar.png")
        return 0
    finally:
        try:
            _post_json(f"{rover}/api/estop", {}, timeout=5.0)
        except Exception:
            pass


def run_hunt(rover: str, hub: str, target: str, max_steps: int, prep_back: bool, out_dir: pathlib.Path, pull_out_ms: int = 0) -> int:
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "mission_log.jsonl"
    print(f"=== Zero-Shot Semantic Hunt: '{target}' (max {max_steps} steps) ===")
    found = False
    miss_streak = 0
    last_seen_dir = "right"
    was_locked = False
    last_bbox_x = 50.0
    steps_taken = 0
    t_start = time.time()
    try:
        if pull_out_ms > 0:
            s0 = _read_sonar(rover)
            if s0 is None or s0 > 45.0:
                print(f"Pulling into open arena ({pull_out_ms}ms, sonar={s0} cm)...")
                _cmd(rover, "forward", speed=130, duration_ms=min(800, pull_out_ms))
                time.sleep(0.6)
        if prep_back:
            print("Prep move: backing up and rotating away from prior target...")
            _cmd(rover, "backward", speed=130, duration_ms=350)
            time.sleep(0.5)
            _cmd(rover, "right", speed=130, duration_ms=420)
            time.sleep(0.7)

        sys_p = (
            "You are the vision brain guiding a small floor rover to find a specific target object. "
            "The photo has yellow vertical lines splitting LEFT, CENTER, and RIGHT thirds. "
            "Respond ONLY with valid JSON: "
            '{"visible": true/false, "zone": "left"|"center"|"right"|"none", '
            '"bbox_x_pct": 0-100, "bbox_y_pct": 0-100, "width_pct": 0-100, '
            '"distance": "far"|"medium"|"close"|"arrived"|"none", "confidence": 0.0-1.0, '
            '"evidence": "short visual proof incl. color/text read", "obstacle_blocking_center": true/false}'
        )
        with log_path.open("w", encoding="utf-8") as lf:
            for step in range(1, max_steps + 1):
                steps_taken = step
                time.sleep(0.8)
                raw = _get_bytes(f"{rover}/api/frame.jpg", timeout=8.0)
                sonar = _read_sonar(rover)
                fp = frames_dir / f"step_{step:02d}.jpg"
                fp.write_bytes(raw)
                jpg = _prep_jpeg(raw, max_w=640, draw_lanes=True)
                user_p = (
                    f"Target to find: {target}. Front ultrasonic distance: {sonar} cm. "
                    "When the target is far away (small width < 20%), match it by its distinct color, shape, and height even if small text is not readable yet, "
                    "while strictly rejecting different-colored or differently-labeled decoy boxes. "
                    "Only set distance='arrived' once the target is genuinely close up in front of the rover."
                )
                try:
                    vis, ms, raw_txt = _ask_hub_vision(hub, jpg, sys_p, user_p, max_tokens=180)
                except Exception as exc:
                    vis, ms, raw_txt = {"visible": False, "zone": "none", "error": str(exc)}, 0, ""

                visible = bool(vis.get("visible"))
                zone = str(vis.get("zone") or "none").strip().lower()
                dist = str(vis.get("distance") or "none").strip().lower()
                conf = float(vis.get("confidence") or 0.0)
                bbox_x = float(vis.get("bbox_x_pct") or 50.0)
                width_pct = float(vis.get("width_pct") or 0.0)
                ev = str(vis.get("evidence") or "")

                arrived = visible and conf >= 0.55 and (
                    dist == "arrived"
                    or width_pct >= 40.0
                    or (dist == "close" and isinstance(sonar, (int, float)) and sonar <= 52.0)
                    or (isinstance(sonar, (int, float)) and sonar <= 32.0 and zone == "center")
                )

                cmd_info: dict[str, Any]
                if arrived:
                    _post_json(f"{rover}/api/estop", {}, timeout=5.0)
                    (out_dir / "confirmation.jpg").write_bytes(raw)
                    cmd_info = {"action": "stop_arrived"}
                    found = True
                elif visible and conf >= 0.45:
                    miss_streak = 0
                    was_locked = True
                    last_bbox_x = bbox_x
                    if zone == "left" or bbox_x < 35.0:
                        last_seen_dir = "left"
                        dur = 190 if bbox_x < 24.0 else 140
                        _cmd(rover, "left", speed=130, duration_ms=dur)
                        cmd_info = {"action": "left", "duration_ms": dur}
                    elif zone == "right" or bbox_x > 65.0:
                        last_seen_dir = "right"
                        dur = 190 if bbox_x > 76.0 else 140
                        _cmd(rover, "right", speed=130, duration_ms=dur)
                        cmd_info = {"action": "right", "duration_ms": dur}
                    else:
                        if isinstance(sonar, (int, float)) and sonar <= 30.0:
                            _cmd(rover, "backward", speed=130, duration_ms=260)
                            time.sleep(0.35)
                            _cmd(rover, "right", speed=130, duration_ms=280)
                            time.sleep(0.35)
                            _cmd(rover, "forward", speed=130, duration_ms=320)
                            cmd_info = {"action": "avoid_around_obstacle"}
                        else:
                            if width_pct < 16.0 and (sonar is None or sonar > 80.0):
                                dur = 750
                            elif dist == "far" or width_pct < 24.0:
                                dur = 520
                            elif dist == "medium":
                                dur = 360
                            else:
                                dur = 220
                            _cmd(rover, "forward", speed=130, duration_ms=dur)
                            cmd_info = {"action": "forward", "duration_ms": dur}
                else:
                    miss_streak += 1
                    if vis.get("error"):
                        cmd_info = {"action": "hold_on_error"}
                    elif isinstance(sonar, (int, float)) and sonar <= 18.0:
                        was_locked = False
                        _cmd(rover, "backward", speed=130, duration_ms=320)
                        time.sleep(0.35)
                        _cmd(rover, last_seen_dir, speed=130, duration_ms=280)
                        cmd_info = {"action": f"clear_wall_{last_seen_dir}", "duration_ms": 320}
                    elif was_locked and miss_streak == 1 and (sonar is None or sonar > 45.0):
                        # 1-step anti-flicker lock persistence: gentle nudge instead of full spin
                        nudge_dir = "left" if last_bbox_x < 50.0 else "right"
                        _cmd(rover, nudge_dir, speed=130, duration_ms=140)
                        cmd_info = {"action": f"reacquire_{nudge_dir}", "duration_ms": 140}
                    elif miss_streak >= 8 and (sonar is None or sonar > 45.0):
                        was_locked = False
                        _cmd(rover, "forward", speed=130, duration_ms=450)
                        cmd_info = {"action": "shift_vantage_forward", "duration_ms": 450}
                        miss_streak = 0
                    else:
                        was_locked = False
                        scan_act = "left" if (miss_streak == 1 and last_seen_dir == "left") else "right"
                        _cmd(rover, scan_act, speed=130, duration_ms=300)
                        cmd_info = {"action": f"scan_{scan_act}", "duration_ms": 300}

                row = {
                    "step": step,
                    "ts": round(time.time(), 3),
                    "elapsed_sec": round(time.time() - t_start, 2),
                    "sonar_cm": sonar,
                    "latency_ms": ms,
                    "frame": fp.name,
                    "vision": vis,
                    "cmd": cmd_info,
                    "arrived": arrived,
                    "raw_text": raw_txt[:220],
                }
                lf.write(json.dumps(row) + "\n")
                lf.flush()
                print(
                    f"  step {step:2d}/{max_steps} | vis={visible} z={zone} x={bbox_x:.0f}% w={width_pct:.0f}% d={dist} c={conf:.2f} "
                    f"| sonar={sonar} cm | {ms} ms -> {cmd_info['action']} | {ev[:75]}"
                )
                if found:
                    print(f"SUCCESS: Found '{target}' in {step} steps ({time.time()-t_start:.1f}s)!")
                    break
        result = {
            "target": target,
            "found": found,
            "steps": steps_taken,
            "elapsed_sec": round(time.time() - t_start, 2),
            "confirmation": str(out_dir / "confirmation.jpg") if found else "",
        }
        (out_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return 0 if found else 1
    finally:
        try:
            _post_json(f"{rover}/api/estop", {}, timeout=5.0)
        except Exception:
            pass


def main() -> None:
    ap = argparse.ArgumentParser(description="Zero-Shot Semantic Room Audit & Target Hunt")
    ap.add_argument("--mode", required=True, choices=["audit", "hunt"])
    ap.add_argument("--rover", default="http://127.0.0.1:8772")
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--target", default="green cardboard box labeled Limes")
    ap.add_argument("--max-steps", type=int, default=18)
    ap.add_argument("--prep-back", action="store_true")
    ap.add_argument("--pull-out-ms", type=int, default=0, help="Initial forward move into open floor (ms)")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()

    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.mode == "audit":
        sys.exit(run_audit(args.rover.rstrip("/"), args.hub.rstrip("/"), out_dir))
    sys.exit(run_hunt(args.rover.rstrip("/"), args.hub.rstrip("/"), args.target, args.max_steps, args.prep_back, out_dir, args.pull_out_ms))


if __name__ == "__main__":
    main()
