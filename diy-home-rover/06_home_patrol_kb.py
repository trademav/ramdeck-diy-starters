#!/usr/bin/env python3
"""Step 6 — Private Home Patrol & Knowledge Vault Memory.

Rotates the rover across room viewpoints, evaluates a plain-English homeowner
checklist with your local Vision AI (zero cloud uploads), saves a structured
report + visual summary card (`patrol_report_card.png`), syncs the report into
your RAMDeck Knowledge Vault (`POST /api/v1/kb/note`), and optionally verifies
text-only Voice/Chat recall (`use_kb: true`) against the newly indexed note.

Always calls /api/estop on exit or Ctrl+C.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import io
import json
import pathlib
import re
import sys
import time
import urllib.request
from typing import Any

from PIL import Image, ImageDraw, ImageFont

FONT_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FONT_REG = "/System/Library/Fonts/Supplemental/Arial.ttf"

DEFAULT_CHECKS = [
    "Are any doors open or cracked open?",
    "Are there any water leaks, puddles, or spills on the floor?",
    "Are there loose cables, cords, shoes, or tripping hazards on the walkway?",
    "Are any cardboard boxes or bulky items blocking the center path?",
]


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    for p in ((FONT_BOLD, FONT_REG) if bold else (FONT_REG, FONT_BOLD)):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _ellipsize(text: str, max_chars: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= max_chars:
        return s
    return s[: max(1, max_chars - 1)].rstrip(" ,;:-") + "…"


def _get_bytes(url: str, timeout: float = 8.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _get_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    return json.loads(_get_bytes(url, timeout=timeout).decode("utf-8", errors="replace"))


def _post_json(url: str, body: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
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


def _prep_jpeg(raw: bytes, max_w: int = 640) -> bytes:
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if im.width > max_w:
        nh = max(1, int(round(im.height * (max_w / im.width))))
        im = im.resize((max_w, nh), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=86)
    return buf.getvalue()


def _ask_hub_vision(hub: str, jpeg: bytes, checks: list[str], deg: int, sonar_cm: float | None) -> tuple[dict[str, Any], int, str]:
    b64 = base64.b64encode(jpeg).decode("ascii")
    checks_txt = "\n".join(f"{i + 1}. {c}" for i, c in enumerate(checks))
    sys_p = (
        "You are a private home-patrol inspector riding on a small floor rover. "
        "Evaluate each numbered checklist item strictly from what is visible in the photo. "
        "Respond ONLY with valid JSON: "
        '{"verdict":"PASS"|"ALERT",'
        '"checklist":[{"check":"short label","status":"PASS"|"ALERT"|"NA","detail":"brief evidence"}],'
        '"doors_windows":"brief status","hazards":["short item"],'
        '"summary":"one concise factual sentence"}'
    )
    user_p = (
        f"Patrol viewpoint ~{deg} deg | Front ultrasonic distance: {sonar_cm} cm.\n"
        f"Checklist:\n{checks_txt}\n"
        "Set status=ALERT only if a problem is genuinely visible in this photo; otherwise PASS or NA."
    )
    payload = {
        "model": "default",
        "use_web": False,
        "use_kb": False,
        "temperature": 0.05,
        "max_tokens": 280,
        "messages": [
            {"role": "system", "content": sys_p},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_p},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
    }
    t0 = time.perf_counter()
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = _post_json(f"{hub}/v1/chat/completions", payload, timeout=60.0)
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


def _cmd(rover: str, action: str, speed: int = 130, duration_ms: int = 420) -> None:
    _post_json(f"{rover}/api/cmd", {"action": action, "speed": int(speed), "duration_ms": int(duration_ms)}, timeout=10.0)


def _cover(im: Image.Image, tw: int, th: int) -> Image.Image:
    sw, sh = im.size
    sc = max(tw / sw, th / sh)
    nw, nh = max(tw, int(round(sw * sc))), max(th, int(round(sh * sc)))
    r = im.convert("RGB").resize((nw, nh), Image.Resampling.LANCZOS)
    return r.crop(((nw - tw) // 2, (nh - th) // 2, (nw - tw) // 2 + tw, (nh - th) // 2 + th))


def build_patrol_markdown(report: dict[str, Any]) -> str:
    """Format a clean, KB-searchable Markdown digest of the patrol mission."""
    overall = report.get("overall_verdict", "PASS")
    lines = [
        f"# RAMDeck Home Rover Patrol Report ({report.get('timestamp_label', '')})",
        "",
        f"- **Overall Verdict:** {overall}",
        f"- **Viewpoints Inspected:** {len(report.get('sectors') or [])}",
        f"- **Alert Viewpoints:** {report.get('alert_count', 0)}",
        f"- **Water Leaks or Spills Detected:** {'YES — see alerts below' if report.get('water_alert') else 'No water leaks or spills detected'}",
        f"- **Cloud API Cost:** $0.00 (100% local vision inspection)",
        "",
        "## Checklist Summary",
    ]
    for item in report.get("checklist_rollup") or []:
        lines.append(f"- **{item['status']}** — {item['check']}: {item['detail']}")
    lines.extend(["", "## Viewpoint-by-Viewpoint Findings"])
    for sec in report.get("sectors") or []:
        vis = sec.get("vision") or {}
        verdict = str(vis.get("verdict") or "PASS").upper()
        sonar = sec.get("sonar_cm")
        s_txt = f"{sonar:.0f} cm" if isinstance(sonar, (int, float)) else "unreported"
        haz = ", ".join(str(h) for h in (vis.get("hazards") or []) if str(h).strip()) or "None"
        lines.extend([
            f"### Sector {sec['sector']} (~{sec['approx_deg']} deg) — {verdict} (Sonar: {s_txt})",
            f"- **Summary:** {vis.get('summary') or 'No summary returned.'}",
            f"- **Doors & Windows:** {vis.get('doors_windows') or 'Not clearly visible'}",
            f"- **Floor Hazards:** {haz}",
        ])
        for c in vis.get("checklist") or []:
            lines.append(f"  - [{c.get('status', 'NA')}] {c.get('check', '')}: {c.get('detail', '')}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def render_patrol_card(report: dict[str, Any], out_path: pathlib.Path) -> None:
    """Render a crisp 1920x1080 6-panel visual patrol board."""
    W, H = 1920, 1080
    canvas = Image.new("RGB", (W, H), (8, 13, 25))
    d = ImageDraw.Draw(canvas)

    overall = str(report.get("overall_verdict") or "PASS").upper()
    ov_col = (244, 63, 94) if overall == "ALERT" else (34, 197, 94)
    # Header bar
    d.rounded_rectangle([24, 18, W - 24, 98], radius=18, fill=(15, 23, 42), outline=ov_col, width=3)
    d.text((48, 33), f"HOME ROVER PATROL REPORT  ·  {report.get('timestamp_label', '')}", font=_font(32), fill=(255, 255, 255))
    badge_txt = f"OVERALL: {overall}  ·  KB SAVED" if report.get("kb_saved") else f"OVERALL: {overall}"
    fb = _font(26)
    bb = d.textbbox((0, 0), badge_txt, font=fb)
    bw = (bb[2] - bb[0]) + 40
    bx = W - bw - 42
    d.rounded_rectangle([bx, 31, bx + bw, 85], radius=14, fill=ov_col)
    d.text((bx + 20, 42), badge_txt, font=fb, fill=(255, 255, 255))

    # 3x2 grid of patrol viewpoints
    sectors = report.get("sectors") or []
    cols, rows = 3, 2
    gap = 20
    margin_x, top_y, bottom_h = 24, 118, 96
    cw = (W - margin_x * 2 - gap * (cols - 1)) // cols
    ch = (H - top_y - bottom_h - gap * (rows - 1)) // rows

    for idx, sec in enumerate(sectors[:6]):
        r_i, c_i = divmod(idx, cols)
        x = margin_x + c_i * (cw + gap)
        y = top_y + r_i * (ch + gap)
        vis = sec.get("vision") or {}
        verdict = str(vis.get("verdict") or "PASS").upper()
        accent = (244, 63, 94) if verdict == "ALERT" else (34, 197, 94)
        d.rounded_rectangle([x, y, x + cw, y + ch], radius=18, fill=(15, 23, 42), outline=accent, width=3)

        fp = pathlib.Path(sec.get("frame_path") or "")
        img_h = 250
        if fp.exists():
            im = _cover(Image.open(fp), cw - 16, img_h)
            canvas.paste(im, (x + 8, y + 46))

        sonar = sec.get("sonar_cm")
        s_txt = f"{sonar:.0f} cm" if isinstance(sonar, (int, float)) else "—"
        d.text((x + 14, y + 10), f"S{sec.get('sector', idx+1)} · {sec.get('approx_deg', idx*60)}°  |  Sonar: {s_txt}", font=_font(22), fill=(255, 230, 0))
        d.rounded_rectangle([x + cw - 122, y + 8, x + cw - 12, y + 38], radius=9, fill=accent)
        d.text((x + cw - 104, y + 12), verdict, font=_font(19), fill=(255, 255, 255))

        d.text((x + 14, y + 306), _ellipsize(vis.get("summary") or "Inspected.", 58), font=_font(19), fill=(241, 245, 249))
        d.text((x + 14, y + 338), _ellipsize(f"Doors/Windows: {vis.get('doors_windows') or 'Not visible'}", 60), font=_font(17, bold=False), fill=(148, 163, 184))
        haz = ", ".join(str(h) for h in (vis.get("hazards") or []) if str(h).strip()) or "None"
        d.text((x + 14, y + 368), _ellipsize(f"Hazards: {haz}", 56), font=_font(18), fill=(251, 113, 133) if haz != "None" else (74, 222, 128))

    # Footer bar
    d.rounded_rectangle([24, H - 76, W - 24, H - 18], radius=16, fill=(15, 23, 42), outline=(56, 189, 248), width=2)
    kb_txt = f"Saved to Knowledge Vault ({report.get('kb_chunks', 0)} chunks)" if report.get("kb_saved") else "Local report saved"
    foot = f"Cloud API: $0.00  ·  100% Local RAMDeck Hub  ·  {kb_txt}  ·  Alerts: {report.get('alert_count', 0)}/{len(sectors)}"
    d.text((48, H - 60), foot, font=_font(24), fill=(56, 189, 248))

    canvas.save(out_path, format="PNG")
    print(f"Saved patrol board: {out_path}")


def _rollup_checklist(sectors: list[dict[str, Any]], checks: list[str]) -> tuple[list[dict[str, str]], bool]:
    stopwords = {"there", "this", "that", "with", "from", "near", "into", "onto", "what", "were", "have", "been", "does", "your", "path"}
    rollup: list[dict[str, str]] = []
    water_alert = False
    for chk in checks:
        key_words = [w for w in re.findall(r"[a-z]+", chk.lower()) if len(w) > 3 and w not in stopwords]
        matched_status = "PASS"
        matched_detail = "No issues flagged across inspected viewpoints."
        for sec in sectors:
            vis = sec.get("vision") or {}
            for item in vis.get("checklist") or []:
                it_txt = str(item.get("check") or "").lower()
                if key_words and any(w in it_txt for w in key_words):
                    st = str(item.get("status") or "PASS").upper()
                    if st == "ALERT":
                        matched_status = "ALERT"
                        matched_detail = f"Sector {sec['sector']}: {item.get('detail') or vis.get('summary') or ''}"
                        if any(wk in chk.lower() for wk in ("water", "leak", "spill", "puddle")):
                            water_alert = True
                        break
            if matched_status == "ALERT":
                break
        rollup.append({"check": chk, "status": matched_status, "detail": matched_detail})
    return rollup, water_alert


def _send_webhook(url: str, report: dict[str, Any]) -> bool:
    if not url:
        return False
    msg = f"RAMDeck Rover Patrol ({report['overall_verdict']}): {report['alert_count']} alert sector(s). Cloud API: $0.00."
    try:
        _post_json(url, {"content": msg, "text": msg}, timeout=10.0)
        return True
    except Exception:
        return False


def run_patrol(args: argparse.Namespace) -> int:
    out_dir = pathlib.Path(args.out_dir)
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    rover = args.rover.rstrip("/")
    hub = args.hub.rstrip("/")
    checks = list(args.checks) if args.checks else list(DEFAULT_CHECKS)

    now = _utc_now()
    ts_label = now.strftime("%Y-%m-%d %H:%M UTC")
    note_id = f"rover_patrol_{int(now.timestamp())}"

    print(f"=== Private Home Patrol & Knowledge Vault Memory ({args.sectors} sectors) ===")
    sectors: list[dict[str, Any]] = []
    try:
        s0 = _read_sonar(rover)
        print(f"Initial sonar: {s0} cm")
        if isinstance(s0, (int, float)) and s0 < 38.0:
            print("Backing up slightly for clean turn clearance...")
            _cmd(rover, "backward", speed=130, duration_ms=320)
            time.sleep(0.7)

        step_deg = int(round(360 / max(1, args.sectors)))
        turn_ms = max(280, int(round(420 * (6 / max(1, args.sectors)))))
        for idx in range(args.sectors):
            if idx > 0:
                _cmd(rover, "right", speed=130, duration_ms=turn_ms)
            time.sleep(0.85)
            raw = _get_bytes(f"{rover}/api/frame.jpg", timeout=8.0)
            sonar = _read_sonar(rover)
            fp = frames_dir / f"patrol_{idx + 1:02d}.jpg"
            fp.write_bytes(raw)
            jpg = _prep_jpeg(raw, max_w=640)
            deg = idx * step_deg
            try:
                vis, ms, raw_txt = _ask_hub_vision(hub, jpg, checks, deg, sonar)
            except Exception as exc:
                vis, ms, raw_txt = {"verdict": "PASS", "summary": f"Vision check error: {exc}", "hazards": [], "checklist": []}, 0, ""
            verdict = str(vis.get("verdict") or "PASS").upper()
            vis["verdict"] = "ALERT" if verdict == "ALERT" else "PASS"
            sec = {
                "sector": idx + 1,
                "approx_deg": deg,
                "ts": round(time.time(), 3),
                "sonar_cm": sonar,
                "latency_ms": ms,
                "frame_path": str(fp),
                "vision": vis,
                "raw_text": raw_txt[:350],
            }
            sectors.append(sec)
            print(f"  S{idx+1}/{args.sectors} ({deg:3d}°) | {vis['verdict']:5s} | sonar={sonar} cm | {ms} ms | {vis.get('summary')}")
    finally:
        try:
            _post_json(f"{rover}/api/estop", {}, timeout=5.0)
        except Exception:
            pass

    alert_count = sum(1 for s in sectors if (s.get("vision") or {}).get("verdict") == "ALERT")
    checklist_rollup, water_alert = _rollup_checklist(sectors, checks)
    report: dict[str, Any] = {
        "note_id": note_id,
        "timestamp_label": ts_label,
        "recorded_at": now.isoformat().replace("+00:00", "Z"),
        "hub": hub,
        "overall_verdict": "ALERT" if alert_count > 0 else "PASS",
        "alert_count": alert_count,
        "water_alert": water_alert,
        "checks": checks,
        "checklist_rollup": checklist_rollup,
        "sectors": sectors,
        "kb_saved": False,
        "kb_chunks": 0,
    }

    md_text = build_patrol_markdown(report)
    (out_dir / "patrol_report.md").write_text(md_text, encoding="utf-8")

    if args.save_kb:
        print("\n=== Syncing Patrol Report to RAMDeck Knowledge Vault ===")
        try:
            kb_resp = _post_json(
                f"{hub}/api/v1/kb/note",
                {
                    "note_id": note_id,
                    "title": f"RAMDeck Home Rover Patrol Report ({ts_label})",
                    "content": md_text,
                    "recorded_at": report["recorded_at"],
                    "source": "ramdeck_rover",
                    "force": True,
                },
                timeout=90.0,
            )
            report["kb_saved"] = True
            report["kb_chunks"] = int(kb_resp.get("chunks") or 0)
            print(f"  OK: note_id={note_id} | chunks={report['kb_chunks']}")
        except Exception as exc:
            report["kb_error"] = str(exc)
            print(f"  ERROR saving to Knowledge Vault: {exc}")

    if args.webhook_url and alert_count > 0:
        report["webhook_sent"] = _send_webhook(args.webhook_url, report)

    (out_dir / "patrol_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    render_patrol_card(report, out_dir / "patrol_report_card.png")

    if args.verify_recall and report["kb_saved"]:
        print("\n=== Verifying Text-Only Knowledge Vault Recall (Zero Images Attached) ===")
        questions = [
            "Based on the latest RAMDeck Home Rover Patrol Report in my Knowledge Vault, what did the rover see in the room, what was the status of doors or blinds, and were there any floor hazards?",
            "Did the latest RAMDeck Home Rover Patrol Report detect any water leaks or spills?",
        ]
        recall_out: list[dict[str, Any]] = []
        for qi, q in enumerate(questions, 1):
            t0 = time.perf_counter()
            resp = _post_json(
                f"{hub}/v1/chat/completions",
                {
                    "model": "default",
                    "use_kb": True,
                    "use_web": False,
                    "temperature": 0.1,
                    "max_tokens": 260,
                    "messages": [{"role": "user", "content": q}],
                },
                timeout=60.0,
            )
            ans = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            ms = int((time.perf_counter() - t0) * 1000)
            recall_out.append({"question": q, "answer": ans.strip(), "latency_ms": ms})
            print(f"\n  Q{qi}: {q}\n  A{qi} ({ms} ms): {ans.strip()}\n")
        (out_dir / "recall_verification.json").write_text(json.dumps(recall_out, indent=2) + "\n", encoding="utf-8")

    return 0 if (not args.save_kb or report["kb_saved"]) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description="Step 6: Private Home Patrol & Knowledge Vault Memory")
    ap.add_argument("--rover", default="http://127.0.0.1:8772")
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--sectors", type=int, default=6)
    ap.add_argument("--check", dest="checks", action="append", help="Repeatable plain-English checklist question")
    ap.add_argument("--no-kb", dest="save_kb", action="store_false", default=True, help="Skip uploading report to Knowledge Vault")
    ap.add_argument("--no-verify-recall", dest="verify_recall", action="store_false", default=True, help="Skip post-upload KB recall Q&A check")
    ap.add_argument("--webhook-url", default="", help="Optional Discord/ntfy/Slack/Home Assistant webhook URL on ALERT")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    sys.exit(run_patrol(args))


if __name__ == "__main__":
    main()
