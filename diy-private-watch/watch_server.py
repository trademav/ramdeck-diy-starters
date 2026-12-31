#!/usr/bin/env python3
"""RAMDeck Vision — Private Home Watch server.

Wall-powered LAN camera monitor using a two-stage pipeline on your Worker Node:
  1. Fast CPU motion gate (160x90 grayscale pixel diff)
  2. Local vision-model semantic rule check for motion frames only
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

try:
    from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
except Exception:
    Image = None  # type: ignore[assignment]
    ImageChops = None  # type: ignore[assignment]
    ImageFilter = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    ImageStat = None  # type: ignore[assignment]

MAX_EVENTS = 200
MAX_CLIP_BYTES = 64_000_000
DEFAULT_MOTION_THRESHOLD = 8.0
DEFAULT_AUDIO_THRESHOLD_DB = -28.0
DEFAULT_INTERVAL_SEC = 5
DEFAULT_COOLDOWN_SEC = 30
DEFAULT_RULES = ["Person at door", "Package delivered", "Vehicle in driveway"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _detect_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


_URL_CREDENTIAL_RE = re.compile(r"((?:rtsp|rtsps|http|https)://[^/\s:@]*):[^/\s@]*@", re.IGNORECASE)


def mask_url_credentials(raw_url: str) -> str:
    text = str(raw_url or "")
    if "@" not in text:
        return text
    try:
        parsed = urllib.parse.urlsplit(text)
    except Exception:
        return scrub_credentials_in_text(text)
    if parsed.scheme.lower() not in {"rtsp", "rtsps", "http", "https"} or "@" not in parsed.netloc:
        return text
    userinfo, hostport = parsed.netloc.rsplit("@", 1)
    if ":" in userinfo:
        user = userinfo.split(":", 1)[0]
        masked_netloc = f"{user}:***@{hostport}" if user else f"***@{hostport}"
    else:
        masked_netloc = f"***@{hostport}"
    return urllib.parse.urlunsplit((parsed.scheme, masked_netloc, parsed.path, parsed.query, parsed.fragment))


def scrub_credentials_in_text(text: str) -> str:
    cleaned = _URL_CREDENTIAL_RE.sub(r"\1:***@", str(text or ""))
    cleaned = re.sub(r"(/(?:api/)?webhooks/\d+)/[^/\s?#]+", r"\1/***", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(hooks\.slack\.com/services)/[^\s?#]+", r"\1/***", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(api\.telegram\.org/bot)[^/\s?#]+", r"\1***", cleaned, flags=re.IGNORECASE)
    return cleaned


def mask_webhook_url(raw_url: str) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    masked = mask_url_credentials(text)
    masked = re.sub(r"(/(?:api/)?webhooks/\d+)/[^/\s?#]+", r"\1/***", masked, flags=re.IGNORECASE)
    masked = re.sub(r"(hooks\.slack\.com/services)/[^\s?#]+", r"\1/***", masked, flags=re.IGNORECASE)
    masked = re.sub(r"(api\.telegram\.org/bot)[^/\s?#]+", r"\1***", masked, flags=re.IGNORECASE)
    return masked


def detect_webhook_target(url: str) -> str:
    low = str(url or "").strip().lower()
    if "discord.com/api/webhooks/" in low or "discordapp.com/api/webhooks/" in low:
        return "discord"
    if "hooks.slack.com/services/" in low:
        return "slack"
    if "api.telegram.org/bot" in low:
        return "telegram"
    parsed = urllib.parse.urlsplit(low)
    host = parsed.netloc.split(":", 1)[0]
    if host == "ntfy.sh" or host.startswith("ntfy.") or "/ntfy/" in parsed.path:
        return "ntfy"
    return "generic"


def _encode_multipart(fields: dict[str, str], file_field: str | None = None, filename: str = "alert.jpg", file_bytes: bytes | None = None, file_ctype: str = "image/jpeg") -> tuple[bytes, str]:
    boundary = f"----RAMDeckWatch{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(val.encode("utf-8"))
        chunks.append(b"\r\n")
    if file_field and file_bytes:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8"))
        chunks.append(f"Content-Type: {file_ctype}\r\n\r\n".encode("ascii"))
        chunks.append(file_bytes)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def send_webhook_notification(
    url: str,
    event: dict[str, Any],
    thumb_bytes: bytes | None = None,
    timeout: float = 8.0,
) -> tuple[bool, int, str]:
    clean_url = str(url or "").strip()
    if not clean_url or not clean_url.lower().startswith(("http://", "https://")):
        return False, 0, "Webhook URL must start with http:// or https://."
    target = detect_webhook_target(clean_url)
    cam_name = str(event.get("camera_name") or "Camera")
    summary = str(event.get("summary") or "Watch alert triggered.")
    rules_list = [str(r) for r in (event.get("matched_rules") or []) if r]
    rules_str = ", ".join(rules_list)
    ts = str(event.get("created_at") or _utc_now_iso())

    if target == "discord":
        embed: dict[str, Any] = {
            "title": f"RAMDeck Watch · {cam_name}",
            "description": summary,
            "color": 0xE11D48 if str(event.get("severity")) == "alert" else 0x10B981,
            "timestamp": ts,
        }
        if rules_str:
            embed["fields"] = [{"name": "Matched Rules", "value": rules_str, "inline": False}]
        if thumb_bytes:
            embed["image"] = {"url": "attachment://alert.jpg"}
            body, ctype = _encode_multipart(
                {"payload_json": json.dumps({"embeds": [embed], "allowed_mentions": {"parse": []}})},
                file_field="files[0]",
                filename="alert.jpg",
                file_bytes=thumb_bytes,
            )
        else:
            body = json.dumps({"embeds": [embed], "allowed_mentions": {"parse": []}}).encode("utf-8")
            ctype = "application/json"
        req_url = clean_url
        headers = {"Content-Type": ctype, "User-Agent": "RAMDeck-Private-Watch/1.0"}
    elif target == "ntfy":
        lines = [summary]
        if rules_str:
            lines.append(f"Rules: {rules_str}")
        body = "\n".join(lines).encode("utf-8")
        req_url = clean_url
        headers = {
            "Content-Type": "text/plain; charset=utf-8",
            "Title": f"RAMDeck Watch - {cam_name}"[:120],
            "Priority": "high" if str(event.get("severity")) == "alert" else "default",
            "Tags": "camera,rotating_light" if str(event.get("severity")) == "alert" else "camera",
        }
    elif target == "slack":
        text = f"*RAMDeck Watch — {cam_name}*\n{summary}"
        if rules_str:
            text += f"\nRules: {rules_str}"
        body = json.dumps({"text": text}).encode("utf-8")
        req_url = clean_url
        headers = {"Content-Type": "application/json"}
    elif target == "telegram":
        parsed = urllib.parse.urlsplit(clean_url)
        qs = urllib.parse.parse_qs(parsed.query)
        chat_id = (qs.get("chat_id") or [""])[0]
        base_tg = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        if "/sendMessage" not in parsed.path:
            base_tg = base_tg.rstrip("/") + "/sendMessage"
        payload_tg: dict[str, Any] = {"text": f"RAMDeck Watch — {cam_name}\n{summary}" + (f"\nRules: {rules_str}" if rules_str else "")}
        if chat_id:
            payload_tg["chat_id"] = chat_id
        body = json.dumps(payload_tg).encode("utf-8")
        req_url = base_tg
        headers = {"Content-Type": "application/json"}
    else:
        body = json.dumps({"source": "ramdeck_watch", "event": event}).encode("utf-8")
        req_url = clean_url
        headers = {"Content-Type": "application/json"}

    req = urllib.request.Request(req_url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200))
            return 200 <= code < 300, code, f"Sent via {target} (HTTP {code})."
    except urllib.error.HTTPError as exc:
        return False, int(exc.code), scrub_credentials_in_text(f"{target} returned HTTP {exc.code}.")
    except Exception as exc:
        return False, 0, scrub_credentials_in_text(f"Webhook delivery failed: {exc}")


def sanitize_camera_for_api(cam: dict[str, Any]) -> dict[str, Any]:
    out = dict(cam)
    out["source_url"] = mask_url_credentials(str(cam.get("source_url") or ""))
    out["webhook_url"] = mask_webhook_url(str(cam.get("webhook_url") or ""))
    if out.get("last_error"):
        out["last_error"] = scrub_credentials_in_text(str(out["last_error"]))
    return out


def _http_get_json(url: str, timeout: float = 3.0, headers: dict[str, str] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    timeout: float = 45.0,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _normalize_rules(raw_rules: Any) -> list[str]:
    if isinstance(raw_rules, list):
        items = [str(x or "").strip() for x in raw_rules]
    elif isinstance(raw_rules, str):
        stripped = raw_rules.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                items = [str(x or "").strip() for x in parsed] if isinstance(parsed, list) else []
            except Exception:
                items = [p.strip() for p in stripped.split(",")]
        else:
            items = [p.strip() for p in stripped.split(",")]
    else:
        items = []
    cleaned = [r for r in items if r][:12]
    return cleaned or list(DEFAULT_RULES)


def _normalize_jpeg_bytes(raw_bytes: bytes, max_edge: int = 960, quality: int = 80) -> bytes:
    if Image is None:
        return raw_bytes
    with Image.open(io.BytesIO(raw_bytes)) as img:
        if ImageOps is not None:
            img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_edge:
            scale = max_edge / float(max(w, h))
            img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()


def compute_motion_score(prev_bytes: bytes | None, curr_bytes: bytes) -> float:
    if not curr_bytes:
        return 0.0
    if prev_bytes is None:
        return 255.0
    if Image is None or ImageChops is None or ImageStat is None:
        return 255.0 if prev_bytes != curr_bytes else 0.0
    try:
        with Image.open(io.BytesIO(prev_bytes)) as p_img, Image.open(io.BytesIO(curr_bytes)) as c_img:
            p_gray = p_img.convert("L").resize((160, 90), Image.BILINEAR)
            c_gray = c_img.convert("L").resize((160, 90), Image.BILINEAR)
            if ImageFilter is not None:
                p_gray = p_gray.filter(ImageFilter.BoxBlur(1))
                c_gray = c_gray.filter(ImageFilter.BoxBlur(1))
            diff = ImageChops.difference(p_gray, c_gray)
            global_mean = float(ImageStat.Stat(diff).mean[0])
            tile_w, tile_h = 20, 18  # 8x5 grid over 160x90
            tile_means: list[float] = []
            for gy in range(5):
                y0 = gy * tile_h
                for gx in range(8):
                    x0 = gx * tile_w
                    tile = diff.crop((x0, y0, x0 + tile_w, y0 + tile_h))
                    tile_means.append(float(ImageStat.Stat(tile).mean[0]))
            tile_means.sort(reverse=True)
            # 2nd-busiest tile ignores a single ticking OSD timestamp while catching
            # localized cars/people/packages before they get diluted across dark backgrounds.
            localized = tile_means[1] if len(tile_means) >= 2 else (tile_means[0] if tile_means else 0.0)
            return round(max(global_mean, localized), 2)
    except Exception:
        return 255.0


def compute_pcm_dbfs(pcm_bytes: bytes, sample_rate: int = 16000, window_sec: float = 0.5) -> float | None:
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 2:
        return None
    count = usable // 2
    samples = struct.unpack(f"<{count}h", pcm_bytes[:usable])
    win = max(1, int(round(sample_rate * window_sec)))
    if count <= win:
        rms = math.sqrt(sum(s * s for s in samples) / count) / 32768.0
        if rms <= 1e-6:
            return -96.0
        return round(20.0 * math.log10(rms), 1)
    max_rms = 0.0
    for start in range(0, count, win):
        chunk = samples[start:start + win]
        if len(chunk) < max(1, win // 4):
            continue
        rms = math.sqrt(sum(s * s for s in chunk) / len(chunk)) / 32768.0
        if rms > max_rms:
            max_rms = rms
    if max_rms <= 1e-6:
        return -96.0
    return round(20.0 * math.log10(max_rms), 1)


def _resolve_webcam_audio_input(source_url: str) -> list[str] | None:
    if not shutil.which("ffmpeg"):
        return None
    raw_src = str(source_url or "0").strip()
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=6,
                text=True,
                errors="replace",
            )
            listing = (proc.stderr or "") + "\n" + (proc.stdout or "")
            video_devs: list[tuple[str, str]] = []
            audio_devs: list[tuple[str, str]] = []
            section = ""
            for line in listing.splitlines():
                if "AVFoundation video devices" in line:
                    section = "video"
                    continue
                if "AVFoundation audio devices" in line:
                    section = "audio"
                    continue
                m = re.search(r"\[(\d+)\]\s+(.+)$", line)
                if m:
                    entry = (m.group(1), m.group(2).strip())
                    if section == "video":
                        video_devs.append(entry)
                    elif section == "audio":
                        audio_devs.append(entry)
            if not audio_devs:
                return None
            target_name = ""
            for vid_id, vid_name in video_devs:
                if vid_id == raw_src or vid_name.lower() == raw_src.lower():
                    target_name = vid_name.lower()
                    break
            chosen_idx = audio_devs[0][0]
            if target_name:
                for aud_id, aud_name in audio_devs:
                    if aud_name.lower() == target_name or target_name in aud_name.lower() or aud_name.lower() in target_name:
                        chosen_idx = aud_id
                        break
            return ["-f", "avfoundation", "-i", f":{chosen_idx}"]
        except Exception:
            return None
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                ["ffmpeg", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=6,
                text=True,
                errors="replace",
            )
            listing = (proc.stderr or "") + "\n" + (proc.stdout or "")
            audio_names: list[str] = []
            for line in listing.splitlines():
                if "(audio)" in line.lower():
                    m = re.search(r'"([^"]+)"', line)
                    if m:
                        audio_names.append(m.group(1).strip())
            if not audio_names:
                return None
            chosen = audio_names[0]
            low_src = raw_src.lower()
            for name in audio_names:
                if low_src and (low_src in name.lower() or name.lower() in low_src):
                    chosen = name
                    break
            return ["-f", "dshow", "-i", f"audio={chosen}"]
        except Exception:
            return None
    return ["-f", "pulse", "-i", "default"]


def sample_rtsp_audio_db(source_type: str, source_url: str, duration_sec: float = 2.0) -> float | None:
    stype = str(source_type or "").strip().lower()
    if stype not in {"rtsp", "webcam"}:
        return None
    if not shutil.which("ffmpeg"):
        return None
    dur = max(0.5, min(5.0, float(duration_sec or 2.0)))
    if stype == "rtsp":
        input_args = ["-rtsp_transport", "tcp", "-i", str(source_url)]
    else:
        resolved = _resolve_webcam_audio_input(source_url)
        if not resolved:
            return None
        input_args = resolved
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                *input_args,
                "-t", f"{dur:.1f}",
                "-vn", "-ac", "1", "-ar", "16000",
                "-f", "s16le", "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(8, int(dur) + 6),
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        return compute_pcm_dbfs(proc.stdout)
    except Exception:
        return None


def parse_semantic_verdict(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        return {"matched_rules": [], "severity": "info", "summary": "No activity described."}
    candidate = text
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        candidate = fence.group(1).strip()
    else:
        brace = re.search(r"\{[\s\S]*\}", text)
        if brace:
            candidate = brace.group(0).strip()
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            raw_matched = parsed.get("matched_rules") or []
            matched = [str(x).strip() for x in raw_matched if str(x or "").strip()] if isinstance(raw_matched, list) else []
            summary = str(parsed.get("summary") or "").strip() or text[:220]
            severity = "alert" if matched else "info"
            return {
                "matched_rules": matched,
                "severity": severity,
                "summary": summary.replace("**", ""),
            }
    except Exception:
        pass
    return {
        "matched_rules": [],
        "severity": "info",
        "summary": text.replace("**", "")[:260],
    }


def evaluate_frame_rules(
    hub_url: str,
    image_bytes: bytes,
    rules: list[str],
    camera_name: str = "Camera",
) -> dict[str, Any]:
    clean_rules = _normalize_rules(rules)
    norm_jpeg = _normalize_jpeg_bytes(image_bytes, max_edge=896, quality=80)
    data_url = "data:image/jpeg;base64," + base64.b64encode(norm_jpeg).decode("ascii")
    rules_block = "\n".join(f"- {r}" for r in clean_rules)
    sys_prompt = (
        "You are RAMDeck Private Watch running on private home hardware. "
        "Inspect the camera frame strictly against the user's watch rules. "
        "When describing a vehicle, include its color and body type (for example blue sedan, white SUV, dark pickup, USPS mail truck, or UPS/FedEx/Amazon van) whenever clearly visible. "
        "When describing a person, briefly note visible clothing colors, headwear, and any item or package they are carrying. "
        "Respond with JSON only using keys: matched_rules (array of exact matching rule strings), "
        "severity ('alert' if any rule matched else 'info'), and summary (one short plain-English sentence)."
    )
    user_prompt = (
        f"Camera: {camera_name}\n"
        f"Watch rules:\n{rules_block}\n\n"
        "Report only rules clearly visible in this frame."
    )
    t0 = time.monotonic()
    payload = {
        "model": "default",
        "messages": [
            {"role": "system", "content": sys_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        "temperature": 0.1,
        "max_tokens": 220,
        "stream": False,
    }
    resp = _http_post_json(f"{hub_url.rstrip('/')}/v1/chat/completions", payload, timeout=45.0)
    choices = resp.get("choices") or []
    raw_content = ""
    if choices and isinstance(choices[0], dict):
        raw_content = str((choices[0].get("message") or {}).get("content") or "").strip()
    verdict = parse_semantic_verdict(raw_content)
    verdict["latency_ms"] = int(round((time.monotonic() - t0) * 1000))
    return verdict


def _probe_video_duration(path: str) -> float:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if probe.returncode != 0:
        raise ValueError("Could not read video metadata.")
    duration = float((probe.stdout or "").strip())
    if duration <= 0.05:
        raise ValueError("Video clip is too short.")
    return duration


def grab_frame_from_source(source_type: str, source_url: str, clip_cursor: int = 0) -> tuple[bytes, int]:
    stype = (source_type or "snapshot").strip().lower()
    url = (source_url or "").strip()
    if not url:
        raise ValueError("Camera source URL or path is empty.")
    if stype == "rtsp":
        if not url.lower().startswith(("rtsp://", "rtsps://")):
            raise ValueError("RTSP URL must start with rtsp:// or rtsps://.")
        if not shutil.which("ffmpeg"):
            raise ValueError("ffmpeg is required to capture RTSP streams.")
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-rtsp_transport", "tcp",
                "-i", url,
                "-frames:v", "1",
                "-vf", "scale='min(960,iw)':-2",
                "-q:v", "4",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-",
            ],
            capture_output=True,
            timeout=12,
        )
        if res.returncode != 0 or not res.stdout:
            raise ValueError("Could not capture a frame from the RTSP stream.")
        return res.stdout, clip_cursor
    if stype == "snapshot":
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("Snapshot URL must start with http:// or https://.")
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = resp.read(12_000_000)
        if not data:
            raise ValueError("Snapshot endpoint returned empty data.")
        return _normalize_jpeg_bytes(data), clip_cursor
    if stype == "clip":
        if not os.path.isfile(url):
            raise ValueError("Local clip file not found.")
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            raise ValueError("ffmpeg and ffprobe are required for clip playback.")
        duration = _probe_video_duration(url)
        steps = max(4, int(round(duration / 2.0)))
        idx = clip_cursor % steps
        ts = round(duration * (idx + 0.5) / steps, 2)
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-ss", f"{ts:.2f}",
                "-i", url,
                "-frames:v", "1",
                "-vf", "scale='min(960,iw)':-2",
                "-q:v", "4",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-",
            ],
            capture_output=True,
            timeout=15,
        )
        if res.returncode != 0 or not res.stdout:
            raise ValueError("Could not extract a frame from the local clip.")
        return res.stdout, (idx + 1)
    if stype == "webcam":
        if not shutil.which("ffmpeg"):
            raise ValueError("ffmpeg is required to capture USB webcams.")
        if sys.platform == "darwin":
            src_args = ["-f", "avfoundation", "-framerate", "30", "-i", f"{url}:none"]
        elif sys.platform.startswith("win"):
            src_args = ["-f", "dshow", "-i", f"video={url}"]
        else:
            dev = url if url.startswith("/") else f"/dev/video{url}"
            src_args = ["-f", "v4l2", "-i", dev]
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                *src_args,
                "-vf", "select=gte(n\\,10),scale='min(960,iw)':-2",
                "-fps_mode", "vfr",
                "-frames:v", "1",
                "-q:v", "4",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-",
            ],
            capture_output=True,
            timeout=15,
        )
        if res.returncode != 0 or not res.stdout:
            raise ValueError("Could not capture a frame from the selected webcam.")
        return res.stdout, clip_cursor
    raise ValueError(f"Unsupported camera source type: {stype}")


def detect_local_webcams() -> list[dict[str, str]]:
    if not shutil.which("ffmpeg"):
        return []
    devices: list[dict[str, str]] = []
    try:
        if sys.platform == "darwin":
            proc = subprocess.run(
                ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                capture_output=True,
                text=True,
                timeout=6,
            )
            out = (proc.stderr or "") + "\n" + (proc.stdout or "")
            in_video = False
            for line in out.splitlines():
                if "AVFoundation video devices:" in line:
                    in_video = True
                    continue
                if "AVFoundation audio devices:" in line:
                    break
                if in_video:
                    m = re.search(r"\[(\d+)\]\s+(.+)$", line)
                    if m:
                        idx, label = m.group(1).strip(), m.group(2).strip()
                        if "capture screen" in label.lower():
                            continue
                        devices.append({"id": idx, "label": label})
        elif sys.platform.startswith("win"):
            proc = subprocess.run(
                ["ffmpeg", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                capture_output=True,
                text=True,
                timeout=6,
            )
            out = (proc.stderr or "") + "\n" + (proc.stdout or "")
            for line in out.splitlines():
                if "(video)" in line.lower():
                    m = re.search(r'"([^"]+)"', line)
                    if m:
                        label = m.group(1).strip()
                        devices.append({"id": label, "label": label})
        else:
            for p in sorted(Path("/dev").glob("video*")):
                devices.append({"id": str(p), "label": str(p)})
    except Exception:
        return []
    return devices


def extract_clip_frames(video_bytes: bytes, suffix: str = ".mp4", sample_frames: int = 6) -> tuple[float, list[tuple[float, bytes]]]:
    if not video_bytes:
        raise ValueError("Video file is empty.")
    if len(video_bytes) > MAX_CLIP_BYTES:
        raise ValueError("Video exceeds the 64 MB limit.")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise ValueError("ffmpeg and ffprobe are required for clip scanning.")
    safe_suffix = suffix if re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", suffix or "") else ".mp4"
    count = max(4, min(12, int(sample_frames or 6)))
    frames: list[tuple[float, bytes]] = []
    with tempfile.TemporaryDirectory() as td:
        in_path = os.path.join(td, f"clip{safe_suffix}")
        with open(in_path, "wb") as f:
            f.write(video_bytes)
        duration = _probe_video_duration(in_path)
        timestamps = [round(duration * (i + 0.5) / count, 2) for i in range(count)]
        for idx, ts in enumerate(timestamps):
            out_jpg = os.path.join(td, f"f_{idx}.jpg")
            res = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-ss", f"{ts:.2f}",
                    "-i", in_path,
                    "-frames:v", "1",
                    "-vf", "scale='min(960,iw)':-2",
                    "-q:v", "4",
                    out_jpg,
                ],
                capture_output=True,
                timeout=20,
            )
            if res.returncode == 0 and os.path.isfile(out_jpg) and os.path.getsize(out_jpg) > 0:
                with open(out_jpg, "rb") as img_f:
                    frames.append((ts, img_f.read()))
    if not frames:
        raise ValueError("Could not extract frames from this clip.")
    return round(duration, 1), frames


def parse_multipart_form(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    header_bytes = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
    msg = BytesParser(policy=policy.default).parsebytes(header_bytes + body)
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    if not msg.is_multipart():
        return fields, files
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename:
            files[str(name)] = (str(filename), payload)
        else:
            fields[str(name)] = payload.decode("utf-8", errors="replace")
    return fields, files


def record_webcam_clip(device_id: str, dest_path: Path, duration_sec: int = 10, include_audio: bool = False) -> bool:
    dev = str(device_id or "").strip()
    if not dev or not shutil.which("ffmpeg"):
        return False
    dur = str(max(2, int(duration_sec)))
    if sys.platform == "darwin":
        video_only_args = ["-f", "avfoundation", "-framerate", "30", "-i", f"{dev}:none"]
    elif sys.platform.startswith("win"):
        video_only_args = ["-f", "dshow", "-i", f"video={dev}"]
    else:
        vdev = dev if dev.startswith("/") else f"/dev/video{dev}"
        video_only_args = ["-f", "v4l2", "-i", vdev]

    attempts: list[tuple[list[str], list[str]]] = []
    if include_audio:
        resolved = _resolve_webcam_audio_input(dev)
        if resolved:
            if sys.platform == "darwin":
                aud_spec = resolved[-1]
                aud_idx = aud_spec.split(":", 1)[1] if ":" in aud_spec else aud_spec
                if aud_idx:
                    attempts.append((
                        ["-f", "avfoundation", "-framerate", "30", "-i", f"{dev}:{aud_idx}"],
                        ["-c:a", "aac", "-b:a", "96k"],
                    ))
            elif sys.platform.startswith("win"):
                aud_spec = resolved[-1]
                aud_name = aud_spec.split("=", 1)[1] if aud_spec.startswith("audio=") else aud_spec
                if aud_name:
                    attempts.append((
                        ["-f", "dshow", "-i", f"video={dev}:audio={aud_name}"],
                        ["-c:a", "aac", "-b:a", "96k"],
                    ))
            else:
                attempts.append((
                    [*video_only_args, *resolved],
                    ["-c:a", "aac", "-b:a", "96k"],
                ))
    attempts.append((video_only_args, ["-an"]))

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".tmp.mp4")
    for src_args, audio_args in attempts:
        try:
            res = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    *src_args,
                    "-t", dur,
                    *audio_args,
                    "-vf", "scale='min(960,iw)':-2",
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart",
                    str(tmp_path),
                ],
                capture_output=True,
                timeout=max(15, int(duration_sec) + 20),
            )
            if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 1024:
                tmp_path.replace(dest_path)
                return True
        except Exception:
            pass
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
    return False


def record_rtsp_clip(source_url: str, dest_path: Path, duration_sec: int = 10, include_audio: bool = False) -> bool:
    url = str(source_url or "").strip()
    if not url.lower().startswith(("rtsp://", "rtsps://")):
        return False
    if not shutil.which("ffmpeg"):
        return False
    dur = str(max(2, int(duration_sec)))
    attempts: list[list[str]] = []
    if include_audio:
        attempts.append(["-c:v", "copy", "-c:a", "aac", "-b:a", "96k"])
    attempts.append(["-an", "-c:v", "copy"])
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".tmp.mp4")
    for codec_args in attempts:
        try:
            res = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-rtsp_transport", "tcp",
                    "-i", url,
                    "-t", dur,
                    *codec_args,
                    "-movflags", "+faststart",
                    str(tmp_path),
                ],
                capture_output=True,
                timeout=max(10, int(duration_sec) + 15),
            )
            if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 1024:
                tmp_path.replace(dest_path)
                return True
        except Exception:
            pass
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
    return False


def stitch_ts_segments_to_mp4(ts_paths: list[Path], dest_path: Path) -> bool:
    valid = [p for p in ts_paths if p.is_file() and p.stat().st_size > 512]
    if not valid or not shutil.which("ffmpeg"):
        return False
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".tmp.mp4")
    with tempfile.TemporaryDirectory(prefix="ramdeck_stitch_") as td:
        manifest = Path(td) / "concat.txt"
        lines: list[str] = []
        for seg in valid:
            escaped = str(seg.resolve()).replace("\\", "/").replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
        manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        for codec_args in (["-c", "copy"], ["-an", "-c:v", "copy"]):
            try:
                res = subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error",
                        "-fflags", "+genpts",
                        "-f", "concat", "-safe", "0",
                        "-i", str(manifest),
                        *codec_args,
                        "-movflags", "+faststart",
                        str(tmp_path),
                    ],
                    capture_output=True,
                    timeout=35,
                )
                if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 1024:
                    tmp_path.replace(dest_path)
                    return True
            except Exception:
                pass
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
    return False


class RtspRingManager:
    """Maintains lightweight rolling MPEG-TS pre-event buffers for RTSP cameras."""

    def __init__(self, ring_dir: Path, segment_sec: int = 2) -> None:
        self.ring_dir = Path(ring_dir)
        self.ring_dir.mkdir(parents=True, exist_ok=True)
        self.segment_sec = max(1, int(segment_sec))
        self._lock = threading.RLock()
        self._workers: dict[str, dict[str, Any]] = {}

    def _cam_dir(self, cam_id: str) -> Path:
        return self.ring_dir / re.sub(r"[^a-zA-Z0-9_-]", "", str(cam_id))

    def _stop_worker_locked(self, cam_id: str, remove_files: bool = False) -> None:
        info = self._workers.pop(cam_id, None)
        if info:
            proc: subprocess.Popen[bytes] = info["proc"]
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except Exception:
                pass
        if remove_files:
            cdir = self._cam_dir(cam_id)
            if cdir.exists():
                shutil.rmtree(cdir, ignore_errors=True)

    def _spawn_worker_locked(self, cam: dict[str, Any], pre_buffer_sec: int, use_audio: bool) -> None:
        cam_id = cam["id"]
        cdir = self._cam_dir(cam_id)
        cdir.mkdir(parents=True, exist_ok=True)
        wrap_count = max(8, (int(pre_buffer_sec) // self.segment_sec) + 6)
        pattern = str(cdir / "seg_%02d.ts")
        codec_args = ["-c:v", "copy", "-c:a", "aac", "-b:a", "96k"] if use_audio else ["-an", "-c:v", "copy"]
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-rtsp_transport", "tcp",
            "-i", str(cam["source_url"]),
            *codec_args,
            "-f", "segment",
            "-segment_time", str(self.segment_sec),
            "-segment_format", "mpegts",
            "-segment_wrap", str(wrap_count),
            "-reset_timestamps", "1",
            pattern,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        self._workers[cam_id] = {
            "proc": proc,
            "sig": (str(cam["source_url"]), int(pre_buffer_sec), bool(cam.get("audio_alerts_enabled"))),
            "started_at": time.monotonic(),
            "use_audio": use_audio,
            "audio_disabled": (not use_audio) and bool(cam.get("audio_alerts_enabled")),
            "next_retry_at": 0.0,
        }

    def sync_cameras(self, cameras: list[dict[str, Any]], pre_buffer_sec: int) -> None:
        if not shutil.which("ffmpeg"):
            return
        pre_sec = max(0, min(20, int(pre_buffer_sec or 0)))
        with self._lock:
            if pre_sec <= 0:
                for cid in list(self._workers.keys()):
                    self._stop_worker_locked(cid, remove_files=True)
                return
            desired: dict[str, dict[str, Any]] = {}
            for cam in cameras:
                if cam.get("enabled") and cam.get("source_type") == "rtsp" and str(cam.get("source_url") or "").lower().startswith(("rtsp://", "rtsps://")):
                    desired[cam["id"]] = cam
            for cid in list(self._workers.keys()):
                if cid not in desired:
                    self._stop_worker_locked(cid, remove_files=True)
            now_mono = time.monotonic()
            for cid, cam in desired.items():
                want_audio = bool(cam.get("audio_alerts_enabled"))
                sig = (str(cam["source_url"]), pre_sec, want_audio)
                info = self._workers.get(cid)
                if info:
                    if info["sig"] != sig:
                        self._stop_worker_locked(cid, remove_files=True)
                        info = None
                    elif info["proc"].poll() is None:
                        continue
                    else:
                        ran_for = now_mono - float(info.get("started_at") or now_mono)
                        fallback_no_audio = bool(info.get("use_audio")) and ran_for < 6.0
                        audio_disabled = bool(info.get("audio_disabled")) or fallback_no_audio
                        if not fallback_no_audio and now_mono < float(info.get("next_retry_at") or 0.0):
                            continue
                        try:
                            info["proc"].wait(timeout=0.1)
                        except Exception:
                            pass
                        use_audio = want_audio and not audio_disabled
                        self._spawn_worker_locked(cam, pre_sec, use_audio=use_audio)
                        self._workers[cid]["audio_disabled"] = audio_disabled
                        self._workers[cid]["next_retry_at"] = time.monotonic() + (0.0 if fallback_no_audio else 5.0)
                        continue
                try:
                    self._spawn_worker_locked(cam, pre_sec, use_audio=want_audio)
                    self._workers[cid]["next_retry_at"] = time.monotonic() + 5.0
                except Exception:
                    pass

    def stop_all(self) -> None:
        with self._lock:
            for cid in list(self._workers.keys()):
                self._stop_worker_locked(cid, remove_files=False)

    def has_warm_segments(self, cam_id: str) -> bool:
        cdir = self._cam_dir(cam_id)
        if not cdir.is_dir():
            return False
        now = time.time()
        try:
            for p in cdir.glob("seg_*.ts"):
                st = p.stat()
                if st.st_size > 1024 and (now - st.st_mtime) <= 12.0:
                    return True
        except OSError:
            return False
        return False

    def capture_before_after_clip(
        self,
        cam_id: str,
        dest_path: Path,
        pre_sec: int,
        post_sec: int,
    ) -> bool:
        cdir = self._cam_dir(cam_id)
        if not cdir.is_dir():
            return False
        trigger_ts = time.time()
        safe_pre = max(2, min(20, int(pre_sec or 10)))
        safe_post = max(2, min(30, int(post_sec or 10)))

        def _list_ready(min_mtime: float, max_mtime: float | None = None) -> list[tuple[float, Path]]:
            items: list[tuple[float, Path]] = []
            try:
                for p in cdir.glob("seg_*.ts"):
                    st = p.stat()
                    if st.st_size <= 1024:
                        continue
                    if st.st_mtime < min_mtime:
                        continue
                    if max_mtime is not None and st.st_mtime > max_mtime:
                        continue
                    items.append((st.st_mtime, p))
            except OSError:
                return []
            items.sort(key=lambda x: x[0])
            return items

        with tempfile.TemporaryDirectory(prefix="ramdeck_ring_") as td:
            td_path = Path(td)
            pre_items = _list_ready(trigger_ts - safe_pre - float(self.segment_sec) - 1.5)
            # Leave a segment still actively being flushed (< 0.8s old) for the post pass so there are no duplicates.
            if len(pre_items) >= 2 and (trigger_ts - pre_items[-1][0]) < 0.8:
                pre_items = pre_items[:-1]
            if not pre_items:
                return False
            copied: list[Path] = []
            last_pre_mtime = 0.0
            for idx, (mt, src) in enumerate(pre_items):
                dst = td_path / f"pre_{idx:02d}.ts"
                try:
                    shutil.copy2(src, dst)
                    copied.append(dst)
                    if mt > last_pre_mtime:
                        last_pre_mtime = mt
                except OSError:
                    continue
            if not copied:
                return False

            time.sleep(safe_post + float(self.segment_sec) + 0.8)
            post_cutoff = time.time() - 0.35
            post_items = _list_ready(last_pre_mtime + 0.01, max_mtime=post_cutoff)
            if not post_items:
                post_items = _list_ready(last_pre_mtime + 0.01)
            for idx, (_mt, src) in enumerate(post_items):
                dst = td_path / f"post_{idx:02d}.ts"
                try:
                    shutil.copy2(src, dst)
                    copied.append(dst)
                except OSError:
                    continue
            return stitch_ts_segments_to_mp4(copied, dest_path)


_DEFAULT_RECOMMENDED_VISION = [
    {
        "id": "qwen3-vl-8b-instruct-q4-k-m",
        "name": "Qwen3-VL-8B-Instruct",
        "size_label": "6.2 GB",
        "badge": "Fastest · ~1–2s",
        "installed": False,
        "node_id": "",
        "model_path": "",
        "routing_mode": "standalone_nvme",
        "notes": "Recommended for live camera rules, package checks, and Ask Your Cameras.",
    },
    {
        "id": "qwen3.5-35b-a3b-q4-k-m",
        "name": "Qwen3.5-35B-A3B",
        "size_label": "20.5 GB",
        "badge": "Deep Reasoning",
        "installed": False,
        "node_id": "",
        "model_path": "",
        "routing_mode": "waterfill",
        "notes": "Complex multi-camera scenes and detailed summaries across pooled memory.",
    },
]


def _short_model_name(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    return text.replace("\\", "/").rsplit("/", 1)[-1]


def _detect_direct_model_name(base: str) -> str:
    try:
        models_resp = _http_get_json(f"{base}/v1/models", timeout=2.0)
        items = models_resp.get("data") or []
        if items and isinstance(items[0], dict):
            mid = _short_model_name(str(items[0].get("id") or ""))
            if mid:
                return mid
    except Exception:
        pass
    try:
        props = _http_get_json(f"{base}/props", timeout=2.0)
        mp = _short_model_name(str(props.get("model_path") or props.get("model") or ""))
        if mp:
            return mp
    except Exception:
        pass
    return "Vision Model"


def probe_vlm_endpoint(hub_url: str, control_hub_url: str = "") -> tuple[bool, str, str]:
    base = hub_url.rstrip("/")
    try:
        health = _http_get_json(f"{base}/health", timeout=2.0)
        if health.get("status") == "ok" or health.get("ok") is True:
            return True, _detect_direct_model_name(base), ""
    except Exception:
        pass
    target = base
    try:
        status = _http_get_json(f"{target}/api/v1/cluster/status", timeout=2.5)
        model_id = _short_model_name(str(
            status.get("active_model_id")
            or (status.get("primary") or {}).get("active_model_name")
            or (status.get("primary") or {}).get("model_id")
            or "default"
        ))
        vs = status.get("vision_status")
        if isinstance(vs, dict):
            if vs.get("active_model_name"):
                model_id = _short_model_name(str(vs["active_model_name"]))
            if vs.get("vision_enabled") is False:
                return False, model_id, str(vs.get("vision_reason") or "RAMDeck Vision is turned off in Settings.")
            if vs.get("vision_supported") is False:
                return False, model_id, str(vs.get("vision_reason") or "No vision model is active on the Hub.")
        return True, model_id, ""
    except Exception:
        return False, "", "AI Vision engine is offline or unreachable. Live camera feeds stay active."


def probe_vision_recommendations(control_hub_url: str, auth_header: str = "") -> list[dict[str, Any]]:
    base = (control_hub_url or "").strip().rstrip("/")
    if base:
        headers = {"Authorization": auth_header} if auth_header else None
        try:
            status = _http_get_json(f"{base}/api/v1/cluster/status", timeout=2.5, headers=headers)
            recs = (status.get("vision_status") or {}).get("recommended_vision_models")
            if isinstance(recs, list) and recs:
                return [r for r in recs if isinstance(r, dict) and "qwen4" not in str(r.get("id") or "").lower()]
        except Exception:
            pass
    return [dict(item) for item in _DEFAULT_RECOMMENDED_VISION]


def probe_cluster_storage_nodes(control_hub_url: str, auth_header: str = "") -> list[dict[str, Any]]:
    local_host = socket.gethostname()
    local_ip = _detect_lan_ip()
    fallback = [{
        "node_id": "local",
        "hostname": local_host,
        "os": os.uname().sysname if hasattr(os, "uname") else "Local",
        "state": "online",
        "models_dir": "",
        "is_current_host": True,
    }]
    base = (control_hub_url or "").strip().rstrip("/")
    if not base:
        return fallback
    headers = {"Authorization": auth_header} if auth_header else None
    try:
        status = _http_get_json(f"{base}/api/v1/cluster/status", timeout=2.5, headers=headers)
        raw_nodes = status.get("nodes") or []
    except Exception:
        return fallback
    out: list[dict[str, Any]] = []
    local_host_l = local_host.lower().split(".")[0]
    for n in raw_nodes:
        if not isinstance(n, dict):
            continue
        os_name = str(n.get("os") or "").strip()
        if os_name.lower() in {"", "android", "ios"}:
            continue
        hn = str(n.get("hostname") or n.get("node_id") or "").strip()
        ip = str(n.get("ip") or "").strip()
        is_cur = (
            (hn and hn.lower().split(".")[0] == local_host_l)
            or (ip and ip == local_ip)
        )
        out.append({
            "node_id": str(n.get("node_id") or ""),
            "hostname": hn,
            "os": os_name,
            "state": str(n.get("state") or "offline"),
            "models_dir": str(n.get("models_dir") or ""),
            "is_current_host": bool(is_cur),
        })
    if not out:
        return fallback
    out.sort(key=lambda x: (not x["is_current_host"], x["state"] != "online", x["hostname"].lower()))
    return out


def probe_kb_available(control_hub_url: str, auth_header: str = "") -> bool:
    base = (control_hub_url or "").strip().rstrip("/")
    if not base:
        return False
    headers = {"Authorization": auth_header} if auth_header else None
    try:
        status = _http_get_json(f"{base}/api/v1/cluster/status", timeout=2.5, headers=headers)
        nodes = status.get("nodes") or []
        if any(str(n.get("os") or "").lower() not in {"", "android", "ios"} for n in nodes if isinstance(n, dict)):
            return True
    except Exception:
        pass
    try:
        _http_get_json(f"{base}/api/v1/kb/status", timeout=2.0, headers=headers)
        return True
    except Exception:
        return False


class WatchStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.thumbs_dir = self.data_dir / "thumbs"
        self.clips_dir = self.data_dir / "clips"
        self.ring_dir = self.data_dir / "ring"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        self.ring_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "watch.db"
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cameras (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    rules_json TEXT NOT NULL,
                    interval_sec INTEGER NOT NULL DEFAULT 5,
                    motion_threshold REAL NOT NULL DEFAULT 8.0,
                    cooldown_sec INTEGER NOT NULL DEFAULT 30,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    webhook_url TEXT NOT NULL DEFAULT '',
                    last_check_ts REAL NOT NULL DEFAULT 0,
                    last_motion REAL NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    auto_save_kb INTEGER NOT NULL DEFAULT 0,
                    audio_alerts_enabled INTEGER NOT NULL DEFAULT 0,
                    audio_threshold_db REAL NOT NULL DEFAULT -28.0,
                    last_audio_db REAL,
                    ai_mode TEXT NOT NULL DEFAULT 'realtime'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    camera_id TEXT NOT NULL,
                    camera_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    motion_score REAL NOT NULL DEFAULT 0,
                    matched_rules_json TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    thumb_file TEXT NOT NULL DEFAULT '',
                    clip_file TEXT NOT NULL DEFAULT '',
                    saved_to_kb INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            cam_cols = {r[1] for r in conn.execute("PRAGMA table_info(cameras)").fetchall()}
            if "auto_save_kb" not in cam_cols:
                conn.execute("ALTER TABLE cameras ADD COLUMN auto_save_kb INTEGER NOT NULL DEFAULT 0")
            if "audio_alerts_enabled" not in cam_cols:
                conn.execute("ALTER TABLE cameras ADD COLUMN audio_alerts_enabled INTEGER NOT NULL DEFAULT 0")
            if "audio_threshold_db" not in cam_cols:
                conn.execute("ALTER TABLE cameras ADD COLUMN audio_threshold_db REAL NOT NULL DEFAULT -28.0")
            if "last_audio_db" not in cam_cols:
                conn.execute("ALTER TABLE cameras ADD COLUMN last_audio_db REAL")
            if "ai_mode" not in cam_cols:
                conn.execute("ALTER TABLE cameras ADD COLUMN ai_mode TEXT NOT NULL DEFAULT 'realtime'")
            ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
            if "clip_file" not in ev_cols:
                conn.execute("ALTER TABLE events ADD COLUMN clip_file TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def get_settings(self) -> dict[str, Any]:
        defaults = {
            "clip_duration_sec": 10,
            "pre_buffer_sec": 10,
            "max_events": MAX_EVENTS,
            "preferred_storage_node": "",
            "batch_interval_min": 15,
        }
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for r in rows:
            k, v = str(r["key"]), str(r["value"])
            if k == "clip_duration_sec":
                try:
                    defaults[k] = max(5, min(30, int(v)))
                except Exception:
                    pass
            elif k == "pre_buffer_sec":
                try:
                    defaults[k] = max(0, min(20, int(v)))
                except Exception:
                    pass
            elif k == "max_events":
                try:
                    defaults[k] = max(50, min(500, int(v)))
                except Exception:
                    pass
            elif k == "batch_interval_min":
                try:
                    defaults[k] = max(5, min(180, int(v)))
                except Exception:
                    pass
            elif k == "preferred_storage_node":
                defaults[k] = v.strip()[:80]
        return defaults

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_settings()
        if "clip_duration_sec" in patch:
            cur["clip_duration_sec"] = max(5, min(30, int(patch["clip_duration_sec"] or 10)))
        if "pre_buffer_sec" in patch:
            cur["pre_buffer_sec"] = max(0, min(20, int(patch["pre_buffer_sec"] if patch["pre_buffer_sec"] is not None else 10)))
        if "max_events" in patch:
            cur["max_events"] = max(50, min(500, int(patch["max_events"] or MAX_EVENTS)))
        if "batch_interval_min" in patch:
            cur["batch_interval_min"] = max(5, min(180, int(patch["batch_interval_min"] or 15)))
        if "preferred_storage_node" in patch:
            cur["preferred_storage_node"] = str(patch["preferred_storage_node"] or "").strip()[:80]
        with self._lock, self._connect() as conn:
            for k, v in cur.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, str(v)),
                )
            conn.commit()
        return cur

    def storage_stats(self) -> dict[str, Any]:
        thumb_count = 0
        clip_count = 0
        used_bytes = 0
        try:
            for p in self.thumbs_dir.iterdir():
                if p.is_file():
                    thumb_count += 1
                    used_bytes += p.stat().st_size
        except OSError:
            pass
        try:
            for p in self.clips_dir.iterdir():
                if p.is_file():
                    clip_count += 1
                    used_bytes += p.stat().st_size
        except OSError:
            pass
        try:
            if self.db_path.is_file():
                used_bytes += self.db_path.stat().st_size
        except OSError:
            pass
        disk_free = 0
        disk_total = 0
        try:
            du = shutil.disk_usage(self.data_dir)
            disk_free = int(du.free)
            disk_total = int(du.total)
        except OSError:
            pass
        return {
            "data_dir": str(self.data_dir),
            "hostname": socket.gethostname(),
            "thumb_count": thumb_count,
            "clip_count": clip_count,
            "used_bytes": int(used_bytes),
            "disk_free_bytes": disk_free,
            "disk_total_bytes": disk_total,
        }

    def clear_events(self) -> int:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT thumb_file, clip_file FROM events").fetchall()
            count = len(rows)
            conn.execute("DELETE FROM events")
            conn.commit()
        for r in rows:
            if r["thumb_file"]:
                try:
                    (self.thumbs_dir / r["thumb_file"]).unlink(missing_ok=True)
                except Exception:
                    pass
            if r["clip_file"]:
                try:
                    (self.clips_dir / r["clip_file"]).unlink(missing_ok=True)
                except Exception:
                    pass
        return count

    def _row_to_camera(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "source_type": row["source_type"],
            "source_url": row["source_url"],
            "rules": json.loads(row["rules_json"] or "[]"),
            "interval_sec": int(row["interval_sec"]),
            "motion_threshold": float(row["motion_threshold"]),
            "cooldown_sec": int(row["cooldown_sec"]),
            "enabled": bool(row["enabled"]),
            "webhook_url": row["webhook_url"],
            "last_check_ts": float(row["last_check_ts"]),
            "last_motion": float(row["last_motion"]),
            "last_error": row["last_error"],
            "auto_save_kb": bool(row["auto_save_kb"]) if "auto_save_kb" in row.keys() else False,
            "audio_alerts_enabled": bool(row["audio_alerts_enabled"]) if "audio_alerts_enabled" in row.keys() else False,
            "audio_threshold_db": float(row["audio_threshold_db"]) if ("audio_threshold_db" in row.keys() and row["audio_threshold_db"] is not None) else DEFAULT_AUDIO_THRESHOLD_DB,
            "last_audio_db": float(row["last_audio_db"]) if ("last_audio_db" in row.keys() and row["last_audio_db"] is not None) else None,
            "ai_mode": ("batch_idle" if str(row["ai_mode"] if "ai_mode" in row.keys() else "realtime").strip().lower() == "batch_idle" else "realtime"),
        }

    def _row_to_event(self, row: sqlite3.Row) -> dict[str, Any]:
        clip_file = row["clip_file"] if "clip_file" in row.keys() else ""
        return {
            "id": row["id"],
            "camera_id": row["camera_id"],
            "camera_name": row["camera_name"],
            "created_at": row["created_at"],
            "motion_score": float(row["motion_score"]),
            "matched_rules": json.loads(row["matched_rules_json"] or "[]"),
            "severity": row["severity"],
            "summary": row["summary"],
            "latency_ms": int(row["latency_ms"]),
            "thumb_url": f"api/events/{row['id']}/thumb" if row["thumb_file"] else "",
            "clip_url": f"api/events/{row['id']}/clip" if clip_file else "",
            "saved_to_kb": bool(row["saved_to_kb"]),
        }

    def list_cameras(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM cameras ORDER BY name ASC").fetchall()
            return [self._row_to_camera(r) for r in rows]

    def get_camera(self, cam_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM cameras WHERE id = ?", (cam_id,)).fetchone()
            return self._row_to_camera(row) if row else None

    def add_camera(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        source_type = str(payload.get("source_type") or "rtsp").strip().lower()
        source_url = str(payload.get("source_url") or "").strip()
        if not name:
            raise ValueError("Camera name is required.")
        if source_type not in {"rtsp", "snapshot", "clip", "webcam"}:
            raise ValueError("Source type must be rtsp, snapshot, clip, or webcam.")
        if not source_url:
            raise ValueError("Source URL or path is required.")
        rules = _normalize_rules(payload.get("rules"))
        interval_sec = max(2, min(300, int(payload.get("interval_sec") or DEFAULT_INTERVAL_SEC)))
        motion_threshold = max(0.5, min(100.0, float(payload.get("motion_threshold") or DEFAULT_MOTION_THRESHOLD)))
        cooldown_sec = max(0, min(3600, int(payload.get("cooldown_sec") if payload.get("cooldown_sec") is not None else DEFAULT_COOLDOWN_SEC)))
        webhook_url = str(payload.get("webhook_url") or "").strip()
        if webhook_url and not webhook_url.lower().startswith(("http://", "https://")):
            raise ValueError("Webhook URL must start with http:// or https://.")
        auto_save_kb = bool(payload.get("auto_save_kb", False))
        audio_alerts_enabled = bool(payload.get("audio_alerts_enabled", False))
        audio_threshold_db = max(-50.0, min(-5.0, float(payload.get("audio_threshold_db") if payload.get("audio_threshold_db") is not None else DEFAULT_AUDIO_THRESHOLD_DB)))
        ai_mode = "batch_idle" if str(payload.get("ai_mode") or "realtime").strip().lower() == "batch_idle" else "realtime"
        cam_id = uuid.uuid4().hex[:10]
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cameras (
                    id, name, source_type, source_url, rules_json, interval_sec,
                    motion_threshold, cooldown_sec, enabled, webhook_url, auto_save_kb,
                    audio_alerts_enabled, audio_threshold_db, ai_mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cam_id, name, source_type, source_url, json.dumps(rules),
                    interval_sec, motion_threshold, cooldown_sec,
                    1 if payload.get("enabled", True) else 0, webhook_url,
                    1 if auto_save_kb else 0,
                    1 if audio_alerts_enabled else 0,
                    audio_threshold_db,
                    ai_mode,
                ),
            )
            conn.commit()
        cam = self.get_camera(cam_id)
        assert cam is not None
        return cam

    def update_camera(self, cam_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_camera(cam_id)
        if not existing:
            return None
        name = str(patch.get("name", existing["name"])).strip() or existing["name"]
        source_type = str(patch.get("source_type", existing["source_type"])).strip().lower() or existing["source_type"]
        if source_type not in {"rtsp", "snapshot", "clip", "webcam"}:
            raise ValueError("Source type must be rtsp, snapshot, clip, or webcam.")
        raw_url = str(patch.get("source_url") or "").strip()
        source_url = existing["source_url"] if (not raw_url or "***" in raw_url) else raw_url
        rules = _normalize_rules(patch["rules"]) if "rules" in patch else existing["rules"]
        interval_sec = max(2, min(300, int(patch.get("interval_sec", existing["interval_sec"]))))
        motion_threshold = max(0.5, min(100.0, float(patch.get("motion_threshold", existing["motion_threshold"]))))
        cooldown_sec = max(0, min(3600, int(patch.get("cooldown_sec", existing["cooldown_sec"]))))
        enabled = bool(patch.get("enabled", existing["enabled"]))
        auto_save_kb = bool(patch.get("auto_save_kb", existing.get("auto_save_kb", False)))
        audio_alerts_enabled = bool(patch.get("audio_alerts_enabled", existing.get("audio_alerts_enabled", False)))
        audio_threshold_db = max(
            -50.0,
            min(-5.0, float(patch.get("audio_threshold_db", existing.get("audio_threshold_db", DEFAULT_AUDIO_THRESHOLD_DB)))),
        )
        raw_hook = patch.get("webhook_url", existing["webhook_url"])
        webhook_url = existing["webhook_url"] if ("***" in str(raw_hook or "")) else str(raw_hook or "").strip()
        raw_ai_mode = patch.get("ai_mode", existing.get("ai_mode", "realtime"))
        ai_mode = "batch_idle" if str(raw_ai_mode or "realtime").strip().lower() == "batch_idle" else "realtime"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE cameras
                SET name=?, source_type=?, source_url=?, rules_json=?, interval_sec=?, motion_threshold=?, cooldown_sec=?, enabled=?, webhook_url=?, auto_save_kb=?, audio_alerts_enabled=?, audio_threshold_db=?, ai_mode=?
                WHERE id=?
                """,
                (
                    name, source_type, source_url, json.dumps(rules), interval_sec,
                    motion_threshold, cooldown_sec, 1 if enabled else 0, webhook_url,
                    1 if auto_save_kb else 0, 1 if audio_alerts_enabled else 0,
                    audio_threshold_db, ai_mode, cam_id,
                ),
            )
            conn.commit()
        return self.get_camera(cam_id)

    def record_camera_status(
        self,
        cam_id: str,
        last_motion: float,
        last_error: str = "",
        last_audio_db: float | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            if last_audio_db is not None:
                conn.execute(
                    "UPDATE cameras SET last_check_ts=?, last_motion=?, last_error=?, last_audio_db=? WHERE id=?",
                    (time.time(), float(last_motion), str(last_error or "")[:240], float(last_audio_db), cam_id),
                )
            else:
                conn.execute(
                    "UPDATE cameras SET last_check_ts=?, last_motion=?, last_error=? WHERE id=?",
                    (time.time(), float(last_motion), str(last_error or "")[:240], cam_id),
                )
            conn.commit()

    def delete_camera(self, cam_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM cameras WHERE id = ?", (cam_id,))
            conn.commit()
            return cur.rowcount > 0

    def add_event(
        self,
        camera_id: str,
        camera_name: str,
        motion_score: float,
        matched_rules: list[str],
        severity: str,
        summary: str,
        latency_ms: int,
        thumb_bytes: bytes | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        ev_id = uuid.uuid4().hex[:12]
        thumb_file = ""
        if thumb_bytes:
            try:
                norm_thumb = _normalize_jpeg_bytes(thumb_bytes, max_edge=640, quality=76)
                thumb_file = f"{ev_id}.jpg"
                (self.thumbs_dir / thumb_file).write_bytes(norm_thumb)
            except Exception:
                thumb_file = ""
        event_ts = str(created_at or "").strip() or _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO events (
                    id, camera_id, camera_name, created_at, motion_score,
                    matched_rules_json, severity, summary, latency_ms, thumb_file, saved_to_kb
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    ev_id, camera_id, camera_name, event_ts, float(motion_score),
                    json.dumps(matched_rules), severity, summary, int(latency_ms), thumb_file,
                ),
            )
            max_keep = self.get_settings()["max_events"]
            old_rows = conn.execute(
                "SELECT id, thumb_file, clip_file FROM events ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?",
                (max_keep,),
            ).fetchall()
            for old in old_rows:
                conn.execute("DELETE FROM events WHERE id = ?", (old["id"],))
                if old["thumb_file"]:
                    try:
                        (self.thumbs_dir / old["thumb_file"]).unlink(missing_ok=True)
                    except Exception:
                        pass
                if old["clip_file"]:
                    try:
                        (self.clips_dir / old["clip_file"]).unlink(missing_ok=True)
                    except Exception:
                        pass
            conn.commit()
            row = conn.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()
            assert row is not None
            return self._row_to_event(row)

    def update_event_analysis(
        self,
        ev_id: str,
        matched_rules: list[str],
        severity: str,
        summary: str,
        latency_ms: int,
    ) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE events
                SET matched_rules_json=?, severity=?, summary=?, latency_ms=?
                WHERE id=?
                """,
                (json.dumps(matched_rules), str(severity or "info"), str(summary or ""), int(latency_ms), ev_id),
            )
            conn.commit()
            if cur.rowcount <= 0:
                return None
            row = conn.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()
            return self._row_to_event(row) if row else None

    def find_recent_pending_event(self, camera_id: str, within_sec: float = 20.0) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM events WHERE camera_id = ? AND severity = 'pending' ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (camera_id,),
            ).fetchone()
        if not row:
            return None
        ev = self._row_to_event(row)
        try:
            ev_dt = datetime.fromisoformat(str(ev["created_at"]).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - ev_dt).total_seconds()
            if age <= float(within_sec):
                return ev
        except Exception:
            return None
        return None

    def update_pending_burst_frame(
        self,
        ev_id: str,
        motion_score: float,
        thumb_bytes: bytes,
        created_at: str,
    ) -> dict[str, Any] | None:
        thumb_file = ""
        if thumb_bytes:
            try:
                norm_thumb = _normalize_jpeg_bytes(thumb_bytes, max_edge=640, quality=76)
                thumb_file = f"{ev_id}.jpg"
                (self.thumbs_dir / thumb_file).write_bytes(norm_thumb)
            except Exception:
                thumb_file = ""
        with self._lock, self._connect() as conn:
            if thumb_file:
                conn.execute(
                    "UPDATE events SET motion_score=?, created_at=?, thumb_file=? WHERE id=? AND severity='pending'",
                    (float(motion_score), str(created_at or _utc_now_iso()), thumb_file, ev_id),
                )
            else:
                conn.execute(
                    "UPDATE events SET motion_score=?, created_at=? WHERE id=? AND severity='pending'",
                    (float(motion_score), str(created_at or _utc_now_iso()), ev_id),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()
            return self._row_to_event(row) if row else None

    def list_pending_events(self, limit: int = 60) -> list[dict[str, Any]]:
        safe_limit = max(1, min(MAX_EVENTS, int(limit or 60)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE severity = 'pending' ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (safe_limit,),
            ).fetchall()
            return [self._row_to_event(r) for r in rows]

    def count_pending_events(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM events WHERE severity = 'pending'").fetchone()[0])

    def list_events(self, severity: str = "", limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(MAX_EVENTS, int(limit or 50)))
        with self._lock, self._connect() as conn:
            if severity in {"alert", "info", "pending"}:
                rows = conn.execute(
                    "SELECT * FROM events WHERE severity = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (severity, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM events ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            return [self._row_to_event(r) for r in rows]

    def query_events(
        self,
        severity: str = "",
        camera: str = "",
        q: str = "",
        date: str = "",
        has_clip: bool = False,
        page: int = 1,
        page_size: int = 8,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if severity in {"alert", "info", "pending"}:
            clauses.append("severity = ?")
            params.append(severity)
        cam_filter = str(camera or "").strip()
        if cam_filter:
            clauses.append("(camera_name = ? OR camera_id = ?)")
            params.extend([cam_filter, cam_filter])
        q_clean = str(q or "").strip().lower()
        if q_clean:
            like = f"%{q_clean}%"
            clauses.append("(LOWER(summary) LIKE ? OR LOWER(camera_name) LIKE ? OR LOWER(matched_rules_json) LIKE ?)")
            params.extend([like, like, like])
        date_clean = str(date or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_clean):
            clauses.append("substr(created_at, 1, 10) = ?")
            params.append(date_clean)
        if has_clip:
            clauses.append("clip_file != ''")
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        safe_size = max(1, min(48, int(page_size or 8)))
        with self._lock, self._connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM events {where_sql}", params).fetchone()[0])
            alert_total = int(conn.execute("SELECT COUNT(*) FROM events WHERE severity = 'alert'").fetchone()[0])
            pending_total = int(conn.execute("SELECT COUNT(*) FROM events WHERE severity = 'pending'").fetchone()[0])
            clip_total = int(conn.execute("SELECT COUNT(*) FROM events WHERE clip_file != ''").fetchone()[0])
            total_pages = max(1, (total + safe_size - 1) // safe_size)
            safe_page = max(1, min(total_pages, int(page or 1)))
            offset = (safe_page - 1) * safe_size
            rows = conn.execute(
                f"SELECT * FROM events {where_sql} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, safe_size, offset],
            ).fetchall()
        return {
            "events": [self._row_to_event(r) for r in rows],
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "total_pages": total_pages,
            "alert_total": alert_total,
            "pending_total": pending_total,
            "clip_total": clip_total,
        }

    def get_event(self, ev_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()
            return self._row_to_event(row) if row else None

    def get_event_neighbors(self, ev_id: str) -> dict[str, str | None]:
        empty: dict[str, str | None] = {
            "prev_event_id": None,
            "next_event_id": None,
            "prev_clip_id": None,
            "next_clip_id": None,
        }
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "SELECT rowid, created_at, camera_id FROM events WHERE id = ?",
                (ev_id,),
            ).fetchone()
            if not cur:
                return empty
            cur_rowid = int(cur["rowid"])
            cur_ts = str(cur["created_at"])
            cam_id = str(cur["camera_id"])
            prev_ev = conn.execute(
                """
                SELECT id FROM events
                WHERE camera_id = ? AND (created_at < ? OR (created_at = ? AND rowid < ?))
                ORDER BY created_at DESC, rowid DESC LIMIT 1
                """,
                (cam_id, cur_ts, cur_ts, cur_rowid),
            ).fetchone()
            next_ev = conn.execute(
                """
                SELECT id FROM events
                WHERE camera_id = ? AND (created_at > ? OR (created_at = ? AND rowid > ?))
                ORDER BY created_at ASC, rowid ASC LIMIT 1
                """,
                (cam_id, cur_ts, cur_ts, cur_rowid),
            ).fetchone()
            prev_clip = conn.execute(
                """
                SELECT id FROM events
                WHERE camera_id = ? AND clip_file != '' AND (created_at < ? OR (created_at = ? AND rowid < ?))
                ORDER BY created_at DESC, rowid DESC LIMIT 1
                """,
                (cam_id, cur_ts, cur_ts, cur_rowid),
            ).fetchone()
            next_clip = conn.execute(
                """
                SELECT id FROM events
                WHERE camera_id = ? AND clip_file != '' AND (created_at > ? OR (created_at = ? AND rowid > ?))
                ORDER BY created_at ASC, rowid ASC LIMIT 1
                """,
                (cam_id, cur_ts, cur_ts, cur_rowid),
            ).fetchone()
        return {
            "prev_event_id": str(prev_ev["id"]) if prev_ev else None,
            "next_event_id": str(next_ev["id"]) if next_ev else None,
            "prev_clip_id": str(prev_clip["id"]) if prev_clip else None,
            "next_clip_id": str(next_clip["id"]) if next_clip else None,
        }

    def get_event_thumb_path(self, ev_id: str) -> Path | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT thumb_file FROM events WHERE id = ?", (ev_id,)).fetchone()
            if not row or not row["thumb_file"]:
                return None
            p = self.thumbs_dir / row["thumb_file"]
            return p if p.is_file() else None

    def set_event_clip(self, ev_id: str, clip_filename: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE events SET clip_file = ? WHERE id = ?", (str(clip_filename or ""), ev_id))
            conn.commit()

    def get_event_clip_path(self, ev_id: str) -> Path | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT clip_file FROM events WHERE id = ?", (ev_id,)).fetchone()
            if not row or not row["clip_file"]:
                return None
            p = self.clips_dir / row["clip_file"]
            return p if p.is_file() else None

    def mark_event_saved_kb(self, ev_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE events SET saved_to_kb = 1 WHERE id = ?", (ev_id,))
            conn.commit()

    def delete_event(self, ev_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT thumb_file, clip_file FROM events WHERE id = ?", (ev_id,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM events WHERE id = ?", (ev_id,))
            conn.commit()
            if row["thumb_file"]:
                try:
                    (self.thumbs_dir / row["thumb_file"]).unlink(missing_ok=True)
                except Exception:
                    pass
            if row["clip_file"]:
                try:
                    (self.clips_dir / row["clip_file"]).unlink(missing_ok=True)
                except Exception:
                    pass
            return True

    def count_events(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])


class WatchEngine:
    def __init__(self, hub_url: str, control_hub_url: str, store: WatchStore) -> None:
        self.hub_url = hub_url
        self.control_hub_url = control_hub_url
        self.store = store
        self._prev_frames: dict[str, bytes] = {}
        self._snapshot_cache: dict[str, tuple[float, bytes]] = {}
        self._clip_cursors: dict[str, int] = {}
        self._last_alert_ts: dict[tuple[str, str], float] = {}
        self._recording_cams: set[str] = set()
        self._capture_in_flight: set[str] = set()
        self._vlm_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=24)
        self._queued_by_cam: dict[str, int] = {}
        self._batch_lock = threading.Lock()
        self._last_batch_ts: float = time.time()
        self._ring_manager = RtspRingManager(store.ring_dir)
        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._vlm_thread: threading.Thread | None = None
        self._capture_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="watch-cap")

    def get_live_snapshot(self, cam_id: str, max_age_sec: float = 2.0) -> bytes:
        cam = self.store.get_camera(cam_id)
        if not cam:
            raise KeyError("Camera not found.")
        now = time.monotonic()
        with self._state_lock:
            cached = self._snapshot_cache.get(cam_id)
            is_recording = cam_id in self._recording_cams
            if cached and (is_recording or (now - cached[0]) < max_age_sec):
                return cached[1]
            cursor = self._clip_cursors.get(cam_id, 0)
        frame_bytes, next_cursor = grab_frame_from_source(cam["source_type"], cam["source_url"], clip_cursor=cursor)
        with self._state_lock:
            self._snapshot_cache[cam_id] = (time.monotonic(), frame_bytes)
            self._clip_cursors[cam_id] = next_cursor
        return frame_bytes

    def _capture_alert_clip_async(
        self,
        ev_id: str,
        source_type: str,
        source_url: str,
        duration_sec: int = 10,
        cam_id: str = "",
        include_audio: bool = False,
    ) -> None:
        if source_type not in {"rtsp", "webcam"} or not shutil.which("ffmpeg"):
            return

        lock_webcam = source_type == "webcam" and bool(cam_id)
        if lock_webcam:
            with self._state_lock:
                self._recording_cams.add(cam_id)

        def _worker() -> None:
            try:
                filename = f"{ev_id}.mp4"
                dest = self.store.clips_dir / filename
                pre_sec = int(self.store.get_settings().get("pre_buffer_sec", 10))
                ok = False
                if source_type == "rtsp" and pre_sec > 0 and cam_id and self._ring_manager.has_warm_segments(cam_id):
                    ok = self._ring_manager.capture_before_after_clip(
                        cam_id, dest, pre_sec=pre_sec, post_sec=duration_sec
                    )
                if not ok:
                    ok = (
                        record_rtsp_clip(source_url, dest, duration_sec=duration_sec, include_audio=include_audio)
                        if source_type == "rtsp"
                        else record_webcam_clip(source_url, dest, duration_sec=duration_sec, include_audio=include_audio)
                    )
                if ok:
                    self.store.set_event_clip(ev_id, filename)
            finally:
                if lock_webcam:
                    with self._state_lock:
                        self._recording_cams.discard(cam_id)

        threading.Thread(target=_worker, daemon=True).start()

    def _auto_save_kb_async(self, ev_id: str) -> None:
        if not self.control_hub_url:
            return

        def _worker() -> None:
            try:
                self.save_event_to_kb(ev_id)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _cooldown_keys(self, cam_id: str, matched_rules: list[str]) -> list[tuple[str, str]]:
        cleaned = [str(r or "").strip().lower() for r in (matched_rules or []) if str(r or "").strip()]
        if not cleaned:
            return [(cam_id, "*")]
        return [(cam_id, r) for r in dict.fromkeys(cleaned)]

    def _is_alert_suppressed_by_cooldown(
        self,
        cam_id: str,
        matched_rules: list[str],
        now_ts: float,
        cooldown_sec: float,
    ) -> bool:
        if cooldown_sec <= 0:
            return False
        keys = self._cooldown_keys(cam_id, matched_rules)
        with self._state_lock:
            return all((now_ts - self._last_alert_ts.get(k, 0.0)) < float(cooldown_sec) for k in keys)

    def _mark_alert_cooldown(self, cam_id: str, matched_rules: list[str], now_ts: float) -> None:
        keys = self._cooldown_keys(cam_id, matched_rules)
        with self._state_lock:
            for k in keys:
                self._last_alert_ts[k] = now_ts

    def _hub_is_idle_for_batch(self) -> bool:
        if not self.control_hub_url:
            return True
        try:
            req = urllib.request.Request(
                f"{self.control_hub_url.rstrip('/')}/api/v1/cluster/status",
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                return True
            if not data.get("engine_healthy", False):
                return False
            primary = data.get("primary") or {}
            pending = int(primary.get("pending_commands") or 0) if isinstance(primary, dict) else 0
            return pending == 0
        except Exception:
            return False

    def analyze_event(self, ev_id: str, respect_cooldown: bool = False) -> tuple[int, dict[str, Any]]:
        ev = self.store.get_event(ev_id)
        if not ev:
            return 404, {"ok": False, "error": "Event not found."}
        thumb_path = self.store.get_event_thumb_path(ev_id)
        if not thumb_path:
            return 400, {"ok": False, "error": "No saved snapshot found for this event."}
        cam = self.store.get_camera(ev["camera_id"])
        rules = cam["rules"] if cam else DEFAULT_RULES
        cam_name = cam["name"] if cam else ev["camera_name"]
        try:
            frame_bytes = thumb_path.read_bytes()
        except OSError as exc:
            return 500, {"ok": False, "error": f"Could not read saved snapshot: {exc}"}
        try:
            verdict = evaluate_frame_rules(self.hub_url, frame_bytes, rules, camera_name=cam_name)
        except Exception as exc:
            return 502, {"ok": False, "error": scrub_credentials_in_text(f"AI analysis failed: {exc}")}
        updated = self.store.update_event_analysis(
            ev_id,
            matched_rules=verdict["matched_rules"],
            severity=verdict["severity"],
            summary=verdict["summary"],
            latency_ms=verdict["latency_ms"],
        )
        if not updated:
            return 404, {"ok": False, "error": "Event not found."}
        suppressed = False
        if verdict["severity"] == "alert":
            cooldown = float(cam["cooldown_sec"]) if cam else float(DEFAULT_COOLDOWN_SEC)
            now_ts = time.time()
            if respect_cooldown and self._is_alert_suppressed_by_cooldown(ev["camera_id"], verdict["matched_rules"], now_ts, cooldown):
                suppressed = True
            else:
                self._mark_alert_cooldown(ev["camera_id"], verdict["matched_rules"], now_ts)
                if cam and cam.get("auto_save_kb") and not updated.get("saved_to_kb"):
                    self._auto_save_kb_async(ev_id)
                if cam and cam.get("webhook_url"):
                    self._fire_webhook(cam.get("webhook_url", ""), updated, thumb_bytes=frame_bytes)
        return 200, {"ok": True, "event": updated, "suppressed_cooldown": suppressed}

    def run_pending_batch(self, max_events: int = 30, require_idle: bool = False) -> tuple[int, dict[str, Any]]:
        if not self._batch_lock.acquire(blocking=False):
            return 409, {"ok": False, "error": "Batch review is already running."}
        try:
            if require_idle and not self._hub_is_idle_for_batch():
                return 200, {
                    "ok": True,
                    "skipped": "hub_busy",
                    "processed": 0,
                    "alerts": 0,
                    "info": 0,
                    "remaining": self.store.count_pending_events(),
                }
            pending = self.store.list_pending_events(limit=max(1, min(60, int(max_events or 30))))
            processed = 0
            alerts = 0
            info_cnt = 0
            for ev in pending:
                if self._stop.is_set():
                    break
                if require_idle and not self._hub_is_idle_for_batch():
                    break
                code, res = self.analyze_event(ev["id"], respect_cooldown=True)
                if code != 200 or not res.get("ok"):
                    break
                processed += 1
                updated = res.get("event") or {}
                if updated.get("severity") == "alert":
                    alerts += 1
                else:
                    info_cnt += 1
            return 200, {
                "ok": True,
                "processed": processed,
                "alerts": alerts,
                "info": info_cnt,
                "remaining": self.store.count_pending_events(),
            }
        finally:
            self._batch_lock.release()

    def ask_event(
        self,
        ev_id: str,
        question: str,
        save_to_kb: bool = False,
        auth_header: str = "",
    ) -> tuple[int, dict[str, Any]]:
        clean_q = str(question or "").strip()
        if not clean_q:
            return 400, {"ok": False, "error": "Type a question to ask about this alert."}
        ev = self.store.get_event(ev_id)
        if not ev:
            return 404, {"ok": False, "error": "Event not found."}
        vlm_ok, mid, ai_reason = probe_vlm_endpoint(self.hub_url, self.control_hub_url)
        if not vlm_ok:
            return 422, {"ok": False, "error": ai_reason or "Load a vision model to inspect saved alerts."}

        frames: list[bytes] = []
        clip_path = self.store.get_event_clip_path(ev_id)
        if clip_path and shutil.which("ffmpeg") and shutil.which("ffprobe"):
            try:
                _dur, extracted = extract_clip_frames(clip_path.read_bytes(), suffix=".mp4", sample_frames=4)
                frames = [fb for _ts, fb in extracted if fb]
            except Exception:
                frames = []
        if not frames:
            thumb_path = self.store.get_event_thumb_path(ev_id)
            if thumb_path:
                try:
                    frames = [thumb_path.read_bytes()]
                except OSError:
                    frames = []
        if not frames:
            return 400, {"ok": False, "error": "No saved photo or video clip is attached to this alert."}

        content_parts: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"You are analyzing {'keyframe(s) from a saved security video clip' if len(frames) > 1 else 'a saved security snapshot'} "
                    f"from camera '{ev['camera_name']}' recorded at {ev['created_at']}. "
                    "Answer the homeowner's follow-up question in 2 to 4 crisp plain-English sentences using ONLY details clearly visible "
                    "(such as apparent build/presentation, clothing colors, headwear, carried items, vehicle color/type, or readable logos/text). "
                    "If the image is too dark, distant, or blurry to confirm something, say so plainly instead of guessing.\n\n"
                    f"Question: {clean_q}"
                ),
            }
        ]
        for fb in frames[:4]:
            norm = _normalize_jpeg_bytes(fb, max_edge=960, quality=82)
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(norm).decode("ascii")},
            })

        t0 = time.monotonic()
        payload = {
            "model": mid or "default",
            "messages": [{"role": "user", "content": content_parts}],
            "max_tokens": 260,
            "temperature": 0.15,
            "stream": False,
        }
        try:
            resp = _http_post_json(f"{self.hub_url.rstrip('/')}/v1/chat/completions", payload, timeout=90.0)
            answer = str((((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or "").strip()
        except Exception as exc:
            return 502, {"ok": False, "error": scrub_credentials_in_text(f"AI inspection failed: {exc}")}
        if not answer:
            return 502, {"ok": False, "error": "The vision model returned an empty answer."}
        latency_ms = int(round((time.monotonic() - t0) * 1000))
        saved_kb = False
        if save_to_kb and self.control_hub_url:
            note_id = f"watch-qa-{ev_id}-{uuid.uuid4().hex[:6]}"
            title = f"Watch Follow-Up ({ev['camera_name']}): {clean_q[:44]}"
            content = "\n".join([
                f"Camera: {ev['camera_name']}",
                f"Time: {ev['created_at']}",
                f"Alert Summary: {ev.get('summary', '')}",
                f"Question: {clean_q}",
                f"Answer: {answer}",
            ])
            headers = {"Authorization": auth_header} if auth_header else None
            try:
                _http_post_json(
                    f"{self.control_hub_url.rstrip('/')}/api/v1/kb/note",
                    {
                        "note_id": note_id,
                        "title": title,
                        "content": content,
                        "recorded_at": ev["created_at"],
                        "source": "ramdeck_watch",
                        "force": True,
                    },
                    timeout=90.0,
                    headers=headers,
                )
                saved_kb = True
            except Exception:
                saved_kb = False
        return 200, {
            "ok": True,
            "event_id": ev_id,
            "camera_name": ev["camera_name"],
            "question": clean_q,
            "answer": answer,
            "frames_used": len(frames[:4]),
            "latency_ms": latency_ms,
            "saved_to_kb": saved_kb,
        }

    def _capture_and_enqueue(self, cam_id: str) -> None:
        try:
            cam = self.store.get_camera(cam_id)
            if not cam or not cam.get("enabled"):
                return
            with self._state_lock:
                cursor = self._clip_cursors.get(cam_id, 0)
                prev_bytes = self._prev_frames.get(cam_id)
            audio_db_holder: list[float | None] = [None]
            audio_thread: threading.Thread | None = None
            if cam.get("audio_alerts_enabled") and cam["source_type"] in {"rtsp", "webcam"}:
                src_type_for_audio = cam["source_type"]
                src_url_for_audio = cam["source_url"]
                audio_dur = min(4.5, max(2.0, float(cam.get("interval_sec") or DEFAULT_INTERVAL_SEC) - 0.5))

                def _sample_audio() -> None:
                    try:
                        audio_db_holder[0] = sample_rtsp_audio_db(src_type_for_audio, src_url_for_audio, duration_sec=audio_dur)
                    except Exception:
                        audio_db_holder[0] = None

                audio_thread = threading.Thread(target=_sample_audio, daemon=True)
                audio_thread.start()

            try:
                frame_bytes, next_cursor = grab_frame_from_source(cam["source_type"], cam["source_url"], clip_cursor=cursor)
            except Exception as exc:
                if audio_thread is not None:
                    audio_thread.join(timeout=8.5)
                self.store.record_camera_status(cam_id, 0.0, last_error=str(exc), last_audio_db=audio_db_holder[0])
                return

            captured_at = _utc_now_iso()
            captured_ts = time.time()
            if audio_thread is not None:
                audio_thread.join(timeout=8.5)
            audio_db: float | None = audio_db_holder[0]

            motion = compute_motion_score(prev_bytes, frame_bytes)
            with self._state_lock:
                self._prev_frames[cam_id] = frame_bytes
                self._snapshot_cache[cam_id] = (time.monotonic(), frame_bytes)
                self._clip_cursors[cam_id] = next_cursor

            audio_threshold = float(cam.get("audio_threshold_db", DEFAULT_AUDIO_THRESHOLD_DB))
            audio_triggered = audio_db is not None and audio_db >= audio_threshold

            if motion < float(cam["motion_threshold"]) and not audio_triggered:
                self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
                return

            if cam.get("ai_mode") == "batch_idle" and not audio_triggered:
                recent = self.store.find_recent_pending_event(cam_id, within_sec=20.0)
                if recent:
                    if motion > float(recent.get("motion_score") or 0.0):
                        self.store.update_pending_burst_frame(recent["id"], motion, frame_bytes, captured_at)
                else:
                    self.store.add_event(
                        camera_id=cam_id,
                        camera_name=cam["name"],
                        motion_score=motion,
                        matched_rules=[],
                        severity="pending",
                        summary="Motion captured — queued for idle batch review (click Analyze Now anytime).",
                        latency_ms=0,
                        thumb_bytes=frame_bytes,
                        created_at=captured_at,
                    )
                self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
                return

            job = {
                "cam_id": cam_id,
                "frame_bytes": frame_bytes,
                "motion": motion,
                "audio_db": audio_db,
                "audio_triggered": audio_triggered,
                "captured_at": captured_at,
                "captured_ts": captured_ts,
            }
            with self._state_lock:
                pending = self._queued_by_cam.get(cam_id, 0)
                if pending >= 2:
                    self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
                    return
                try:
                    self._vlm_queue.put_nowait(job)
                    self._queued_by_cam[cam_id] = pending + 1
                except queue.Full:
                    self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
                    return
        finally:
            with self._state_lock:
                self._capture_in_flight.discard(cam_id)

    def _process_vlm_job(self, job: dict[str, Any]) -> dict[str, Any]:
        cam_id = str(job["cam_id"])
        cam = self.store.get_camera(cam_id)
        if not cam or not cam.get("enabled"):
            return {"ok": False, "skipped": True}
        frame_bytes: bytes = job["frame_bytes"]
        motion: float = float(job["motion"])
        audio_db: float | None = job.get("audio_db")
        audio_triggered: bool = bool(job.get("audio_triggered"))
        captured_at: str = str(job.get("captured_at") or _utc_now_iso())
        captured_ts: float = float(job.get("captured_ts") or time.time())

        try:
            verdict = evaluate_frame_rules(self.hub_url, frame_bytes, cam["rules"], camera_name=cam["name"])
        except Exception as exc:
            self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
            if audio_triggered and audio_db is not None:
                audio_rule = f"Loud sound detected ({audio_db:.1f} dBFS)"
                ev = self.store.add_event(
                    camera_id=cam_id,
                    camera_name=cam["name"],
                    motion_score=motion,
                    matched_rules=[audio_rule],
                    severity="alert",
                    summary=f"Sound spike detected at {audio_db:.1f} dBFS (visual AI paused).",
                    latency_ms=0,
                    thumb_bytes=frame_bytes,
                    created_at=captured_at,
                )
                self._mark_alert_cooldown(cam_id, [audio_rule], captured_ts)
                self._capture_alert_clip_async(
                    ev["id"],
                    cam["source_type"],
                    cam["source_url"],
                    duration_sec=self.store.get_settings()["clip_duration_sec"],
                    cam_id=cam_id,
                    include_audio=bool(cam.get("audio_alerts_enabled")),
                )
                if cam.get("auto_save_kb"):
                    self._auto_save_kb_async(ev["id"])
                self._fire_webhook(cam.get("webhook_url", ""), ev, thumb_bytes=frame_bytes)
                return {
                    "ok": True,
                    "checked_vlm": False,
                    "ai_paused": True,
                    "ai_reason": scrub_credentials_in_text(str(exc)),
                    "motion_score": motion,
                    "audio_db": audio_db,
                    "event": ev,
                }
            paused_msg = (
                "Motion detected (AI rules paused — no vision model active)."
                if motion >= float(cam["motion_threshold"])
                else "Live snapshot captured (AI rules paused — no vision model active)."
            )
            ev = self.store.add_event(
                camera_id=cam_id,
                camera_name=cam["name"],
                motion_score=motion,
                matched_rules=[],
                severity="info",
                summary=paused_msg,
                latency_ms=0,
                thumb_bytes=frame_bytes,
                created_at=captured_at,
            )
            return {
                "ok": True,
                "checked_vlm": False,
                "ai_paused": True,
                "ai_reason": scrub_credentials_in_text(str(exc)),
                "motion_score": motion,
                "audio_db": audio_db,
                "event": ev,
            }

        if audio_triggered and audio_db is not None:
            audio_rule = f"Loud sound detected ({audio_db:.1f} dBFS)"
            matched = list(verdict.get("matched_rules") or [])
            if audio_rule not in matched:
                matched.append(audio_rule)
            verdict["matched_rules"] = matched
            verdict["severity"] = "alert"
            verdict["summary"] = f"Sound spike ({audio_db:.1f} dBFS). {verdict.get('summary') or ''}".strip()

        self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
        if verdict["severity"] == "alert" and self._is_alert_suppressed_by_cooldown(cam_id, verdict["matched_rules"], captured_ts, float(cam["cooldown_sec"])):
            return {"ok": True, "checked_vlm": True, "motion_score": motion, "audio_db": audio_db, "suppressed_cooldown": True, "verdict": verdict}

        ev = self.store.add_event(
            camera_id=cam_id,
            camera_name=cam["name"],
            motion_score=motion,
            matched_rules=verdict["matched_rules"],
            severity=verdict["severity"],
            summary=verdict["summary"],
            latency_ms=verdict["latency_ms"],
            thumb_bytes=frame_bytes,
            created_at=captured_at,
        )
        if verdict["severity"] == "alert":
            self._mark_alert_cooldown(cam_id, verdict["matched_rules"], captured_ts)
            self._capture_alert_clip_async(
                ev["id"],
                cam["source_type"],
                cam["source_url"],
                duration_sec=self.store.get_settings()["clip_duration_sec"],
                cam_id=cam_id,
                include_audio=bool(cam.get("audio_alerts_enabled")),
            )
            if cam.get("auto_save_kb"):
                self._auto_save_kb_async(ev["id"])
            self._fire_webhook(cam.get("webhook_url", ""), ev, thumb_bytes=frame_bytes)
        return {"ok": True, "checked_vlm": True, "motion_score": motion, "audio_db": audio_db, "event": ev}

    def _vlm_worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._vlm_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            cam_id = str(job.get("cam_id") or "")
            try:
                self._process_vlm_job(job)
            except Exception:
                pass
            finally:
                with self._state_lock:
                    rem = self._queued_by_cam.get(cam_id, 0) - 1
                    if rem <= 0:
                        self._queued_by_cam.pop(cam_id, None)
                    else:
                        self._queued_by_cam[cam_id] = rem
                try:
                    self._vlm_queue.task_done()
                except Exception:
                    pass

    def start_poller(self) -> None:
        if self._thread is not None:
            return

        def _loop() -> None:
            last_ring_sync = 0.0
            while not self._stop.is_set():
                now = time.time()
                cams = self.store.list_cameras()
                if (now - last_ring_sync) >= 3.0:
                    last_ring_sync = now
                    try:
                        pre_sec = int(self.store.get_settings().get("pre_buffer_sec", 10))
                        self._ring_manager.sync_cameras(cams, pre_sec)
                    except Exception:
                        pass
                for cam in cams:
                    if self._stop.is_set():
                        break
                    if not cam.get("enabled"):
                        continue
                    cam_id = cam["id"]
                    with self._state_lock:
                        if cam_id in self._recording_cams or cam_id in self._capture_in_flight:
                            continue
                    if (now - float(cam.get("last_check_ts") or 0)) < float(cam.get("interval_sec") or DEFAULT_INTERVAL_SEC):
                        continue
                    with self._state_lock:
                        self._capture_in_flight.add(cam_id)
                    try:
                        self._capture_pool.submit(self._capture_and_enqueue, cam_id)
                    except RuntimeError:
                        with self._state_lock:
                            self._capture_in_flight.discard(cam_id)
                try:
                    batch_min = int(self.store.get_settings().get("batch_interval_min", 15))
                    if (now - self._last_batch_ts) >= max(300, batch_min * 60):
                        if self._vlm_queue.empty() and self.store.count_pending_events() > 0:
                            self._last_batch_ts = now
                            threading.Thread(
                                target=self.run_pending_batch,
                                kwargs={"max_events": 25, "require_idle": True},
                                daemon=True,
                            ).start()
                except Exception:
                    pass
                time.sleep(1.0)

        self._vlm_thread = threading.Thread(target=self._vlm_worker_loop, daemon=True)
        self._vlm_thread.start()
        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop_poller(self) -> None:
        self._stop.set()
        self._ring_manager.stop_all()
        try:
            self._capture_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _fire_webhook(self, url: str, event: dict[str, Any], thumb_bytes: bytes | None = None) -> None:
        if not url:
            return

        def _send() -> None:
            try:
                send_webhook_notification(url, event, thumb_bytes=thumb_bytes, timeout=8.0)
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()

    def check_camera(self, cam_id: str, force: bool = False) -> dict[str, Any]:
        cam = self.store.get_camera(cam_id)
        if not cam:
            raise KeyError("Camera not found.")
        with self._state_lock:
            cursor = self._clip_cursors.get(cam_id, 0)
            prev_bytes = self._prev_frames.get(cam_id)
        audio_db_holder: list[float | None] = [None]
        audio_thread: threading.Thread | None = None
        if cam.get("audio_alerts_enabled") and cam["source_type"] in {"rtsp", "webcam"}:
            src_type_for_audio = cam["source_type"]
            src_url_for_audio = cam["source_url"]
            audio_dur = min(4.5, max(2.0, float(cam.get("interval_sec") or DEFAULT_INTERVAL_SEC) - 0.5))

            def _sample_audio() -> None:
                try:
                    audio_db_holder[0] = sample_rtsp_audio_db(src_type_for_audio, src_url_for_audio, duration_sec=audio_dur)
                except Exception:
                    audio_db_holder[0] = None

            audio_thread = threading.Thread(target=_sample_audio, daemon=True)
            audio_thread.start()

        try:
            frame_bytes, next_cursor = grab_frame_from_source(cam["source_type"], cam["source_url"], clip_cursor=cursor)
        except Exception as exc:
            if audio_thread is not None:
                audio_thread.join(timeout=8.5)
            self.store.record_camera_status(cam_id, 0.0, last_error=str(exc), last_audio_db=audio_db_holder[0])
            return {"ok": False, "error": str(exc)}

        if audio_thread is not None:
            audio_thread.join(timeout=8.5)
        audio_db: float | None = audio_db_holder[0]

        motion = compute_motion_score(prev_bytes, frame_bytes)
        with self._state_lock:
            self._prev_frames[cam_id] = frame_bytes
            self._snapshot_cache[cam_id] = (time.monotonic(), frame_bytes)
            self._clip_cursors[cam_id] = next_cursor

        audio_threshold = float(cam.get("audio_threshold_db", DEFAULT_AUDIO_THRESHOLD_DB))
        audio_triggered = audio_db is not None and audio_db >= audio_threshold

        if not force and motion < float(cam["motion_threshold"]) and not audio_triggered:
            self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
            return {"ok": True, "checked_vlm": False, "motion_score": motion, "audio_db": audio_db}

        try:
            verdict = evaluate_frame_rules(self.hub_url, frame_bytes, cam["rules"], camera_name=cam["name"])
        except Exception as exc:
            self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
            if audio_triggered and audio_db is not None:
                audio_rule = f"Loud sound detected ({audio_db:.1f} dBFS)"
                ev = self.store.add_event(
                    camera_id=cam_id,
                    camera_name=cam["name"],
                    motion_score=motion,
                    matched_rules=[audio_rule],
                    severity="alert",
                    summary=f"Sound spike detected at {audio_db:.1f} dBFS (visual AI paused).",
                    latency_ms=0,
                    thumb_bytes=frame_bytes,
                )
                self._mark_alert_cooldown(cam_id, [audio_rule], time.time())
                self._capture_alert_clip_async(
                    ev["id"],
                    cam["source_type"],
                    cam["source_url"],
                    duration_sec=self.store.get_settings()["clip_duration_sec"],
                    cam_id=cam_id,
                    include_audio=bool(cam.get("audio_alerts_enabled")),
                )
                if cam.get("auto_save_kb"):
                    self._auto_save_kb_async(ev["id"])
                self._fire_webhook(cam.get("webhook_url", ""), ev, thumb_bytes=frame_bytes)
                return {
                    "ok": True,
                    "checked_vlm": False,
                    "ai_paused": True,
                    "ai_reason": scrub_credentials_in_text(str(exc)),
                    "motion_score": motion,
                    "audio_db": audio_db,
                    "event": ev,
                }
            paused_msg = (
                "Motion detected (AI rules paused — no vision model active)."
                if motion >= float(cam["motion_threshold"])
                else "Live snapshot captured (AI rules paused — no vision model active)."
            )
            ev = self.store.add_event(
                camera_id=cam_id,
                camera_name=cam["name"],
                motion_score=motion,
                matched_rules=[],
                severity="info",
                summary=paused_msg,
                latency_ms=0,
                thumb_bytes=frame_bytes,
            )
            return {
                "ok": True,
                "checked_vlm": False,
                "ai_paused": True,
                "ai_reason": scrub_credentials_in_text(str(exc)),
                "motion_score": motion,
                "audio_db": audio_db,
                "event": ev,
            }

        if audio_triggered and audio_db is not None:
            audio_rule = f"Loud sound detected ({audio_db:.1f} dBFS)"
            matched = list(verdict.get("matched_rules") or [])
            if audio_rule not in matched:
                matched.append(audio_rule)
            verdict["matched_rules"] = matched
            verdict["severity"] = "alert"
            verdict["summary"] = f"Sound spike ({audio_db:.1f} dBFS). {verdict.get('summary') or ''}".strip()

        self.store.record_camera_status(cam_id, motion, last_error="", last_audio_db=audio_db)
        now = time.time()
        if verdict["severity"] == "alert" and not force and self._is_alert_suppressed_by_cooldown(cam_id, verdict["matched_rules"], now, float(cam["cooldown_sec"])):
            return {"ok": True, "checked_vlm": True, "motion_score": motion, "audio_db": audio_db, "suppressed_cooldown": True, "verdict": verdict}

        ev = self.store.add_event(
            camera_id=cam_id,
            camera_name=cam["name"],
            motion_score=motion,
            matched_rules=verdict["matched_rules"],
            severity=verdict["severity"],
            summary=verdict["summary"],
            latency_ms=verdict["latency_ms"],
            thumb_bytes=frame_bytes,
        )
        if verdict["severity"] == "alert":
            self._mark_alert_cooldown(cam_id, verdict["matched_rules"], now)
            self._capture_alert_clip_async(
                ev["id"],
                cam["source_type"],
                cam["source_url"],
                duration_sec=self.store.get_settings()["clip_duration_sec"],
                cam_id=cam_id,
                include_audio=bool(cam.get("audio_alerts_enabled")),
            )
            if cam.get("auto_save_kb"):
                self._auto_save_kb_async(ev["id"])
            self._fire_webhook(cam.get("webhook_url", ""), ev, thumb_bytes=frame_bytes)
        return {"ok": True, "checked_vlm": True, "motion_score": motion, "audio_db": audio_db, "event": ev}

    def analyze_clip(
        self,
        video_bytes: bytes,
        suffix: str,
        rules: list[str],
        camera_name: str = "Clip Scan",
        motion_threshold: float = DEFAULT_MOTION_THRESHOLD,
        sample_frames: int = 6,
    ) -> dict[str, Any]:
        duration, frames = extract_clip_frames(video_bytes, suffix=suffix, sample_frames=sample_frames)
        clean_rules = _normalize_rules(rules)
        prev_bytes: bytes | None = None
        frames_with_motion = 0
        alerts_triggered = 0
        events: list[dict[str, Any]] = []
        for ts, fbytes in frames:
            motion = compute_motion_score(prev_bytes, fbytes)
            prev_bytes = fbytes
            if motion < float(motion_threshold):
                continue
            frames_with_motion += 1
            verdict = evaluate_frame_rules(self.hub_url, fbytes, clean_rules, camera_name=f"{camera_name} @ {ts:.1f}s")
            summary = f"[{ts:.1f}s] {verdict['summary']}"
            ev = self.store.add_event(
                camera_id="clip-scan",
                camera_name=camera_name,
                motion_score=motion,
                matched_rules=verdict["matched_rules"],
                severity=verdict["severity"],
                summary=summary,
                latency_ms=verdict["latency_ms"],
                thumb_bytes=fbytes,
            )
            if verdict["severity"] == "alert":
                alerts_triggered += 1
            events.append(ev)
        return {
            "ok": True,
            "duration_sec": duration,
            "frames_scanned": len(frames),
            "frames_with_motion": frames_with_motion,
            "alerts_triggered": alerts_triggered,
            "events": events,
        }

    def save_event_to_kb(self, ev_id: str, auth_header: str = "") -> tuple[int, dict[str, Any]]:
        ev = self.store.get_event(ev_id)
        if not ev:
            return 404, {"ok": False, "error": "Event not found."}
        if not self.control_hub_url:
            return 502, {"ok": False, "error": "Knowledge Vault Hub is not configured."}
        note_id = f"watch-{ev['id']}"
        rules_text = ", ".join(ev["matched_rules"]) if ev["matched_rules"] else "None"
        title = f"Watch Alert ({ev['camera_name']}): {ev['summary'][:48]}"
        content = "\n".join([
            f"Camera: {ev['camera_name']}",
            f"Time: {ev['created_at']}",
            f"Severity: {ev['severity']}",
            f"Matched rules: {rules_text}",
            "",
            ev["summary"],
        ])
        headers = {"Authorization": auth_header} if auth_header else None
        try:
            resp = _http_post_json(
                f"{self.control_hub_url.rstrip('/')}/api/v1/kb/note",
                {
                    "note_id": note_id,
                    "title": title,
                    "content": content,
                    "recorded_at": ev["created_at"],
                    "source": "ramdeck_watch",
                    "force": True,
                },
                timeout=90.0,
                headers=headers,
            )
            self.store.mark_event_saved_kb(ev_id)
            return 200, {
                "ok": True,
                "note_id": str(resp.get("note_id") or note_id),
                "chunks": int(resp.get("chunks") or 0),
            }
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:260]
            return 502, {"ok": False, "error": f"Knowledge Vault HTTP {exc.code}: {body}"}
        except Exception as exc:
            return 502, {"ok": False, "error": f"Could not reach Knowledge Vault: {exc}"}

    def record_camera_clip_event(self, cam_id: str, duration_sec: int | None = None, analyze: bool = True) -> tuple[int, dict[str, Any]]:
        cam = self.store.get_camera(cam_id)
        if not cam:
            return 404, {"ok": False, "error": "Camera not found."}
        if cam["source_type"] not in {"rtsp", "webcam"}:
            return 400, {"ok": False, "error": "On-demand video clip recording requires an RTSP or USB webcam stream."}
        settings = self.store.get_settings()
        dur = max(3, min(30, int(duration_sec or settings["clip_duration_sec"])))
        pre_sec = int(settings.get("pre_buffer_sec", 10))
        try:
            thumb_bytes = self.get_live_snapshot(cam_id, max_age_sec=0.0)
        except Exception as exc:
            return 502, {"ok": False, "error": scrub_credentials_in_text(f"Could not grab snapshot: {exc}")}
        temp_id = uuid.uuid4().hex[:12]
        clip_name = f"{temp_id}.mp4"
        clip_path = self.store.clips_dir / clip_name
        recorded = False
        if cam["source_type"] == "rtsp" and pre_sec > 0 and self._ring_manager.has_warm_segments(cam_id):
            recorded = self._ring_manager.capture_before_after_clip(
                cam_id, clip_path, pre_sec=pre_sec, post_sec=dur
            )
        if not recorded:
            recorded = (
                record_rtsp_clip(cam["source_url"], clip_path, duration_sec=dur, include_audio=bool(cam.get("audio_alerts_enabled")))
                if cam["source_type"] == "rtsp"
                else record_webcam_clip(cam["source_url"], clip_path, duration_sec=dur, include_audio=bool(cam.get("audio_alerts_enabled")))
            )
        if not recorded:
            return 502, {"ok": False, "error": "Could not record MP4 clip from the camera stream."}
        matched: list[str] = []
        severity = "info"
        latency_ms = 0
        summary = f"Manual {dur}s clip recorded."
        if analyze:
            try:
                verdict = evaluate_frame_rules(self.hub_url, thumb_bytes, cam["rules"], camera_name=cam["name"])
                matched = verdict["matched_rules"]
                severity = verdict["severity"]
                latency_ms = verdict["latency_ms"]
                summary = f"[{dur}s clip] {verdict['summary']}"
            except Exception:
                summary = f"Manual {dur}s clip recorded (AI rules paused)."
        ev = self.store.add_event(
            camera_id=cam_id,
            camera_name=cam["name"],
            motion_score=0.0,
            matched_rules=matched,
            severity=severity,
            summary=summary,
            latency_ms=latency_ms,
            thumb_bytes=thumb_bytes,
        )
        final_clip = f"{ev['id']}.mp4"
        clip_path.replace(self.store.clips_dir / final_clip)
        self.store.set_event_clip(ev["id"], final_clip)
        updated = self.store.get_event(ev["id"]) or ev
        return 200, {"ok": True, "event": updated}

    def ask_live_cameras(self, question: str, camera_id: str = "") -> tuple[int, dict[str, Any]]:
        clean_q = str(question or "").strip()
        if not clean_q:
            return 400, {"ok": False, "error": "Type a question to ask your live cameras."}
        vlm_ok, _mid, ai_reason = probe_vlm_endpoint(self.hub_url, self.control_hub_url)
        if not vlm_ok:
            return 422, {"ok": False, "error": ai_reason or "Load a vision model to ask questions across your live cameras."}
        all_cams = self.store.list_cameras()
        if camera_id:
            target = [c for c in all_cams if c["id"] == camera_id]
            if not target:
                return 404, {"ok": False, "error": "Camera not found."}
        else:
            target = [c for c in all_cams if c.get("enabled")][:4] or all_cams[:4]
        if not target:
            return 400, {"ok": False, "error": "Add a camera first before asking questions."}
        used_cams: list[dict[str, str]] = []
        per_cam_answers: list[str] = []
        t0 = time.monotonic()
        for c in target:
            try:
                raw = self.get_live_snapshot(c["id"], max_age_sec=3.0)
                resized = _normalize_jpeg_bytes(raw, max_edge=960, quality=80)
                b64 = base64.b64encode(resized).decode("ascii")
            except Exception:
                continue
            payload = {
                "model": _mid or "default",
                "messages": [{
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"You are viewing one live home security camera labeled '{c['name']}'. "
                                "Answer the homeowner's question ONLY about what is clearly visible in this single frame, "
                                "in 1 crisp plain-English sentence. Never guess or invent cars, people, or packages; "
                                "if glare, shadows, or dark areas are unclear, say clearly that nothing is confirmed.\n\n"
                                f"Question: {clean_q}"
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                }],
                "max_tokens": 90,
                "temperature": 0.1,
            }
            try:
                resp = _http_post_json(f"{self.hub_url.rstrip('/')}/v1/chat/completions", payload, timeout=60.0)
                cam_ans = str((((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or "").strip()
                if cam_ans:
                    per_cam_answers.append(f"{c['name']}: {cam_ans}")
                    used_cams.append({"id": c["id"], "name": c["name"], "snapshot_url": f"api/cameras/{c['id']}/snapshot"})
            except Exception:
                continue
        if not used_cams:
            return 502, {"ok": False, "error": "Could not capture a live frame from any camera."}
        answer = "\n".join(per_cam_answers) if len(per_cam_answers) > 1 else per_cam_answers[0]
        return 200, {
            "ok": True,
            "question": clean_q,
            "answer": answer,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "cameras": used_cams,
        }

    def generate_daily_briefing(self, limit: int = 30) -> tuple[int, dict[str, Any]]:
        events = self.store.list_events(limit=max(5, min(60, int(limit or 30))))
        if not events:
            return 200, {"ok": True, "ai_used": False, "event_count": 0, "briefing": "No camera activity has been logged yet."}
        counts_by_cam: dict[str, int] = {}
        alerts = 0
        for ev in events:
            counts_by_cam[ev["camera_name"]] = counts_by_cam.get(ev["camera_name"], 0) + 1
            if ev.get("severity") == "alert":
                alerts += 1
        fallback_lines = [
            f"Reviewed {len(events)} recent event(s) ({alerts} alert(s)).",
            "Activity by camera: " + ", ".join(f"{k} ({v})" for k, v in sorted(counts_by_cam.items())) + ".",
        ]
        alert_items = [e for e in events if e.get("severity") == "alert"][:5]
        for ae in alert_items:
            fallback_lines.append(f"Alert — {ae['camera_name']}: {ae['summary']}")
        fallback = "\n".join(fallback_lines)

        vlm_ok, mid, _reason = probe_vlm_endpoint(self.hub_url, self.control_hub_url)
        if not vlm_ok:
            return 200, {"ok": True, "ai_used": False, "event_count": len(events), "alert_count": alerts, "briefing": fallback}

        event_text = "\n".join(
            f"- [{ev['created_at']}] {ev['camera_name']} ({ev['severity']}): {ev['summary']}"
            for ev in events[:30]
        )
        payload = {
            "model": mid or "default",
            "messages": [{
                "role": "user",
                "content": (
                    "Write a calm, clear 3 to 4 bullet plain-English home security briefing from these camera logs. "
                    "Highlight any real alerts first, note which cameras were quiet, and stay strictly factual.\n\n"
                    f"{event_text}"
                ),
            }],
            "max_tokens": 220,
            "temperature": 0.2,
        }
        try:
            resp = _http_post_json(f"{self.hub_url.rstrip('/')}/v1/chat/completions", payload, timeout=60.0)
            briefing = str((((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or "").strip()
            return 200, {
                "ok": True,
                "ai_used": bool(briefing),
                "event_count": len(events),
                "alert_count": alerts,
                "briefing": briefing or fallback,
            }
        except Exception:
            return 200, {"ok": True, "ai_used": False, "event_count": len(events), "alert_count": alerts, "briefing": fallback}

    def save_note_to_kb(self, title: str, content: str, auth_header: str = "") -> tuple[int, dict[str, Any]]:
        clean_body = str(content or "").strip()
        if not clean_body:
            return 400, {"ok": False, "error": "Nothing to save yet."}
        if not self.control_hub_url:
            return 502, {"ok": False, "error": "Knowledge Vault Hub is not configured."}
        note_id = f"watch-note-{uuid.uuid4().hex[:10]}"
        headers = {"Authorization": auth_header} if auth_header else None
        try:
            resp = _http_post_json(
                f"{self.control_hub_url.rstrip('/')}/api/v1/kb/note",
                {
                    "note_id": note_id,
                    "title": str(title or "Home Watch Note")[:90],
                    "content": clean_body,
                    "recorded_at": _utc_now_iso(),
                    "source": "ramdeck_watch",
                    "force": True,
                },
                timeout=90.0,
                headers=headers,
            )
            return 200, {"ok": True, "note_id": str(resp.get("note_id") or note_id), "chunks": int(resp.get("chunks") or 0)}
        except Exception as exc:
            return 502, {"ok": False, "error": scrub_credentials_in_text(f"Could not save to Knowledge Vault: {exc}")}


def _start_hub_registration_loop(register_hub_url: str, app_id: str, upstream_url: str, title: str, description: str) -> None:
    base = (register_hub_url or "").strip().rstrip("/")
    if not base:
        return
    payload = json.dumps({
        "app_id": app_id,
        "upstream_url": upstream_url,
        "title": title,
        "description": description,
        "node_name": socket.gethostname(),
    }).encode("utf-8")

    def _loop() -> None:
        while True:
            try:
                req = urllib.request.Request(
                    f"{base}/api/v1/vision/register",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3.0) as _resp:
                    pass
            except Exception:
                pass
            time.sleep(60.0)

    threading.Thread(target=_loop, daemon=True).start()


WEB_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RAMDeck Private Watch</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%23080d16'/%3E%3Ccircle cx='16' cy='16' r='8' fill='%2310b981'/%3E%3C/svg%3E">
<style>
:root {
  color-scheme: dark;
  --bg: #080d16;
  --panel: #101726;
  --panel-2: #162033;
  --line: #24324a;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #10b981;
  --accent-ink: #032219;
  --warn: #fbbf24;
  --danger: #f87171;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  max-width: 100%;
  overflow-x: hidden;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}
.wrap { max-width: 1140px; width: 100%; margin: 0 auto; padding: 20px 18px 56px; overflow-x: hidden; }
.topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.brand { min-width: 0; max-width: 100%; }
.brand h1 { margin: 0; font-size: 22px; font-weight: 700; letter-spacing: -0.02em; }
.brand p { margin: 3px 0 0; color: var(--muted); font-size: 13px; }
.top-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; max-width: 100%; min-width: 0; }
.status-label { display: inline-flex; align-items: center; gap: 7px; font-size: 13px; color: var(--muted); max-width: 100%; min-width: 0; }
.status-label #statusText { overflow-wrap: anywhere; }
.status-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--warn); flex-shrink: 0; }
.status-label.ok { color: #6ee7b7; }
.status-label.ok .status-dot { background: var(--accent); box-shadow: 0 0 8px rgba(16, 185, 129, 0.7); }
.status-label.warn { color: #fcd34d; }
.ai-banner {
  background: rgba(245, 158, 11, 0.1);
  border: 1px solid rgba(245, 158, 11, 0.35);
  border-radius: 12px;
  padding: 12px 14px;
  margin-bottom: 14px;
  display: none;
  gap: 8px;
  flex-direction: column;
}
.ai-banner.show { display: flex; }
.ai-banner-title { font-size: 13.5px; font-weight: 700; color: #fde68a; }
.ai-banner-text { font-size: 13px; color: #e2e8f0; }
.tabs {
  display: flex;
  gap: 6px;
  border-bottom: 1px solid var(--line);
  margin-bottom: 18px;
  overflow-x: auto;
}
.tab-btn {
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  border-radius: 0;
  color: var(--muted);
  padding: 10px 14px;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.tab-btn:hover { color: var(--text); }
.tab-btn.active { color: var(--text); border-bottom-color: var(--accent); }
.tab-count { font-size: 11px; font-weight: 700; color: #fde68a; }
.tab-pane { display: none; }
.tab-pane.active { display: block; }
.card {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 16px;
  margin-bottom: 16px;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.card-head h2 { margin: 0; font-size: 16px; font-weight: 700; }
.sub-muted { color: var(--muted); font-size: 12.5px; }
button, .file-btn, a.btn-link {
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text);
  border-radius: 9px;
  padding: 8px 13px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  text-decoration: none;
  white-space: nowrap;
}
button:hover, .file-btn:hover, a.btn-link:hover { border-color: #3b4f73; }
button.primary { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }
button.primary:hover { filter: brightness(1.06); }
button.danger { color: #fecaca; border-color: rgba(248, 113, 113, 0.35); background: rgba(248, 113, 113, 0.08); }
button.mini { padding: 6px 10px; font-size: 12px; }
button:disabled { opacity: 0.45; cursor: not-allowed; }
input, select, textarea {
  width: 100%;
  background: #0b1220;
  color: var(--text);
  border: 1px solid var(--line);
  border-radius: 9px;
  padding: 8px 11px;
  font-size: 13.5px;
  font-family: inherit;
}
input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); }
label.field { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--muted); }
label.check-inline { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); cursor: pointer; }
label.check-inline input { width: auto; }
.ask-bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.ask-bar select { width: 175px; flex-shrink: 0; }
.ask-bar input { flex: 1; min-width: 220px; }
.quick-prompts { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.chip-btn {
  padding: 5px 10px;
  font-size: 12px;
  font-weight: 500;
  border-radius: 999px;
  background: #0e1627;
  color: #cbd5e1;
  border: 1px solid var(--line);
  cursor: pointer;
}
.chip-btn:hover { border-color: var(--accent); color: var(--text); }
.chip-btn.selected { background: rgba(16, 185, 129, 0.16); border-color: rgba(16, 185, 129, 0.55); color: #6ee7b7; }
.answer-box {
  margin-top: 12px;
  background: #0b1220;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
  display: none;
}
.answer-box.show { display: block; }
.answer-text { font-size: 14px; line-height: 1.5; white-space: pre-wrap; }
.answer-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 10px;
  font-size: 12px;
  color: var(--muted);
}
.live-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.cam-card {
  background: #0b1220;
  border: 1px solid var(--line);
  border-radius: 12px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.cam-media { position: relative; cursor: pointer; background: #050910; aspect-ratio: 16 / 9; }
.cam-media img { width: 100%; height: 100%; object-fit: cover; display: block; }
.cam-placeholder {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 16px;
  font-size: 13px;
  color: var(--muted);
  background: #070c16;
}
.cam-title-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.cam-name-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #f8fafc;
  font-size: 13.5px;
  font-weight: 700;
}
.live-dot { width: 7px; height: 7px; border-radius: 50%; background: #10b981; flex-shrink: 0; }
.live-dot.paused { background: #94a3b8; }
.cam-state-tag {
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}
.cam-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 9px; flex: 1; }
.cam-rules-line {
  font-size: 12.5px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cam-actions { display: flex; gap: 6px; flex-wrap: nowrap; margin-top: auto; }
.cam-actions button { flex: 1; min-width: 0; padding: 6px 8px; font-size: 12px; }
.note { font-size: 13px; margin-top: 10px; color: #6ee7b7; display: none; }
.note.show { display: block; }
.note.err { color: #fca5a5; }
.filter-bar {
  display: grid;
  grid-template-columns: minmax(180px, 1.5fr) 155px 150px auto;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}
.filter-seg { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.events-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.event-card {
  background: #0b1220;
  border: 1px solid var(--line);
  border-radius: 12px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.event-card-media { position: relative; background: #050910; aspect-ratio: 16 / 9; }
.event-card-media img, .event-card-media video { width: 100%; height: 100%; object-fit: cover; display: block; }
.event-card-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; flex: 1; }
.event-meta { color: var(--muted); font-size: 11.5px; }
.event-alert { color: var(--warn); font-size: 12px; font-weight: 700; }
.event-title { font-size: 13.5px; font-weight: 600; line-height: 1.4; }
.event-actions { display: flex; gap: 6px; flex-wrap: wrap; margin-top: auto; padding-top: 4px; }
.pagination-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  font-size: 13px;
  color: var(--muted);
}
.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.grid-3 { display: grid; grid-template-columns: 1.4fr 0.7fr 0.6fr; gap: 10px; }
.span-2 { grid-column: 1 / -1; }
.stat-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 12px 0; }
.stat-box { background: #0b1220; border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; }
.stat-label { font-size: 11.5px; color: var(--muted); }
.stat-val { font-size: 16px; font-weight: 700; margin-top: 3px; }
.model-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 0;
  border-top: 1px solid var(--line);
}
.model-row:first-child { border-top: none; }
.cap-table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }
.cap-table th, .cap-table td { text-align: left; padding: 8px 6px; border-top: 1px solid var(--line); }
.cap-table th { color: var(--muted); font-weight: 600; border-top: none; }
.modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(2, 6, 14, 0.78);
  display: none;
  align-items: center;
  justify-content: center;
  padding: 12px;
  z-index: 100;
  max-width: 100vw;
  overflow-x: hidden;
}
.modal-backdrop.show { display: flex; }
.modal {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 14px;
  width: 100%;
  min-width: 0;
  max-width: min(680px, 100%);
  max-height: 92vh;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 16px;
}
.modal.wide { max-width: min(880px, 100%); }
.modal-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
.modal-head h3 { margin: 0; font-size: 16px; min-width: 0; overflow-wrap: anywhere; }
.source-picker { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-bottom: 12px; }
.src-btn {
  padding: 10px;
  text-align: left;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  background: #0b1220;
  white-space: normal;
}
.src-btn.active { border-color: var(--accent); background: rgba(16, 185, 129, 0.12); }
.src-btn strong { font-size: 12.5px; color: var(--text); }
.src-btn span { font-size: 11px; font-weight: 400; color: var(--muted); }
.helper-box {
  background: #0b1220;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px;
  margin-bottom: 12px;
}
.preview-box {
  margin-top: 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  overflow: hidden;
  display: none;
  background: #050910;
}
.preview-box.show { display: block; }
.preview-box img { width: 100%; max-height: 240px; object-fit: cover; display: block; }
.active-rules { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0 10px; }
.rule-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: rgba(16, 185, 129, 0.14);
  border: 1px solid rgba(16, 185, 129, 0.4);
  color: #a7f3d0;
  font-size: 12.5px;
  padding: 4px 8px;
  border-radius: 7px;
}
.rule-item button { background: transparent; border: none; color: #a7f3d0; padding: 0 2px; font-size: 14px; line-height: 1; }
.lightbox-img { width: 100%; border-radius: 10px; border: 1px solid var(--line); background: #050910; display: block; }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 12px; }
.empty { color: var(--muted); font-size: 13.5px; padding: 14px 0 6px; }
.path-box {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  background: #0b1220;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 10px;
  word-break: break-all;
  color: #cbd5e1;
}
.guide-step { padding: 10px 0; border-top: 1px solid var(--line); }
.guide-step:first-child { border-top: none; }
.guide-step h4 { margin: 0 0 4px; font-size: 14px; }
.guide-step p { margin: 0; font-size: 13px; color: var(--muted); }
@media (max-width: 760px) {
  .live-grid, .events-grid, .grid-2, .grid-3, .source-picker { grid-template-columns: 1fr; }
  .filter-bar { grid-template-columns: 1fr; }
  .stat-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .ask-bar select { width: 100%; }
  .cam-actions { flex-wrap: wrap; }
  .model-row { flex-direction: column; align-items: flex-start; }
}
</style>
</head>
<body>
<div class="wrap">
  <header class="topbar">
    <div class="brand">
      <h1>RAMDeck Private Watch</h1>
      <p>Private home cameras, plain-English alerts, and searchable local history.</p>
    </div>
    <div class="top-actions">
      <div id="statusLabel" class="status-label">
        <span class="status-dot"></span>
        <span id="statusText">Checking Vision AI...</span>
      </div>
      <button id="openGuideBtn" class="mini" type="button">Setup Guide</button>
      <button id="openAddCamBtn" class="primary" type="button">+ Add Camera</button>
    </div>
  </header>

  <div id="aiBanner" class="ai-banner">
    <div class="ai-banner-title">Vision AI is paused — live cameras remain active</div>
    <div id="aiBannerText" class="ai-banner-text">Load a vision model to enable smart alerts, Ask Your Cameras, and Daily Briefings.</div>
    <div id="aiBannerActions" class="row" style="margin-top:0;"></div>
  </div>

  <nav class="tabs" role="tablist">
    <button class="tab-btn active" data-tab="live" type="button">Live Cameras</button>
    <button class="tab-btn" data-tab="events" type="button">Event Timeline <span id="alertCountBadge" class="tab-count"></span></button>
    <button class="tab-btn" data-tab="clip" type="button">Clip Scanner</button>
    <button class="tab-btn" data-tab="settings" type="button">Settings &amp; Storage</button>
  </nav>

  <section id="pane-live" class="tab-pane active">
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Ask Your Cameras</h2>
          <div class="sub-muted">Ask a question across your live camera feeds right now.</div>
        </div>
        <div id="askModelHint" class="sub-muted"></div>
      </div>
      <div class="ask-bar">
        <select id="askCamSelect" aria-label="Camera scope">
          <option value="">All Cameras</option>
        </select>
        <input id="askInput" type="text" placeholder="Any packages on the porch or cars in the driveway?">
        <button id="askBtn" class="primary" type="button" disabled title="Type a question first">Ask</button>
      </div>
      <div class="quick-prompts">
        <button class="chip-btn" type="button" data-q="Are there any packages left at the front door or porch?">Any packages?</button>
        <button class="chip-btn" type="button" data-q="Are there any vehicles parked or moving in the driveway?">Cars in driveway?</button>
        <button class="chip-btn" type="button" data-q="Does any door, gate, or garage appear open?">Any door open?</button>
        <button class="chip-btn" type="button" data-q="Give a quick 2-sentence status summary of every camera right now.">Summarize all cameras</button>
      </div>
      <div id="askFeedback" class="note"></div>
      <div id="askAnswerBox" class="answer-box">
        <div id="askAnswerText" class="answer-text"></div>
        <div class="answer-meta">
          <span id="askAnswerMeta"></span>
          <button id="saveAskKbBtn" class="mini" type="button">Save to KB</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2 id="liveHeading">Live Cameras</h2>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
          <label class="check-inline">
            <input id="autoRefreshToggle" type="checkbox">
            Auto-refresh (10s)
          </label>
          <button id="refreshAllLiveBtn" class="mini" type="button">Refresh All</button>
        </div>
      </div>
      <div id="liveFeedback" class="note" style="margin-top:0;margin-bottom:10px;"></div>
      <div id="liveGrid" class="live-grid"></div>
      <div id="liveEmpty" class="empty" style="display:none;">No cameras added yet. Click <strong>Setup Guide</strong> or <strong>+ Add Camera</strong> to connect a wired NVR, IP camera, or USB webcam.</div>
    </div>
  </section>

  <section id="pane-events" class="tab-pane">
    <div class="card">
      <div class="card-head">
        <h2>Event Timeline &amp; Clips</h2>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <button id="runBatchBtn" class="mini" type="button" disabled title="No queued motion snapshots waiting for AI review">Run Batch Now</button>
          <button id="dailyBriefBtn" class="mini" type="button">Daily Briefing</button>
        </div>
      </div>
      <div class="filter-bar">
        <input id="eventSearch" type="text" placeholder="Search summaries or rules (e.g. driveway, package)...">
        <select id="eventCamFilter" aria-label="Filter by camera">
          <option value="">All Cameras</option>
        </select>
        <input id="eventDateFilter" type="date" aria-label="Filter by date">
        <div class="filter-seg">
          <button id="filterAllBtn" class="primary mini" type="button">All</button>
          <button id="filterAlertBtn" class="mini" type="button">Alerts</button>
          <button id="filterPendingBtn" class="mini" type="button">Queued</button>
          <button id="filterClipsBtn" class="mini" type="button">Clips</button>
          <button id="clearFiltersBtn" class="mini" type="button">Reset</button>
        </div>
      </div>
      <div id="briefingBox" class="answer-box" style="margin-top:0;margin-bottom:12px;">
        <div id="briefingText" class="answer-text"></div>
        <div class="answer-meta">
          <span id="briefingMeta"></span>
          <button id="saveBriefKbBtn" class="mini" type="button">Save Briefing to KB</button>
        </div>
      </div>
      <div id="eventFeedback" class="note" style="margin-top:0;margin-bottom:10px;"></div>
      <div id="eventGrid" class="events-grid"></div>
      <div id="eventEmpty" class="empty" style="display:none;"></div>
      <div class="pagination-bar">
        <span id="pageSummary">Showing 0 events</span>
        <div style="display:flex;gap:8px;align-items:center;">
          <button id="prevPageBtn" class="mini" type="button" disabled>Previous</button>
          <span id="pageIndicator">Page 1 of 1</span>
          <button id="nextPageBtn" class="mini" type="button" disabled>Next</button>
        </div>
      </div>
    </div>
  </section>

  <section id="pane-clip" class="tab-pane">
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Clip Scanner</h2>
          <div class="sub-muted">Upload any MP4 or MOV clip to find motion frames and check them against plain-English rules.</div>
        </div>
      </div>
      <div class="grid-2">
        <label class="field">
          Camera label
          <input id="clipName" type="text" value="Uploaded Clip">
        </label>
        <label class="field">
          Watch rules (click presets below or edit)
          <input id="clipRules" type="text" value="Person at door, Package delivered, Vehicle in driveway">
        </label>
      </div>
      <div id="clipPresetRow" class="quick-prompts"></div>
      <div class="row">
        <label class="file-btn">
          Choose Video Clip
          <input id="clipFile" type="file" accept="video/*" style="display:none">
        </label>
        <button id="scanClipBtn" class="primary" type="button" disabled title="Choose a video clip first">Scan Clip</button>
        <span id="clipSelected" class="sub-muted">No clip selected</span>
      </div>
      <div id="clipFeedback" class="note"></div>
    </div>
  </section>

  <section id="pane-settings" class="tab-pane">
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Video &amp; Snapshot Storage</h2>
          <div class="sub-muted">See exactly where snapshots and alert clips live on your network and control disk retention.</div>
        </div>
      </div>
      <div class="grid-2">
        <label class="field">
          Storage computer (cluster node)
          <select id="storageNodeSelect"></select>
        </label>
        <label class="field">
          Active storage folder on current host
          <div id="storagePathBox" class="path-box">Loading...</div>
        </label>
        <label class="field">
          Pre-event buffer (RTSP)
          <select id="preBufferSelect">
            <option value="0">Off (trigger time onward)</option>
            <option value="5">5 seconds before alert</option>
            <option value="10">10 seconds before alert</option>
            <option value="15">15 seconds before alert</option>
          </select>
        </label>
        <label class="field">
          Alert clip length (after trigger)
          <select id="clipDurSelect">
            <option value="5">5 seconds</option>
            <option value="10">10 seconds</option>
            <option value="15">15 seconds</option>
            <option value="20">20 seconds</option>
            <option value="30">30 seconds</option>
          </select>
        </label>
        <label class="field">
          Keep latest events
          <select id="maxEventsSelect">
            <option value="100">100 events</option>
            <option value="200">200 events</option>
            <option value="500">500 events</option>
          </select>
        </label>
        <label class="field">
          Idle batch review interval
          <select id="batchIntervalSelect">
            <option value="5">Every 5 minutes</option>
            <option value="15">Every 15 minutes</option>
            <option value="30">Every 30 minutes</option>
            <option value="60">Every 60 minutes</option>
          </select>
        </label>
      </div>
      <div id="storageNodeNote" class="sub-muted" style="margin-top:8px;"></div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-label">Snapshots</div><div id="statThumbs" class="stat-val">0</div></div>
        <div class="stat-box"><div class="stat-label">Video Clips</div><div id="statClips" class="stat-val">0</div></div>
        <div class="stat-box"><div class="stat-label">Watch Folder Used</div><div id="statUsed" class="stat-val">0 MB</div></div>
        <div class="stat-box"><div class="stat-label">Drive Free Space</div><div id="statFree" class="stat-val">—</div></div>
      </div>
      <div class="row">
        <button id="saveStorageBtn" class="primary" type="button">Save Storage Settings</button>
        <button id="clearEventsBtn" class="danger" type="button">Clear All Events</button>
      </div>
      <div id="storageFeedback" class="note"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h2>Vision AI Model</h2>
          <div class="sub-muted">Live camera viewing always works. A vision model powers smart rule alerts, Ask Your Cameras, and summaries.</div>
        </div>
        <a id="openHubDashLink" class="btn-link mini" href="/dashboard/" target="_blank" rel="noopener noreferrer">Open Hub Dashboard ↗</a>
      </div>
      <div id="activeModelSummary" style="font-size:13.5px;margin-bottom:8px;">Checking model...</div>
      <table class="cap-table">
        <thead>
          <tr><th>Feature</th><th>Works without AI model?</th></tr>
        </thead>
        <tbody>
          <tr><td>Live 2×2 Camera Grid &amp; Lightbox</td><td>Yes — always active</td></tr>
          <tr><td>Manual &amp; motion snapshots and clip recording</td><td>Yes — always active</td></tr>
          <tr><td>Plain-English Rule Alerts &amp; Ask Your Cameras</td><td>Needs Vision AI model</td></tr>
          <tr><td>Daily Security Briefing</td><td>Uses Vision AI (basic count fallback when paused)</td></tr>
        </tbody>
      </table>
      <h3 style="font-size:14px;margin:16px 0 6px;">Recommended Vision Models</h3>
      <div id="recommendedModelsList"></div>
      <div id="modelFeedback" class="note"></div>
    </div>
  </section>
</div>

<div id="camModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="camModalTitle">
  <div class="modal">
    <div class="modal-head">
      <h3 id="camModalTitle">Add Camera</h3>
      <button id="closeCamModalBtn" class="mini" type="button">Close</button>
    </div>

    <div class="source-picker">
      <button type="button" class="src-btn active" data-src="rtsp">
        <strong>NVR / IP Camera</strong>
        <span>Wired RTSP stream</span>
      </button>
      <button type="button" class="src-btn" data-src="webcam">
        <strong>USB Webcam</strong>
        <span>Attached to this PC</span>
      </button>
      <button type="button" class="src-btn" data-src="snapshot">
        <strong>Snapshot / Clip</strong>
        <span>HTTP URL or file</span>
      </button>
    </div>

    <div id="rtspBuilder" class="helper-box">
      <div class="grid-2">
        <label class="field">
          Camera / NVR brand preset
          <select id="bBrand">
            <option value="hik">LTS / Hikvision / Annke</option>
            <option value="reolink">Reolink</option>
            <option value="tapo">TP-Link Tapo</option>
            <option value="dahua">Amcrest / Dahua / Lorex</option>
            <option value="custom">Custom RTSP URL</option>
          </select>
        </label>
        <label class="field">
          Camera name
          <input id="mCamName" type="text" placeholder="Front Door">
        </label>
      </div>
      <div id="rtspFields" class="grid-3" style="margin-top:8px;">
        <label class="field">
          IP address or host
          <input id="bHost" type="text" placeholder="camera.local">
        </label>
        <label class="field">
          RTSP port
          <input id="bPort" type="text" value="8554">
        </label>
        <label class="field">
          Channel #
          <input id="bChannel" type="number" min="1" max="16" value="1">
        </label>
      </div>
      <div id="rtspAuthFields" class="grid-2" style="margin-top:8px;">
        <label class="field">
          Username
          <input id="bUser" type="text" placeholder="ramdeck">
        </label>
        <label class="field">
          Password
          <input id="bPass" type="password" placeholder="Optional for new setup">
        </label>
      </div>
    </div>

    <div id="webcamBox" class="helper-box" style="display:none;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
        <span class="sub-muted">Plug a USB webcam into this computer and scan for attached devices.</span>
        <button id="detectWebcamsBtn" class="mini" type="button">Detect Webcams</button>
      </div>
      <select id="webcamSelect"></select>
      <div id="webcamNote" class="sub-muted" style="margin-top:6px;"></div>
    </div>

    <div class="grid-2">
      <label id="altNameWrap" class="field" style="display:none;">
        Camera name
        <input id="mCamNameAlt" type="text" placeholder="Desk Webcam">
      </label>
      <label id="altTypeWrap" class="field" style="display:none;">
        Source type
        <select id="mAltType">
          <option value="snapshot">HTTP Snapshot URL</option>
          <option value="clip">Local Video Clip Path</option>
        </select>
      </label>
      <label class="field span-2">
        Generated stream URL or device
        <input id="mCamUrl" type="text" placeholder="rtsp://user:password@camera.local:8554/Streaming/Channels/101">
        <span id="mCamUrlHint" class="sub-muted">Stored privately on this host. Passwords are always masked in API responses.</span>
      </label>
    </div>

    <div class="row" style="margin-top:10px;">
      <button id="testConnBtn" class="mini" type="button">Test Connection</button>
      <span id="testConnNote" class="sub-muted">Grab a live test frame before saving.</span>
    </div>
    <div id="testPreviewBox" class="preview-box">
      <img id="testPreviewImg" alt="Connection test preview">
    </div>

    <div style="margin-top:14px;">
      <div style="font-size:13px;font-weight:700;margin-bottom:4px;">Quick Scene Presets</div>
      <div class="sub-muted">One click sets matching watch rules, sensitivity and audio alerts.</div>
      <div id="mScenePresets" class="quick-prompts"></div>
    </div>

    <div style="margin-top:14px;">
      <div style="font-size:13px;font-weight:700;margin-bottom:4px;">Watch Rules (Plain English)</div>
      <div class="sub-muted">Click common rules below to toggle them, or type your own custom rule.</div>
      <div id="mPresetRules" class="quick-prompts"></div>
      <div id="mActiveRules" class="active-rules"></div>
      <div class="row" style="margin-top:6px;">
        <input id="mCustomRule" type="text" placeholder="Type a custom rule (e.g. Dog left outside, Gate open after 9pm)" style="flex:1;min-width:200px;">
        <button id="mAddRuleBtn" type="button">Add Rule</button>
      </div>
    </div>

    <div class="grid-2" style="margin-top:14px;">
      <label class="field">
        Check interval
        <select id="mCamInterval">
          <option value="5">Every 5 seconds</option>
          <option value="15">Every 15 seconds</option>
          <option value="30">Every 30 seconds</option>
          <option value="60">Every 60 seconds</option>
        </select>
      </label>
      <label class="field">
        Motion sensitivity
        <select id="mCamMotion">
          <option value="4">High (subtle movement)</option>
          <option value="8">Medium (recommended)</option>
          <option value="15">Low (major movement only)</option>
        </select>
      </label>
      <label class="field span-2">
        AI analysis mode
        <select id="mCamAiMode">
          <option value="realtime">Real-Time (instant alerts and Knowledge Vault sync)</option>
          <option value="batch_idle">Batch When Idle (caches motion frames, saves GPU)</option>
        </select>
      </label>
    </div>

    <div style="margin-top:14px;">
      <div style="font-size:13px;font-weight:700;margin-bottom:4px;">Audio Alerts (Optional &mdash; RTSP or USB Webcam Mic)</div>
      <div class="row" style="margin-top:6px;align-items:center;">
        <label class="check-inline" style="flex:1;min-width:210px;">
          <input id="mCamAudioEnabled" type="checkbox">
          Sound / crying / barking spike alerts
        </label>
        <select id="mCamAudioDb" style="min-width:170px;" disabled title="Enable audio spike alerts first">
          <option value="-34">High sensitivity (-34 dB)</option>
          <option value="-28" selected>Medium (-28 dB)</option>
          <option value="-20">Low (-20 dB)</option>
        </select>
      </div>
      <div class="sub-muted" style="margin-top:4px;">Uses your RTSP or USB webcam microphone when available (video-only cameras skip audio cleanly). General activity awareness only &mdash; not a medical or breathing monitor.</div>
    </div>

    <div style="margin-top:14px;">
      <div style="font-size:13px;font-weight:700;margin-bottom:4px;">Alert Notifications (Optional)</div>
      <div class="sub-muted">Get instant push alerts via Discord (includes snapshot), ntfy.sh, Slack, Telegram or Home Assistant.</div>
      <div class="row" style="margin-top:6px;">
        <input id="mCamWebhookUrl" type="url" placeholder="Discord, ntfy.sh, Slack, Telegram or Home Assistant webhook URL" style="flex:1;min-width:220px;">
        <button id="mTestWebhookBtn" type="button" disabled title="Paste an alert webhook URL first">Send Test Alert</button>
      </div>
      <div id="mWebhookNote" class="sub-muted" style="margin-top:4px;">Leave blank to keep alerts inside Event Timeline only. Secrets stay masked.</div>
    </div>

    <div class="row" style="margin-top:12px;">
      <label class="check-inline">
        <input id="mCamEnabled" type="checkbox" checked>
        Monitoring enabled
      </label>
      <label class="check-inline">
        <input id="mCamAutoKb" type="checkbox">
        Auto-save alerts to Knowledge Vault
      </label>
    </div>

    <div id="mCamFeedback" class="note"></div>
    <div class="row" style="justify-content:space-between;margin-top:16px;">
      <button id="mDeleteCamBtn" class="danger" type="button" style="display:none;">Remove Camera</button>
      <div style="display:flex;gap:8px;margin-left:auto;">
        <button id="mCancelCamBtn" type="button">Cancel</button>
        <button id="mSaveCamBtn" class="primary" type="button">Save Camera</button>
      </div>
    </div>
  </div>
</div>

<div id="guideModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="guideTitle">
  <div class="modal">
    <div class="modal-head">
      <h3 id="guideTitle">Camera Setup Guide</h3>
      <button id="closeGuideBtn" class="mini" type="button">Close</button>
    </div>
    <div class="guide-step">
      <h4>1. Wired NVR / IP Cameras (Recommended)</h4>
      <p>Works with LTS, Hikvision, Reolink, Amcrest, Dahua, Tapo and Annke systems on your home network. Keep your NVR's hard drive recording 24/7, create a view-only user (for example <strong>ramdeck</strong>), click <strong>+ Add Camera</strong>, pick your brand preset, and press <strong>Test Connection</strong>.</p>
    </div>
    <div class="guide-step">
      <h4>2. USB Webcam (Zero Network Setup)</h4>
      <p>Plug any USB webcam into the computer running Watch, click <strong>+ Add Camera → USB Webcam → Detect Webcams</strong>, pick the device, test the preview, and save.</p>
    </div>
    <div class="guide-step">
      <h4>3. Cloud-Locked Cameras (Ring / Geeni)</h4>
      <p>Ring and Geeni block direct local RTSP streams out of the box. For Ring, you can run a local open-source bridge that exposes a local RTSP URL and add it here under <strong>Custom RTSP</strong>. Geeni cameras do not expose standard local video streams without custom firmware.</p>
    </div>
    <div class="guide-step">
      <h4>4. Vision AI &amp; Storage</h4>
      <p>Live viewing and clip recording keep working even when no AI model is loaded. Load a vision model such as <strong>Qwen3-VL-8B-Instruct</strong> in the Hub Dashboard to turn on plain-English alerts, Ask Your Cameras, and Daily Briefings. Check <strong>Settings &amp; Storage</strong> anytime to see exact folder paths and free disk space.</p>
    </div>
    <div class="row" style="justify-content:flex-end;">
      <button id="guideAddCamBtn" class="primary" type="button">+ Add Your First Camera</button>
    </div>
  </div>
</div>

<div id="lightboxModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="lbTitle">
  <div class="modal wide">
    <div class="modal-head">
      <h3 id="lbTitle">Live Camera</h3>
      <button id="lbCloseBtn" class="mini" type="button">Close</button>
    </div>
    <img id="lbImg" class="lightbox-img" alt="Live camera view">
    <div class="row">
      <button id="lbRefreshBtn" class="mini" type="button">Refresh Frame</button>
      <button id="lbRecordBtn" class="mini" type="button">Record Clip</button>
      <button id="lbRulesBtn" class="mini" type="button">Edit Rules</button>
    </div>
    <div class="ask-bar" style="margin-top:12px;">
      <input id="lbAskInput" type="text" placeholder="Ask Vision AI about this camera...">
      <button id="lbAskBtn" class="primary mini" type="button">Ask</button>
    </div>
    <div id="lbFeedback" class="note"></div>
    <div id="lbAnswerBox" class="answer-box">
      <div id="lbAnswerText" class="answer-text"></div>
    </div>
  </div>
</div>

<div id="eventModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="evModalTitle">
  <div class="modal wide">
    <div class="modal-head">
      <h3 id="evModalTitle">Event Clip</h3>
      <button id="evModalCloseBtn" class="mini" type="button">Close</button>
    </div>
    <video id="evModalVideo" controls autoplay muted playsinline style="width:100%;aspect-ratio:16/9;min-height:160px;max-height:42vh;object-fit:contain;border-radius:10px;background:#000;display:none;"></video>
    <img id="evModalImg" style="width:100%;max-height:42vh;object-fit:contain;border-radius:10px;background:#000;display:none;" alt="Event snapshot">
    <div id="evModalRules" class="event-alert" style="margin-top:10px;display:none;"></div>
    <div id="evModalSummary" class="answer-text" style="margin-top:8px;"></div>
    <div id="evModalNote" class="sub-muted" style="margin-top:6px;"></div>
    <div class="row" style="margin-top:12px;">
      <button id="evModalPrevBtn" class="mini" type="button" disabled title="No earlier event on this camera">&larr; Earlier Clip</button>
      <button id="evModalNextBtn" class="mini" type="button" disabled title="Already on latest event">Newer Clip &rarr;</button>
      <button id="evModalAnalyzeBtn" class="mini primary" type="button" style="display:none;">Analyze Now</button>
      <button id="evModalRefreshBtn" class="mini" type="button" style="display:none;">Refresh Clip</button>
      <button id="evModalSaveKbBtn" class="mini" type="button">Save to KB</button>
      <button id="evModalTimelineBtn" class="mini" type="button">Open Full Timeline</button>
    </div>
    <div id="evModalAskSection" style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(148,163,184,0.18);">
      <div style="font-size:13px;font-weight:700;margin-bottom:6px;">Ask AI about this alert</div>
      <div class="quick-prompts" style="margin-top:0;margin-bottom:8px;">
        <button type="button" class="chip-btn ev-ask-chip" data-q="Describe the person visible, including apparent build, clothing colors, and headwear.">Describe person &amp; clothing</button>
        <button type="button" class="chip-btn ev-ask-chip" data-q="What are they carrying or holding, and is there a package?">What are they carrying?</button>
        <button type="button" class="chip-btn ev-ask-chip" data-q="Describe any vehicle color, type, and readable logos or text.">Vehicle &amp; logos</button>
      </div>
      <div class="row" style="gap:8px;align-items:center;">
        <input id="evModalAskInput" type="text" placeholder="Ask a follow-up question about this photo or clip..." style="flex:1;min-width:200px;height:36px;">
        <button id="evModalAskBtn" class="mini primary" type="button" style="height:36px;padding:0 16px;">Ask AI</button>
      </div>
      <div id="evModalAskFeedback" class="note" style="margin-top:6px;"></div>
      <div id="evModalAskBox" class="answer-box" style="margin-top:8px;">
        <div id="evModalAskAnswer" class="answer-text"></div>
        <div class="answer-meta">
          <span id="evModalAskMeta"></span>
          <button id="evModalAskSaveKbBtn" class="mini" type="button" disabled title="Ask a question first">Save Answer to KB</button>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
(() => {
  const apiBase = window.location.pathname.endsWith("/") ? window.location.pathname : window.location.pathname + "/";
  const RULE_PRESETS = [
    "Person at door",
    "Package delivered",
    "Vehicle in driveway",
    "Garage door left open",
    "Animal or deer in yard",
    "Person after dark",
    "Door or gate ajar",
    "Delivery truck",
    "Adult entered room",
    "Child awake or standing in crib",
    "Child near stairs or doorway",
    "Pet on couch or counter",
    "Pet near door",
    "Room empty"
  ];
  const SCENE_PRESETS = [
    { label: "Front Porch", rules: ["Person at front door", "Package delivered", "Door open or ajar"], interval: "5", motion: "8", audio: false, audioDb: "-28" },
    { label: "Driveway", rules: ["Vehicle in driveway", "Person in driveway"], interval: "5", motion: "8", audio: false, audioDb: "-28" },
    { label: "Nanny / Nursery", rules: ["Adult entered room", "Child awake or standing in crib", "Room empty"], interval: "5", motion: "4", audio: true, audioDb: "-28" },
    { label: "Playroom / Sitter", rules: ["Adult entered room", "Child near stairs or doorway", "Activity in playroom"], interval: "5", motion: "4", audio: true, audioDb: "-26" },
    { label: "Pet Cam", rules: ["Pet on couch or counter", "Pet near door", "Pet active in room"], interval: "5", motion: "8", audio: true, audioDb: "-26" }
  ];

  let healthState = { hub_vlm_ok: false, model_id: "", ai_reason: "", kb_ok: false, recommended_vision_models: [] };
  let cams = [];
  let filterSeverity = "";
  let filterClipsOnly = false;
  let curPage = 1;
  let totalPages = 1;
  let searchTimer = null;
  let selectedFile = null;
  let autoRefreshTimer = null;
  let editingCamId = null;
  let modalSourceType = "rtsp";
  let modalRules = [];
  let lightboxCamId = null;
  let lastAskPayload = null;
  let lastBriefingText = "";

  const statusLabel = document.getElementById("statusLabel");
  const statusText = document.getElementById("statusText");
  const aiBanner = document.getElementById("aiBanner");
  const aiBannerText = document.getElementById("aiBannerText");
  const aiBannerActions = document.getElementById("aiBannerActions");
  const alertCountBadge = document.getElementById("alertCountBadge");

  const askCamSelect = document.getElementById("askCamSelect");
  const askInput = document.getElementById("askInput");
  const askBtn = document.getElementById("askBtn");
  const askModelHint = document.getElementById("askModelHint");
  const askFeedback = document.getElementById("askFeedback");
  const askAnswerBox = document.getElementById("askAnswerBox");
  const askAnswerText = document.getElementById("askAnswerText");
  const askAnswerMeta = document.getElementById("askAnswerMeta");

  const liveHeading = document.getElementById("liveHeading");
  const liveGrid = document.getElementById("liveGrid");
  const liveEmpty = document.getElementById("liveEmpty");
  const liveFeedback = document.getElementById("liveFeedback");
  const autoRefreshToggle = document.getElementById("autoRefreshToggle");
  const refreshAllLiveBtn = document.getElementById("refreshAllLiveBtn");

  const eventSearch = document.getElementById("eventSearch");
  const eventCamFilter = document.getElementById("eventCamFilter");
  const eventDateFilter = document.getElementById("eventDateFilter");
  const filterAllBtn = document.getElementById("filterAllBtn");
  const filterAlertBtn = document.getElementById("filterAlertBtn");
  const filterPendingBtn = document.getElementById("filterPendingBtn");
  const filterClipsBtn = document.getElementById("filterClipsBtn");
  const runBatchBtn = document.getElementById("runBatchBtn");
  const dailyBriefBtn = document.getElementById("dailyBriefBtn");
  const briefingBox = document.getElementById("briefingBox");
  const briefingText = document.getElementById("briefingText");
  const briefingMeta = document.getElementById("briefingMeta");
  const eventFeedback = document.getElementById("eventFeedback");
  const eventGrid = document.getElementById("eventGrid");
  const eventEmpty = document.getElementById("eventEmpty");
  const pageSummary = document.getElementById("pageSummary");
  const pageIndicator = document.getElementById("pageIndicator");
  const prevPageBtn = document.getElementById("prevPageBtn");
  const nextPageBtn = document.getElementById("nextPageBtn");

  const clipFile = document.getElementById("clipFile");
  const clipSelected = document.getElementById("clipSelected");
  const scanClipBtn = document.getElementById("scanClipBtn");
  const clipFeedback = document.getElementById("clipFeedback");

  const storageNodeSelect = document.getElementById("storageNodeSelect");
  const storagePathBox = document.getElementById("storagePathBox");
  const storageNodeNote = document.getElementById("storageNodeNote");
  const preBufferSelect = document.getElementById("preBufferSelect");
  const clipDurSelect = document.getElementById("clipDurSelect");
  const maxEventsSelect = document.getElementById("maxEventsSelect");
  const batchIntervalSelect = document.getElementById("batchIntervalSelect");
  const storageFeedback = document.getElementById("storageFeedback");
  const activeModelSummary = document.getElementById("activeModelSummary");
  const openHubDashLink = document.getElementById("openHubDashLink");
  const recommendedModelsList = document.getElementById("recommendedModelsList");
  const modelFeedback = document.getElementById("modelFeedback");

  const camModal = document.getElementById("camModal");
  const camModalTitle = document.getElementById("camModalTitle");
  const rtspBuilder = document.getElementById("rtspBuilder");
  const rtspFields = document.getElementById("rtspFields");
  const rtspAuthFields = document.getElementById("rtspAuthFields");
  const bBrand = document.getElementById("bBrand");
  const bHost = document.getElementById("bHost");
  const bPort = document.getElementById("bPort");
  const bChannel = document.getElementById("bChannel");
  const bUser = document.getElementById("bUser");
  const bPass = document.getElementById("bPass");
  const webcamBox = document.getElementById("webcamBox");
  const webcamSelect = document.getElementById("webcamSelect");
  const webcamNote = document.getElementById("webcamNote");
  const altNameWrap = document.getElementById("altNameWrap");
  const altTypeWrap = document.getElementById("altTypeWrap");
  const mCamName = document.getElementById("mCamName");
  const mCamNameAlt = document.getElementById("mCamNameAlt");
  const mAltType = document.getElementById("mAltType");
  const mCamUrl = document.getElementById("mCamUrl");
  const mCamUrlHint = document.getElementById("mCamUrlHint");
  const testConnNote = document.getElementById("testConnNote");
  const testPreviewBox = document.getElementById("testPreviewBox");
  const testPreviewImg = document.getElementById("testPreviewImg");
  const mScenePresets = document.getElementById("mScenePresets");
  const mPresetRules = document.getElementById("mPresetRules");
  const mActiveRules = document.getElementById("mActiveRules");
  const mCustomRule = document.getElementById("mCustomRule");
  const mCamInterval = document.getElementById("mCamInterval");
  const mCamMotion = document.getElementById("mCamMotion");
  const mCamAiMode = document.getElementById("mCamAiMode");
  const mCamAudioEnabled = document.getElementById("mCamAudioEnabled");
  const mCamAudioDb = document.getElementById("mCamAudioDb");
  const mCamEnabled = document.getElementById("mCamEnabled");
  const mCamAutoKb = document.getElementById("mCamAutoKb");
  const mCamWebhookUrl = document.getElementById("mCamWebhookUrl");
  const mTestWebhookBtn = document.getElementById("mTestWebhookBtn");
  const mWebhookNote = document.getElementById("mWebhookNote");
  const mCamFeedback = document.getElementById("mCamFeedback");

  function syncAudioControls() {
    const on = Boolean(mCamAudioEnabled.checked);
    mCamAudioDb.disabled = !on;
    mCamAudioDb.style.cursor = on ? "pointer" : "not-allowed";
    mCamAudioDb.title = on ? "Choose sound spike sensitivity" : "Enable audio spike alerts first";
  }

  function renderScenePresets() {
    mScenePresets.innerHTML = "";
    for (const sp of SCENE_PRESETS) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip-btn";
      btn.textContent = sp.label;
      btn.addEventListener("click", () => {
        modalRules = [...sp.rules];
        mCamInterval.value = sp.interval;
        mCamMotion.value = sp.motion;
        mCamAudioEnabled.checked = Boolean(sp.audio);
        mCamAudioDb.value = sp.audioDb === "-26" ? "-28" : sp.audioDb;
        if (sp.audioDb === "-26") {
          let opt = Array.from(mCamAudioDb.options).find((o) => o.value === "-26");
          if (!opt) {
            opt = document.createElement("option");
            opt.value = "-26";
            opt.textContent = "Medium-High (-26 dB)";
            mCamAudioDb.insertBefore(opt, mCamAudioDb.options[2] || null);
          }
          mCamAudioDb.value = "-26";
        }
        syncAudioControls();
        renderModalRules();
      });
      mScenePresets.appendChild(btn);
    }
  }

  function syncWebhookTestBtn() {
    const hasUrl = Boolean(mCamWebhookUrl.value.trim());
    mTestWebhookBtn.disabled = !hasUrl;
    mTestWebhookBtn.title = hasUrl ? "Send a sample alert to this destination" : "Paste an alert webhook URL first";
  }
  const mDeleteCamBtn = document.getElementById("mDeleteCamBtn");

  const guideModal = document.getElementById("guideModal");
  const lightboxModal = document.getElementById("lightboxModal");
  const lbTitle = document.getElementById("lbTitle");
  const lbImg = document.getElementById("lbImg");
  const lbAskInput = document.getElementById("lbAskInput");
  const lbAskBtn = document.getElementById("lbAskBtn");
  const lbFeedback = document.getElementById("lbFeedback");
  const lbAnswerBox = document.getElementById("lbAnswerBox");
  const lbAnswerText = document.getElementById("lbAnswerText");

  function setNote(el, msg, isErr) {
    if (!msg) { el.className = "note"; el.textContent = ""; return; }
    el.className = isErr ? "note err show" : "note show";
    el.textContent = msg;
  }

  function fmtBytes(n) {
    const val = Number(n || 0);
    if (val >= 1073741824) return (val / 1073741824).toFixed(1) + " GB";
    if (val >= 1048576) return (val / 1048576).toFixed(1) + " MB";
    if (val >= 1024) return (val / 1024).toFixed(0) + " KB";
    return val + " B";
  }

  function fmtLocalTime(iso) {
    try {
      const dt = new Date(iso);
      if (!Number.isNaN(dt.getTime())) return dt.toLocaleString();
    } catch (_) {}
    return iso || "";
  }

  function syncAskButton() {
    const hasText = Boolean(askInput.value.trim());
    askBtn.disabled = !hasText || !healthState.hub_vlm_ok || !cams.length;
    if (!healthState.hub_vlm_ok) {
      askBtn.title = healthState.ai_reason || "Load a vision model first";
    } else if (!cams.length) {
      askBtn.title = "Add a camera first";
    } else if (!hasText) {
      askBtn.title = "Type a question first";
    } else {
      askBtn.title = "Ask your live cameras";
    }
  }

  function switchTab(tab) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    document.querySelectorAll(".tab-pane").forEach((p) => {
      p.classList.toggle("active", p.id === "pane-" + tab);
    });
    if (tab === "events") refreshEvents();
    if (tab === "settings") refreshStorage();
  }

  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });

  function renderModelCards() {
    const recs = healthState.recommended_vision_models || [];
    recommendedModelsList.innerHTML = "";
    for (const r of recs) {
      const row = document.createElement("div");
      row.className = "model-row";
      const left = document.createElement("div");
      const title = document.createElement("div");
      title.style.fontWeight = "600";
      title.style.fontSize = "13.5px";
      title.textContent = r.name + " · " + r.badge + " · " + r.size_label;
      const desc = document.createElement("div");
      desc.className = "sub-muted";
      desc.textContent = r.notes || "";
      left.appendChild(title);
      left.appendChild(desc);
      row.appendChild(left);
      if (r.installed && r.node_id && r.model_path) {
        const activeName = String(healthState.model_id || "").toLowerCase();
        const recFile = String(r.model_path || "").split(String.fromCharCode(92)).join("/").split("/").pop().toLowerCase();
        const isActive = Boolean(healthState.hub_vlm_ok && activeName && recFile && activeName === recFile);
        const btn = document.createElement("button");
        btn.className = isActive ? "mini" : "mini primary";
        btn.type = "button";
        btn.textContent = isActive ? "Loaded" : "Load Model";
        btn.disabled = isActive;
        if (!isActive) btn.addEventListener("click", () => triggerSwitchModel(r, btn));
        row.appendChild(btn);
      } else {
        const lbl = document.createElement("span");
        lbl.className = "sub-muted";
        lbl.textContent = "Install via Hub Models";
        row.appendChild(lbl);
      }
      recommendedModelsList.appendChild(row);
    }
  }

  async function triggerSwitchModel(rec, btn) {
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = "Loading...";
    setNote(modelFeedback, "", false);
    try {
      const r = await fetch(apiBase + "api/switch-model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ node_id: rec.node_id, model_path: rec.model_path, routing_mode: rec.routing_mode || "standalone_nvme" })
      });
      const d = await r.json();
      if (!r.ok || !d.ok) {
        setNote(modelFeedback, d.error || "Could not load model.", true);
      } else {
        setNote(modelFeedback, "Loaded " + rec.name + ". Refreshing AI status...", false);
        await refreshHealth();
      }
    } catch (err) {
      setNote(modelFeedback, err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function refreshHealth() {
    try {
      const data = await (await fetch(apiBase + "api/health", { cache: "no-store" })).json();
      healthState = data;
      if (data.dashboard_url && openHubDashLink && window.location.pathname.indexOf("/vision/watch") !== 0) {
        openHubDashLink.href = data.dashboard_url;
      }
      if (data.hub_vlm_ok) {
        const mLabel = data.model_id || "Vision Model";
        const shortLabel = String(mLabel).replace(/\\.gguf$/i, "").replace(/-\\d{5}-of-\\d{5}$/i, "");
        statusLabel.className = "status-label ok";
        statusText.textContent = "Vision AI Ready · " + shortLabel;
        statusLabel.title = "Active vision model: " + mLabel;
        askModelHint.textContent = "Model: " + shortLabel;
        aiBanner.classList.remove("show");
        activeModelSummary.textContent = "Active model: " + mLabel + " (ready for live rules, Ask Your Cameras, and briefings).";
      } else {
        statusLabel.className = "status-label warn";
        statusText.textContent = "Live Cameras · AI Paused";
        statusLabel.title = data.ai_reason || "Vision model not active.";
        askModelHint.textContent = "AI paused — live feeds active";
        aiBannerText.textContent = data.ai_reason || "Load a vision model to enable smart alerts and Ask Your Cameras.";
        aiBannerActions.innerHTML = "";
        const recs = (data.recommended_vision_models || []).filter((x) => x.installed && x.node_id && x.model_path);
        for (const r of recs.slice(0, 2)) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "primary mini";
          b.textContent = "Load " + r.name;
          b.addEventListener("click", () => triggerSwitchModel(r, b));
          aiBannerActions.appendChild(b);
        }
        const goSet = document.createElement("button");
        goSet.type = "button";
        goSet.className = "mini";
        goSet.textContent = "Vision Model Settings";
        goSet.addEventListener("click", () => switchTab("settings"));
        aiBannerActions.appendChild(goSet);
        aiBanner.classList.add("show");
        activeModelSummary.textContent = "AI paused: " + (data.ai_reason || "No vision model is active right now.");
      }
      renderModelCards();
    } catch (_) {
      statusLabel.className = "status-label warn";
      statusText.textContent = "Live Cameras · Offline";
    }
    syncAskButton();
  }

  function populateCameraDropdowns() {
    const prevAsk = askCamSelect.value;
    const prevEvt = eventCamFilter.value;
    askCamSelect.innerHTML = '<option value="">All Cameras</option>';
    eventCamFilter.innerHTML = '<option value="">All Cameras</option>';
    for (const c of cams) {
      const o1 = document.createElement("option");
      o1.value = c.id;
      o1.textContent = c.name;
      askCamSelect.appendChild(o1);
      const o2 = document.createElement("option");
      o2.value = c.name;
      o2.textContent = c.name;
      eventCamFilter.appendChild(o2);
    }
    askCamSelect.value = prevAsk;
    eventCamFilter.value = prevEvt;
  }

  function renderLiveGrid() {
    liveHeading.textContent = "Live Cameras (" + cams.length + ")";
    liveGrid.innerHTML = "";
    if (!cams.length) {
      liveEmpty.style.display = "block";
      return;
    }
    liveEmpty.style.display = "none";
    const stamp = Date.now();
    for (const c of cams) {
      const card = document.createElement("div");
      card.className = "cam-card";

      const media = document.createElement("div");
      media.className = "cam-media";
      let img = null;
      if (!c.enabled) {
        const ph = document.createElement("div");
        ph.className = "cam-placeholder";
        ph.textContent = "Camera paused — click Edit Rules to resume.";
        media.appendChild(ph);
      } else {
        img = document.createElement("img");
        img.alt = c.name + " live feed";
        img.dataset.camId = c.id;
        img.onerror = () => {
          const ph = document.createElement("div");
          ph.className = "cam-placeholder";
          ph.textContent = "Camera offline or unreachable — click Refresh to retry.";
          media.innerHTML = "";
          media.appendChild(ph);
        };
        img.src = apiBase + "api/cameras/" + c.id + "/snapshot?t=" + stamp;
        media.appendChild(img);
      }

      media.addEventListener("click", () => openLightbox(c));

      const body = document.createElement("div");
      body.className = "cam-body";
      const titleRow = document.createElement("div");
      titleRow.className = "cam-title-row";
      const nameTag = document.createElement("span");
      nameTag.className = "cam-name-tag";
      const dot = document.createElement("span");
      dot.className = c.enabled ? "live-dot" : "live-dot paused";
      nameTag.appendChild(dot);
      nameTag.appendChild(document.createTextNode(c.name));
      titleRow.appendChild(nameTag);

      const stateTag = document.createElement("span");
      stateTag.className = "cam-state-tag";
      stateTag.textContent = c.enabled ? ("Every " + c.interval_sec + "s") : "Paused";
      titleRow.appendChild(stateTag);
      body.appendChild(titleRow);

      const ruleLine = document.createElement("div");
      ruleLine.className = "cam-rules-line";
      const rulesStr = (c.rules || []).join(" · ") || "No rules yet";
      ruleLine.title = rulesStr;
      const audioTag = c.audio_alerts_enabled
        ? (typeof c.last_audio_db === "number" ? ("Audio: " + c.last_audio_db.toFixed(1) + " dB · ") : "Audio: On · ")
        : "";
      ruleLine.textContent = (c.ai_mode === "batch_idle" ? "Batch · " : "") + audioTag + (c.auto_save_kb ? "Auto-KB · " : "") + "Rules: " + rulesStr;
      body.appendChild(ruleLine);

      const acts = document.createElement("div");
      acts.className = "cam-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.textContent = "Edit Rules";
      editBtn.addEventListener("click", () => openCamModal(c));

      const checkBtn = document.createElement("button");
      checkBtn.type = "button";
      checkBtn.textContent = "Check AI";
      checkBtn.addEventListener("click", async () => {
        checkBtn.disabled = true;
        checkBtn.textContent = "...";
        try {
          const res = await (await fetch(apiBase + "api/cameras/" + c.id + "/check", { method: "POST" })).json();
          if (img && img.isConnected) {
            img.src = apiBase + "api/cameras/" + c.id + "/snapshot?t=" + Date.now();
          } else {
            renderLiveGrid();
          }
          setNote(liveFeedback, res.ai_paused ? c.name + ": snapshot saved (AI rules paused)." : (res.ok ? c.name + ": " + ((res.event && res.event.summary) || "Checked.") : (res.error || "Check failed.")), !res.ok);
          refreshEvents();
        } finally {
          checkBtn.disabled = false;
          checkBtn.textContent = "Check AI";
        }
      });

      const recBtn = document.createElement("button");
      recBtn.type = "button";
      recBtn.textContent = "Record Clip";
      const canRecord = c.source_type === "rtsp" || c.source_type === "webcam";
      recBtn.disabled = !canRecord;
      if (!canRecord) recBtn.title = "MP4 recording requires an RTSP or USB webcam stream";
      recBtn.addEventListener("click", async () => {
        recBtn.disabled = true;
        recBtn.textContent = "Rec...";
        setNote(liveFeedback, "Recording clip from " + c.name + "...", false);
        try {
          const r = await fetch(apiBase + "api/cameras/" + c.id + "/record-clip", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ analyze: true })
          });
          const d = await r.json();
          if (r.ok && d.ok) {
            setNote(liveFeedback, "Saved clip from " + c.name + " to Event Timeline.", false);
            refreshEvents();
          } else {
            setNote(liveFeedback, d.error || "Clip recording failed.", true);
          }
        } finally {
          recBtn.disabled = !canRecord;
          recBtn.textContent = "Record Clip";
        }
      });

      const refBtn = document.createElement("button");
      refBtn.type = "button";
      refBtn.textContent = "Refresh";
      refBtn.addEventListener("click", () => {
        img.src = apiBase + "api/cameras/" + c.id + "/snapshot?t=" + Date.now();
      });

      acts.appendChild(editBtn);
      acts.appendChild(checkBtn);
      acts.appendChild(recBtn);
      acts.appendChild(refBtn);
      body.appendChild(acts);
      card.appendChild(media);
      card.appendChild(body);
      liveGrid.appendChild(card);
    }
  }

  async function refreshCameras() {
    const data = await (await fetch(apiBase + "api/cameras", { cache: "no-store" })).json();
    cams = data.cameras || [];
    populateCameraDropdowns();
    renderLiveGrid();
    syncAskButton();
  }

  function syncFilterButtons() {
    filterAllBtn.className = (!filterSeverity && !filterClipsOnly) ? "primary mini" : "mini";
    filterAlertBtn.className = (filterSeverity === "alert") ? "primary mini" : "mini";
    filterPendingBtn.className = (filterSeverity === "pending") ? "primary mini" : "mini";
    filterClipsBtn.className = filterClipsOnly ? "primary mini" : "mini";
  }

  async function refreshEvents() {
    const params = new URLSearchParams();
    params.set("page", String(curPage));
    params.set("page_size", "8");
    if (filterSeverity) params.set("severity", filterSeverity);
    if (filterClipsOnly) params.set("has_clip", "1");
    if (eventCamFilter.value) params.set("camera", eventCamFilter.value);
    if (eventSearch.value.trim()) params.set("q", eventSearch.value.trim());
    if (eventDateFilter.value) params.set("date", eventDateFilter.value);

    const data = await (await fetch(apiBase + "api/events?" + params.toString(), { cache: "no-store" })).json();
    const events = data.events || [];
    const total = Number(data.total || 0);
    curPage = Number(data.page || 1);
    totalPages = Number(data.total_pages || 1);
    const alertTotal = Number(data.alert_total || 0);
    const pendingTotal = Number(data.pending_total || 0);
    const clipTotal = Number(data.clip_total || 0);
    alertCountBadge.textContent = alertTotal ? ("(" + alertTotal + ")") : "";
    filterPendingBtn.textContent = pendingTotal ? ("Queued (" + pendingTotal + ")") : "Queued";
    filterClipsBtn.textContent = clipTotal ? ("Clips (" + clipTotal + ")") : "Clips";
    runBatchBtn.disabled = pendingTotal <= 0;
    runBatchBtn.style.cursor = pendingTotal > 0 ? "pointer" : "not-allowed";
    runBatchBtn.title = pendingTotal > 0 ? "Analyze queued motion snapshots now" : "No queued motion snapshots waiting for AI review";
    runBatchBtn.textContent = pendingTotal > 0 ? ("Run Batch Now (" + pendingTotal + ")") : "Run Batch Now";

    const startIdx = total ? ((curPage - 1) * Number(data.page_size || 8) + 1) : 0;
    const endIdx = total ? Math.min(total, startIdx + events.length - 1) : 0;
    pageSummary.textContent = total ? ("Showing " + startIdx + "–" + endIdx + " of " + total + " events") : "Showing 0 events";
    pageIndicator.textContent = "Page " + curPage + " of " + totalPages;
    prevPageBtn.disabled = curPage <= 1;
    nextPageBtn.disabled = curPage >= totalPages;

    eventGrid.innerHTML = "";
    if (!events.length) {
      eventEmpty.style.display = "block";
      eventEmpty.textContent = (eventSearch.value.trim() || eventCamFilter.value || eventDateFilter.value || filterSeverity || filterClipsOnly)
        ? "No events match your current filters. Click Reset to view all events."
        : "No events logged yet.";
      return;
    }
    eventEmpty.style.display = "none";

    for (const ev of events) {
      const card = document.createElement("div");
      card.className = "event-card";

      const media = document.createElement("div");
      media.className = "event-card-media";
      if (ev.clip_url) {
        const vid = document.createElement("video");
        vid.controls = true;
        vid.preload = "metadata";
        vid.playsInline = true;
        if (ev.thumb_url) vid.poster = apiBase + ev.thumb_url;
        vid.src = apiBase + ev.clip_url;
        media.appendChild(vid);
      } else if (ev.thumb_url) {
        const img = document.createElement("img");
        img.src = apiBase + ev.thumb_url;
        img.alt = ev.camera_name;
        img.loading = "lazy";
        img.style.cursor = "pointer";
        img.addEventListener("click", () => openEventModal(ev));
        media.appendChild(img);
      }

      const body = document.createElement("div");
      body.className = "event-card-body";
      const meta = document.createElement("div");
      meta.className = "event-meta";
      const latTxt = ev.latency_ms ? (" · " + (ev.latency_ms / 1000).toFixed(1) + "s") : "";
      const clipTag = ev.clip_url ? " · Video Clip" : "";
      meta.textContent = ev.camera_name + " · " + fmtLocalTime(ev.created_at) + latTxt + clipTag;
      body.appendChild(meta);

      if (ev.matched_rules && ev.matched_rules.length) {
        const alertLine = document.createElement("div");
        alertLine.className = "event-alert";
        alertLine.textContent = "Matched: " + ev.matched_rules.join(", ");
        body.appendChild(alertLine);
      }

      const sum = document.createElement("div");
      sum.className = "event-title";
      sum.style.cursor = "pointer";
      sum.textContent = ev.summary;
      sum.addEventListener("click", () => openEventModal(ev));
      body.appendChild(sum);

      const acts = document.createElement("div");
      acts.className = "event-actions";
      if (ev.severity === "pending") {
        const anBtn = document.createElement("button");
        anBtn.type = "button";
        anBtn.className = "mini primary";
        anBtn.textContent = "Analyze Now";
        anBtn.addEventListener("click", async () => {
          anBtn.disabled = true;
          anBtn.textContent = "Analyzing...";
          const r = await fetch(apiBase + "api/events/" + ev.id + "/analyze", { method: "POST" });
          const d = await r.json();
          if (r.ok && d.ok) {
            await refreshEvents();
          } else {
            anBtn.disabled = false;
            anBtn.textContent = "Analyze Now";
            setNote(eventFeedback, d.error || "Could not analyze snapshot.", true);
          }
        });
        acts.appendChild(anBtn);
      }
      if (ev.clip_url) {
        const watchBtn = document.createElement("button");
        watchBtn.type = "button";
        watchBtn.className = "mini";
        watchBtn.textContent = "Watch Clip";
        watchBtn.addEventListener("click", () => openEventModalById(ev.id));
        acts.appendChild(watchBtn);
      }
      const kbBtn = document.createElement("button");
      kbBtn.type = "button";
      kbBtn.className = "mini";
      kbBtn.textContent = ev.saved_to_kb ? "Saved to KB" : "Save to KB";
      kbBtn.disabled = Boolean(ev.saved_to_kb) || !healthState.kb_ok;
      kbBtn.addEventListener("click", async () => {
        kbBtn.disabled = true;
        kbBtn.textContent = "Saving...";
        const r = await fetch(apiBase + "api/events/" + ev.id + "/save-kb", { method: "POST" });
        const d = await r.json();
        if (r.ok && d.ok) {
          ev.saved_to_kb = true;
          kbBtn.textContent = "Saved to KB";
        } else {
          kbBtn.disabled = false;
          kbBtn.textContent = "Save to KB";
          setNote(eventFeedback, d.error || "Could not save event to KB.", true);
        }
      });
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "mini";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        await fetch(apiBase + "api/events/" + ev.id, { method: "DELETE" });
        await refreshEvents();
      });
      acts.appendChild(kbBtn);
      acts.appendChild(delBtn);
      body.appendChild(acts);
      card.appendChild(media);
      card.appendChild(body);
      eventGrid.appendChild(card);
    }
  }

  async function refreshStorage() {
    const data = await (await fetch(apiBase + "api/storage", { cache: "no-store" })).json();
    const st = data.stats || {};
    const cfg = data.settings || {};
    const nodes = data.nodes || [];
    storagePathBox.textContent = st.data_dir || "Unknown";
    document.getElementById("statThumbs").textContent = String(st.thumb_count || 0);
    document.getElementById("statClips").textContent = String(st.clip_count || 0);
    document.getElementById("statUsed").textContent = fmtBytes(st.used_bytes);
    document.getElementById("statFree").textContent = st.disk_free_bytes ? (fmtBytes(st.disk_free_bytes) + " free") : "—";
    preBufferSelect.value = String(cfg.pre_buffer_sec !== undefined ? cfg.pre_buffer_sec : 10);
    clipDurSelect.value = String(cfg.clip_duration_sec || 10);
    maxEventsSelect.value = String(cfg.max_events || 200);
    batchIntervalSelect.value = String(cfg.batch_interval_min || 15);
    storageNodeSelect.innerHTML = "";
    for (const n of nodes) {
      const opt = document.createElement("option");
      opt.value = n.node_id;
      const role = n.is_current_host ? "Active Watch Host" : n.state;
      opt.textContent = n.hostname + " (" + n.os + ") — " + role;
      storageNodeSelect.appendChild(opt);
    }
    const curNode = nodes.find((x) => x.is_current_host);
    if (cfg.preferred_storage_node && nodes.some((x) => x.node_id === cfg.preferred_storage_node)) {
      storageNodeSelect.value = cfg.preferred_storage_node;
    } else if (curNode) {
      storageNodeSelect.value = curNode.node_id;
    }
    refreshStorageNote();
  }

  function refreshStorageNote() {
    const chosen = storageNodeSelect.options[storageNodeSelect.selectedIndex];
    if (chosen) {
      storageNodeNote.textContent = chosen.textContent.includes("Active Watch Host")
        ? "Snapshots and short alert clips are stored locally on this host with automatic rolling cleanup. Raw 24/7 footage stays on your NVR hard drive."
        : "Saved as your preferred storage computer. Current clips remain written on this host until Watch runs on that node.";
    }
  }

  function buildRtspUrl() {
    if (modalSourceType !== "rtsp") return;
    const brand = bBrand.value;
    if (brand === "custom") return;
    const host = bHost.value.trim();
    if (!host) return;
    const port = bPort.value.trim() || "554";
    const ch = Math.max(1, Number(bChannel.value || 1));
    const user = bUser.value.trim();
    const pass = bPass.value;
    const auth = user ? (encodeURIComponent(user) + (pass ? (":" + encodeURIComponent(pass)) : "") + "@") : "";
    let path = "/Streaming/Channels/" + (ch * 100 + 1);
    if (brand === "reolink") path = "/h264Preview_" + String(ch).padStart(2, "0") + "_main";
    if (brand === "tapo") path = "/stream1";
    if (brand === "dahua") path = "/cam/realmonitor?channel=" + ch + "&subtype=0";
    mCamUrl.value = "rtsp://" + auth + host + ":" + port + path;
  }

  function setSourcePicker(stype) {
    modalSourceType = stype;
    document.querySelectorAll(".src-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.src === stype);
    });
    rtspBuilder.style.display = stype === "rtsp" ? "block" : "none";
    webcamBox.style.display = stype === "webcam" ? "block" : "none";
    altNameWrap.style.display = stype === "rtsp" ? "none" : "flex";
    altTypeWrap.style.display = stype === "snapshot" ? "flex" : "none";
    if (stype === "webcam" && !webcamSelect.options.length) {
      detectWebcams();
    }
  }

  async function detectWebcams() {
    webcamNote.textContent = "Scanning attached USB webcams...";
    try {
      const data = await (await fetch(apiBase + "api/cameras/detect-webcams", { cache: "no-store" })).json();
      const devs = data.webcams || [];
      webcamSelect.innerHTML = "";
      if (!devs.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No USB webcams detected on this host";
        webcamSelect.appendChild(opt);
        webcamNote.textContent = "Plug in a USB webcam and click Detect Webcams again.";
        return;
      }
      for (const d of devs) {
        const opt = document.createElement("option");
        opt.value = d.id;
        opt.textContent = d.label + " (Device " + d.id + ")";
        webcamSelect.appendChild(opt);
      }
      mCamUrl.value = devs[0].id;
      if (!mCamNameAlt.value.trim()) mCamNameAlt.value = devs[0].label;
      webcamNote.textContent = "Found " + devs.length + " webcam(s). Click Test Connection to preview.";
    } catch (_) {
      webcamNote.textContent = "Could not scan webcams right now.";
    }
  }

  function renderModalRules() {
    mPresetRules.innerHTML = "";
    for (const p of RULE_PRESETS) {
      const btn = document.createElement("button");
      btn.type = "button";
      const active = modalRules.some((r) => r.toLowerCase() === p.toLowerCase());
      btn.className = active ? "chip-btn selected" : "chip-btn";
      btn.textContent = (active ? "✓ " : "+ ") + p;
      btn.addEventListener("click", () => {
        if (active) modalRules = modalRules.filter((r) => r.toLowerCase() !== p.toLowerCase());
        else modalRules.push(p);
        renderModalRules();
      });
      mPresetRules.appendChild(btn);
    }
    mActiveRules.innerHTML = "";
    if (!modalRules.length) {
      const s = document.createElement("span");
      s.className = "sub-muted";
      s.textContent = "Select at least one rule above or add your own.";
      mActiveRules.appendChild(s);
      return;
    }
    modalRules.forEach((rule, idx) => {
      const item = document.createElement("span");
      item.className = "rule-item";
      item.appendChild(document.createTextNode(rule));
      const x = document.createElement("button");
      x.type = "button";
      x.textContent = "×";
      x.setAttribute("aria-label", "Remove rule");
      x.addEventListener("click", () => { modalRules.splice(idx, 1); renderModalRules(); });
      item.appendChild(x);
      mActiveRules.appendChild(item);
    });
  }

  function openCamModal(cam) {
    editingCamId = cam ? cam.id : null;
    camModalTitle.textContent = cam ? ("Edit " + cam.name) : "Add Camera";
    testPreviewBox.classList.remove("show");
    testConnNote.textContent = "Grab a live test frame before saving.";
    bHost.value = "";
    bUser.value = "";
    bPass.value = "";
    if (cam) {
      const mode = cam.source_type === "webcam" ? "webcam" : (cam.source_type === "rtsp" ? "rtsp" : "snapshot");
      setSourcePicker(mode);
      mCamName.value = cam.name;
      mCamNameAlt.value = cam.name;
      if (cam.source_type === "clip" || cam.source_type === "snapshot") mAltType.value = cam.source_type;
      mCamUrl.value = cam.source_url;
      bBrand.value = "custom";
      rtspFields.style.display = "none";
      rtspAuthFields.style.display = "none";
      mCamUrlHint.textContent = "Leave masked URL as-is to keep your saved password, or paste a new stream URL.";
      modalRules = [...(cam.rules || [])];
      mCamInterval.value = String(cam.interval_sec || 15);
      const mt = Number(cam.motion_threshold || 8);
      mCamMotion.value = mt <= 5 ? "4" : (mt >= 12 ? "15" : "8");
      mCamAiMode.value = cam.ai_mode === "batch_idle" ? "batch_idle" : "realtime";
      mCamEnabled.checked = Boolean(cam.enabled);
      mCamAutoKb.checked = Boolean(cam.auto_save_kb);
      mCamAudioEnabled.checked = Boolean(cam.audio_alerts_enabled);
      const adb = Number(cam.audio_threshold_db ?? -28);
      mCamAudioDb.value = adb <= -31 ? "-34" : (adb >= -23 ? "-20" : (Math.abs(adb + 26) < 1.1 ? "-26" : "-28"));
      if (Math.abs(adb + 26) < 1.1 && !Array.from(mCamAudioDb.options).some((o) => o.value === "-26")) {
        const opt = document.createElement("option");
        opt.value = "-26";
        opt.textContent = "Medium-High (-26 dB)";
        mCamAudioDb.insertBefore(opt, mCamAudioDb.options[2] || null);
        mCamAudioDb.value = "-26";
      }
      syncAudioControls();
      mCamWebhookUrl.value = cam.webhook_url || "";
      mWebhookNote.textContent = cam.webhook_url ? "Leave masked URL as-is to keep your saved secret, or paste a new webhook URL." : "Leave blank to keep alerts inside Event Timeline only. Secrets stay masked.";
      syncWebhookTestBtn();
      mDeleteCamBtn.style.display = "inline-flex";
    } else {
      setSourcePicker("rtsp");
      bBrand.value = "hik";
      bPort.value = "8554";
      bChannel.value = "1";
      rtspFields.style.display = "grid";
      rtspAuthFields.style.display = "grid";
      mCamName.value = "";
      mCamNameAlt.value = "";
      mCamUrl.value = "";
      mCamUrlHint.textContent = "Stored privately on this host. Passwords are always masked in API responses.";
      modalRules = ["Person at door", "Package delivered"];
      mCamInterval.value = "5";
      mCamMotion.value = "8";
      mCamAiMode.value = "realtime";
      mCamAudioEnabled.checked = false;
      mCamAudioDb.value = "-28";
      syncAudioControls();
      mCamEnabled.checked = true;
      mCamAutoKb.checked = false;
      mCamWebhookUrl.value = "";
      mWebhookNote.textContent = "Leave blank to keep alerts inside Event Timeline only. Secrets stay masked.";
      syncWebhookTestBtn();
      mDeleteCamBtn.style.display = "none";
    }
    mCustomRule.value = "";
    setNote(mCamFeedback, "", false);
    renderScenePresets();
    renderModalRules();
    camModal.classList.add("show");
  }

  function closeCamModal() { camModal.classList.remove("show"); }

  function openLightbox(cam) {
    lightboxCamId = cam.id;
    lbTitle.textContent = cam.name;
    lbImg.src = apiBase + "api/cameras/" + cam.id + "/snapshot?t=" + Date.now();
    lbAskInput.value = "";
    lbAnswerBox.classList.remove("show");
    setNote(lbFeedback, "", false);
    lightboxModal.classList.add("show");
  }

  function initClipPresets() {
    const row = document.getElementById("clipPresetRow");
    row.innerHTML = "";
    for (const p of RULE_PRESETS) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip-btn";
      btn.textContent = "+ " + p;
      btn.addEventListener("click", () => {
        const inp = document.getElementById("clipRules");
        const parts = inp.value.split(",").map((s) => s.trim()).filter(Boolean);
        if (!parts.some((x) => x.toLowerCase() === p.toLowerCase())) {
          parts.push(p);
          inp.value = parts.join(", ");
        }
      });
      row.appendChild(btn);
    }
  }

  async function runAskLive(question, camId, targetAnswerBox, targetAnswerText, targetMeta, targetFeedback, btnEl) {
    const q = String(question || "").trim();
    if (!q) return;
    btnEl.disabled = true;
    const orig = btnEl.textContent;
    btnEl.textContent = "Asking...";
    setNote(targetFeedback, "", false);
    try {
      const r = await fetch(apiBase + "api/ask-live", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, camera_id: camId || "" })
      });
      const d = await r.json();
      if (!r.ok || !d.ok) {
        setNote(targetFeedback, d.error || "Could not answer question right now.", true);
        return;
      }
      targetAnswerText.textContent = d.answer;
      if (targetMeta) {
        const names = (d.cameras || []).map((c) => c.name).join(", ");
        targetMeta.textContent = "Checked " + names + " · " + ((d.latency_ms || 0) / 1000).toFixed(1) + "s";
      }
      if (targetAnswerBox === askAnswerBox) {
        lastAskPayload = { title: "Watch Q&A: " + q.slice(0, 48), content: "Question: " + q + "\\n\\nAnswer: " + d.answer };
      }
      targetAnswerBox.classList.add("show");
    } catch (err) {
      setNote(targetFeedback, err.message, true);
    } finally {
      btnEl.textContent = orig;
      btnEl.disabled = false;
      syncAskButton();
    }
  }

  document.querySelectorAll(".src-btn").forEach((b) => {
    b.addEventListener("click", () => {
      setSourcePicker(b.dataset.src);
      if (b.dataset.src === "rtsp" && bBrand.value !== "custom") buildRtspUrl();
    });
  });
  bBrand.addEventListener("change", () => {
    const isCustom = bBrand.value === "custom";
    rtspFields.style.display = isCustom ? "none" : "grid";
    rtspAuthFields.style.display = isCustom ? "none" : "grid";
    if (bBrand.value === "hik") bPort.value = "8554";
    if (bBrand.value === "reolink" || bBrand.value === "tapo" || bBrand.value === "dahua") bPort.value = "554";
    buildRtspUrl();
  });
  [bHost, bPort, bChannel, bUser, bPass].forEach((el) => el.addEventListener("input", buildRtspUrl));
  document.getElementById("detectWebcamsBtn").addEventListener("click", detectWebcams);
  webcamSelect.addEventListener("change", () => {
    if (webcamSelect.value) mCamUrl.value = webcamSelect.value;
  });

  document.getElementById("testConnBtn").addEventListener("click", async () => {
    const btn = document.getElementById("testConnBtn");
    btn.disabled = true;
    btn.textContent = "Testing...";
    testPreviewBox.classList.remove("show");
    testConnNote.textContent = "Connecting to camera...";
    const stype = modalSourceType === "snapshot" ? mAltType.value : modalSourceType;
    try {
      const r = await fetch(apiBase + "api/cameras/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_type: stype, source_url: mCamUrl.value.trim(), camera_id: editingCamId || "" })
      });
      const d = await r.json();
      if (r.ok && d.ok && d.preview_data_url) {
        testPreviewImg.src = d.preview_data_url;
        testPreviewBox.classList.add("show");
        testConnNote.textContent = "Connected! Live frame captured.";
      } else {
        testConnNote.textContent = d.error || "Could not connect to camera.";
      }
    } catch (err) {
      testConnNote.textContent = err.message;
    } finally {
      btn.disabled = false;
      btn.textContent = "Test Connection";
    }
  });

  document.getElementById("openGuideBtn").addEventListener("click", () => guideModal.classList.add("show"));
  document.getElementById("closeGuideBtn").addEventListener("click", () => guideModal.classList.remove("show"));
  document.getElementById("guideAddCamBtn").addEventListener("click", () => { guideModal.classList.remove("show"); openCamModal(null); });
  document.getElementById("openAddCamBtn").addEventListener("click", () => openCamModal(null));
  document.getElementById("closeCamModalBtn").addEventListener("click", closeCamModal);
  document.getElementById("mCancelCamBtn").addEventListener("click", closeCamModal);

  document.getElementById("mAddRuleBtn").addEventListener("click", () => {
    const v = mCustomRule.value.trim();
    if (!v) { mCustomRule.focus(); return; }
    if (!modalRules.some((r) => r.toLowerCase() === v.toLowerCase())) modalRules.push(v);
    mCustomRule.value = "";
    renderModalRules();
  });
  mCustomRule.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); document.getElementById("mAddRuleBtn").click(); }
  });

  mCamAudioEnabled.addEventListener("change", syncAudioControls);
  mCamWebhookUrl.addEventListener("input", syncWebhookTestBtn);
  mTestWebhookBtn.addEventListener("click", async () => {
    const rawHook = mCamWebhookUrl.value.trim();
    if (!rawHook) { mCamWebhookUrl.focus(); return; }
    mTestWebhookBtn.disabled = true;
    mTestWebhookBtn.textContent = "Sending...";
    mWebhookNote.textContent = "Sending test alert...";
    const camName = (modalSourceType === "rtsp" ? mCamName.value : mCamNameAlt.value).trim() || "Camera";
    try {
      const r = await fetch(apiBase + "api/cameras/test-webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ webhook_url: rawHook, camera_id: editingCamId || "", camera_name: camName })
      });
      const d = await r.json();
      if (r.ok && d.ok) {
        mWebhookNote.textContent = d.message || "Test alert sent.";
        mWebhookNote.style.color = "#6ee7b7";
      } else {
        mWebhookNote.textContent = d.error || "Test alert failed.";
        mWebhookNote.style.color = "#fda4af";
      }
    } catch (err) {
      mWebhookNote.textContent = err.message;
      mWebhookNote.style.color = "#fda4af";
    } finally {
      mTestWebhookBtn.textContent = "Send Test Alert";
      syncWebhookTestBtn();
    }
  });

  document.getElementById("mSaveCamBtn").addEventListener("click", async () => {
    const name = (modalSourceType === "rtsp" ? mCamName.value : mCamNameAlt.value).trim();
    if (!name) {
      (modalSourceType === "rtsp" ? mCamName : mCamNameAlt).focus();
      setNote(mCamFeedback, "Enter a camera name.", true);
      return;
    }
    const stype = modalSourceType === "snapshot" ? mAltType.value : modalSourceType;
    const payload = {
      name,
      source_type: stype,
      source_url: mCamUrl.value.trim(),
      rules: modalRules,
      interval_sec: Number(mCamInterval.value || 5),
      motion_threshold: Number(mCamMotion.value || 8),
      ai_mode: mCamAiMode.value || "realtime",
      audio_alerts_enabled: Boolean(mCamAudioEnabled.checked),
      audio_threshold_db: Number(mCamAudioDb.value || -28),
      enabled: Boolean(mCamEnabled.checked),
      auto_save_kb: Boolean(mCamAutoKb.checked),
      webhook_url: mCamWebhookUrl.value.trim()
    };
    if (!editingCamId && !payload.source_url) {
      mCamUrl.focus();
      setNote(mCamFeedback, "Enter a stream URL or choose a webcam.", true);
      return;
    }
    const url = editingCamId ? (apiBase + "api/cameras/" + editingCamId) : (apiBase + "api/cameras");
    const method = editingCamId ? "PATCH" : "POST";
    const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const d = await r.json();
    if (!r.ok || !d.ok) {
      setNote(mCamFeedback, d.error || "Could not save camera.", true);
      return;
    }
    closeCamModal();
    await refreshCameras();
  });

  mDeleteCamBtn.addEventListener("click", async () => {
    if (!editingCamId) return;
    await fetch(apiBase + "api/cameras/" + editingCamId, { method: "DELETE" });
    closeCamModal();
    await refreshCameras();
  });

  document.getElementById("lbCloseBtn").addEventListener("click", () => lightboxModal.classList.remove("show"));
  document.getElementById("lbRefreshBtn").addEventListener("click", () => {
    if (lightboxCamId) lbImg.src = apiBase + "api/cameras/" + lightboxCamId + "/snapshot?t=" + Date.now();
  });
  document.getElementById("lbRulesBtn").addEventListener("click", () => {
    const cam = cams.find((c) => c.id === lightboxCamId);
    if (cam) { lightboxModal.classList.remove("show"); openCamModal(cam); }
  });
  document.getElementById("lbRecordBtn").addEventListener("click", async () => {
    if (!lightboxCamId) return;
    setNote(lbFeedback, "Recording clip...", false);
    const r = await fetch(apiBase + "api/cameras/" + lightboxCamId + "/record-clip", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ analyze: true })
    });
    const d = await r.json();
    setNote(lbFeedback, r.ok && d.ok ? "Clip saved to Event Timeline." : (d.error || "Could not record clip."), !(r.ok && d.ok));
    if (r.ok && d.ok) refreshEvents();
  });
  lbAskBtn.addEventListener("click", () => runAskLive(lbAskInput.value, lightboxCamId, lbAnswerBox, lbAnswerText, null, lbFeedback, lbAskBtn));

  askInput.addEventListener("input", syncAskButton);
  askInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !askBtn.disabled) { e.preventDefault(); askBtn.click(); }
  });
  askBtn.addEventListener("click", () => runAskLive(askInput.value, askCamSelect.value, askAnswerBox, askAnswerText, askAnswerMeta, askFeedback, askBtn));
  document.querySelectorAll("#pane-live .chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      askInput.value = b.dataset.q;
      syncAskButton();
      if (!askBtn.disabled) askBtn.click();
    });
  });

  document.getElementById("saveAskKbBtn").addEventListener("click", async () => {
    if (!lastAskPayload) return;
    const r = await fetch(apiBase + "api/save-note-kb", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(lastAskPayload)
    });
    const d = await r.json();
    setNote(askFeedback, r.ok && d.ok ? "Saved answer to Knowledge Vault." : (d.error || "Could not save."), !(r.ok && d.ok));
  });

  refreshAllLiveBtn.addEventListener("click", () => {
    renderLiveGrid();
  });
  autoRefreshToggle.addEventListener("change", () => {
    if (autoRefreshTimer) { window.clearInterval(autoRefreshTimer); autoRefreshTimer = null; }
    if (autoRefreshToggle.checked) autoRefreshTimer = window.setInterval(() => refreshAllLiveBtn.click(), 10000);
  });

  eventSearch.addEventListener("input", () => {
    if (searchTimer) window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => { curPage = 1; refreshEvents(); }, 250);
  });
  eventCamFilter.addEventListener("change", () => { curPage = 1; refreshEvents(); });
  eventDateFilter.addEventListener("change", () => { curPage = 1; refreshEvents(); });
  filterAllBtn.addEventListener("click", () => {
    filterSeverity = "";
    filterClipsOnly = false;
    curPage = 1;
    syncFilterButtons();
    refreshEvents();
  });
  filterAlertBtn.addEventListener("click", () => {
    filterSeverity = "alert";
    filterClipsOnly = false;
    curPage = 1;
    syncFilterButtons();
    refreshEvents();
  });
  filterPendingBtn.addEventListener("click", () => {
    filterSeverity = "pending";
    filterClipsOnly = false;
    curPage = 1;
    syncFilterButtons();
    refreshEvents();
  });
  runBatchBtn.addEventListener("click", async () => {
    runBatchBtn.disabled = true;
    runBatchBtn.textContent = "Processing...";
    setNote(eventFeedback, "Running batch review on queued snapshots...", false);
    try {
      const r = await fetch(apiBase + "api/events/analyze-pending", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ limit: 30 })
      });
      const d = await r.json();
      if (r.ok && d.ok) {
        setNote(eventFeedback, "Processed " + d.processed + " queued snapshot(s) (" + d.alerts + " alert(s), " + d.remaining + " remaining).", false);
      } else {
        setNote(eventFeedback, d.error || "Batch review failed.", true);
      }
      await refreshEvents();
    } catch (err) {
      setNote(eventFeedback, err.message, true);
      await refreshEvents();
    }
  });
  filterClipsBtn.addEventListener("click", () => {
    filterClipsOnly = !filterClipsOnly;
    if (filterClipsOnly) filterSeverity = "";
    curPage = 1;
    syncFilterButtons();
    refreshEvents();
  });
  document.getElementById("clearFiltersBtn").addEventListener("click", () => {
    filterSeverity = "";
    filterClipsOnly = false;
    eventSearch.value = "";
    eventCamFilter.value = "";
    eventDateFilter.value = "";
    curPage = 1;
    syncFilterButtons();
    refreshEvents();
  });
  prevPageBtn.addEventListener("click", () => { if (curPage > 1) { curPage -= 1; refreshEvents(); } });
  nextPageBtn.addEventListener("click", () => { if (curPage < totalPages) { curPage += 1; refreshEvents(); } });

  dailyBriefBtn.addEventListener("click", async () => {
    dailyBriefBtn.disabled = true;
    dailyBriefBtn.textContent = "Summarizing...";
    setNote(eventFeedback, "", false);
    try {
      const r = await fetch(apiBase + "api/daily-briefing", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ limit: 30 })
      });
      const d = await r.json();
      if (r.ok && d.ok) {
        lastBriefingText = d.briefing;
        briefingText.textContent = d.briefing;
        briefingMeta.textContent = (d.ai_used ? "AI Summary" : "Basic Summary (AI Paused)") + " · " + d.event_count + " events";
        briefingBox.classList.add("show");
      } else {
        setNote(eventFeedback, d.error || "Could not create briefing.", true);
      }
    } finally {
      dailyBriefBtn.disabled = false;
      dailyBriefBtn.textContent = "Daily Briefing";
    }
  });
  document.getElementById("saveBriefKbBtn").addEventListener("click", async () => {
    if (!lastBriefingText) return;
    const r = await fetch(apiBase + "api/save-note-kb", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Daily Home Watch Briefing", content: lastBriefingText })
    });
    const d = await r.json();
    setNote(eventFeedback, r.ok && d.ok ? "Briefing saved to Knowledge Vault." : (d.error || "Could not save briefing."), !(r.ok && d.ok));
  });

  clipFile.addEventListener("change", () => {
    selectedFile = clipFile.files && clipFile.files[0];
    clipSelected.textContent = selectedFile ? selectedFile.name : "No clip selected";
    scanClipBtn.disabled = !selectedFile;
  });
  scanClipBtn.addEventListener("click", async () => {
    if (!selectedFile) return;
    scanClipBtn.disabled = true;
    scanClipBtn.textContent = "Scanning...";
    setNote(clipFeedback, "", false);
    try {
      const fd = new FormData();
      fd.append("video", selectedFile);
      fd.append("camera_name", document.getElementById("clipName").value.trim() || "Uploaded Clip");
      fd.append("rules", document.getElementById("clipRules").value.trim());
      const r = await fetch(apiBase + "api/analyze-clip", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok || !d.ok) {
        setNote(clipFeedback, d.error || "Clip scan failed.", true);
      } else {
        setNote(clipFeedback, "Scanned " + d.frames_scanned + " frames (" + d.frames_with_motion + " with motion, " + d.alerts_triggered + " alerts). Check Event Timeline.", false);
        refreshEvents();
      }
    } finally {
      scanClipBtn.disabled = !selectedFile;
      scanClipBtn.textContent = "Scan Clip";
    }
  });

  storageNodeSelect.addEventListener("change", refreshStorageNote);
  document.getElementById("saveStorageBtn").addEventListener("click", async () => {
    const r = await fetch(apiBase + "api/storage", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        preferred_storage_node: storageNodeSelect.value,
        pre_buffer_sec: Number(preBufferSelect.value),
        clip_duration_sec: Number(clipDurSelect.value || 10),
        max_events: Number(maxEventsSelect.value || 200),
        batch_interval_min: Number(batchIntervalSelect.value || 15)
      })
    });
    const d = await r.json();
    setNote(storageFeedback, r.ok && d.ok ? "Storage settings saved." : (d.error || "Save failed."), !(r.ok && d.ok));
    if (r.ok && d.ok) refreshStorage();
  });
  document.getElementById("clearEventsBtn").addEventListener("click", async () => {
    const r = await fetch(apiBase + "api/events/clear", { method: "POST" });
    const d = await r.json();
    setNote(storageFeedback, r.ok && d.ok ? ("Cleared " + d.deleted + " event(s).") : "Could not clear events.", !(r.ok && d.ok));
    refreshStorage();
    refreshEvents();
  });

  const eventModal = document.getElementById("eventModal");
  const evModalTitle = document.getElementById("evModalTitle");
  const evModalVideo = document.getElementById("evModalVideo");
  const evModalImg = document.getElementById("evModalImg");
  const evModalRules = document.getElementById("evModalRules");
  const evModalSummary = document.getElementById("evModalSummary");
  const evModalNote = document.getElementById("evModalNote");
  const evModalRefreshBtn = document.getElementById("evModalRefreshBtn");
  const evModalAnalyzeBtn = document.getElementById("evModalAnalyzeBtn");
  const evModalPrevBtn = document.getElementById("evModalPrevBtn");
  const evModalNextBtn = document.getElementById("evModalNextBtn");
  const evModalSaveKbBtn = document.getElementById("evModalSaveKbBtn");
  const evModalTimelineBtn = document.getElementById("evModalTimelineBtn");
  const evModalAskInput = document.getElementById("evModalAskInput");
  const evModalAskBtn = document.getElementById("evModalAskBtn");
  const evModalAskFeedback = document.getElementById("evModalAskFeedback");
  const evModalAskBox = document.getElementById("evModalAskBox");
  const evModalAskAnswer = document.getElementById("evModalAskAnswer");
  const evModalAskMeta = document.getElementById("evModalAskMeta");
  const evModalAskSaveKbBtn = document.getElementById("evModalAskSaveKbBtn");
  let lastEvAskPayload = null;
  let activeEventObj = null;
  let activeNeighbors = {};
  let evModalPollTimer = null;
  let evModalPollAttempts = 0;

  function syncModalNavButtons(neighbors) {
    const n = neighbors || {};
    const prevTarget = n.prev_clip_id || n.prev_event_id || "";
    const nextTarget = n.next_clip_id || n.next_event_id || "";
    evModalPrevBtn.dataset.targetId = prevTarget;
    evModalNextBtn.dataset.targetId = nextTarget;
    evModalPrevBtn.textContent = n.prev_clip_id ? "← Earlier Clip" : "← Earlier Event";
    evModalNextBtn.textContent = n.next_clip_id ? "Newer Clip →" : "Newer Event →";
    evModalPrevBtn.disabled = !prevTarget;
    evModalNextBtn.disabled = !nextTarget;
    evModalPrevBtn.title = prevTarget ? "Step to previous moment on this camera" : "No earlier clip on this camera";
    evModalNextBtn.title = nextTarget ? "Step to next moment on this camera" : "Already on latest clip";
  }

  function clearEvModalPoll() {
    if (evModalPollTimer) {
      clearTimeout(evModalPollTimer);
      evModalPollTimer = null;
    }
    evModalPollAttempts = 0;
  }

  function closeEventModal() {
    clearEvModalPoll();
    evModalVideo.pause();
    evModalVideo.removeAttribute("src");
    evModalVideo.load();
    eventModal.classList.remove("show");
  }

  function scheduleClipPoll(evId) {
    if (evModalPollAttempts >= 12 || !eventModal.classList.contains("show")) return;
    evModalPollTimer = setTimeout(async () => {
      evModalPollTimer = null;
      if (!eventModal.classList.contains("show") || !activeEventObj || activeEventObj.id !== evId) return;
      evModalPollAttempts += 1;
      try {
        const r = await fetch(apiBase + "api/events/" + encodeURIComponent(evId), { cache: "no-store" });
        const d = await r.json();
        if (r.ok && d.ok && d.event && d.event.clip_url) {
          openEventModal(d.event, d.neighbors);
          return;
        }
      } catch (_err) {}
      scheduleClipPoll(evId);
    }, 3000);
  }

  function openEventModal(ev, neighbors) {
    clearEvModalPoll();
    activeEventObj = ev;
    if (neighbors && typeof neighbors === "object") {
      activeNeighbors = neighbors;
    } else {
      activeNeighbors = {};
    }
    syncModalNavButtons(activeNeighbors);
    evModalTitle.textContent = (ev.camera_name || "Event") + " · " + fmtLocalTime(ev.created_at);
    if (ev.clip_url) {
      evModalImg.style.display = "none";
      evModalRefreshBtn.style.display = "none";
      evModalVideo.style.display = "block";
      if (ev.thumb_url) evModalVideo.poster = apiBase + ev.thumb_url;
      evModalVideo.src = apiBase + ev.clip_url;
      evModalVideo.play().catch(() => {});
      evModalNote.textContent = "Playing recorded alert clip.";
    } else {
      evModalVideo.pause();
      evModalVideo.removeAttribute("src");
      evModalVideo.style.display = "none";
      if (ev.thumb_url) {
        evModalImg.src = apiBase + ev.thumb_url;
        evModalImg.style.display = "block";
      } else {
        evModalImg.style.display = "none";
      }
      evModalRefreshBtn.style.display = ev.severity === "alert" ? "inline-flex" : "none";
      evModalNote.textContent = ev.severity === "alert"
        ? "Snapshot shown — checking automatically while the video clip finishes saving."
        : "Snapshot event (no video clip attached).";
      if (ev.severity === "alert" && ev.id) {
        scheduleClipPoll(ev.id);
      }
    }
    if (ev.matched_rules && ev.matched_rules.length) {
      evModalRules.textContent = "Matched: " + ev.matched_rules.join(" · ");
      evModalRules.style.display = "block";
    } else {
      evModalRules.style.display = "none";
    }
    evModalSummary.textContent = ev.summary || "";
    evModalAnalyzeBtn.style.display = ev.severity === "pending" ? "inline-flex" : "none";
    evModalAnalyzeBtn.disabled = false;
    evModalAnalyzeBtn.textContent = "Analyze Now";
    evModalAskInput.value = "";
    evModalAskBox.classList.remove("show");
    evModalAskAnswer.textContent = "";
    evModalAskMeta.textContent = "";
    setNote(evModalAskFeedback, "", false);
    lastEvAskPayload = null;
    evModalAskSaveKbBtn.disabled = true;
    evModalAskSaveKbBtn.textContent = "Save Answer to KB";
    evModalAskSaveKbBtn.title = "Ask a question first";
    evModalSaveKbBtn.textContent = ev.saved_to_kb ? "Saved to KB" : "Save to KB";
    evModalSaveKbBtn.disabled = Boolean(ev.saved_to_kb) || !healthState.kb_ok;
    eventModal.classList.add("show");
    if (!neighbors && ev.id) {
      fetch(apiBase + "api/events/" + encodeURIComponent(ev.id), { cache: "no-store" })
        .then((r) => r.json())
        .then((d) => {
          if (d && d.ok && d.neighbors && activeEventObj && activeEventObj.id === ev.id) {
            activeNeighbors = d.neighbors;
            syncModalNavButtons(activeNeighbors);
          }
        })
        .catch(() => {});
    }
  }

  async function openEventModalById(evId) {
    try {
      const r = await fetch(apiBase + "api/events/" + encodeURIComponent(evId), { cache: "no-store" });
      const d = await r.json();
      if (!r.ok || !d.ok || !d.event) {
        setNote(eventFeedback, d.error || "Could not find that event clip.", true);
        return;
      }
      openEventModal(d.event, d.neighbors || {});
      try {
        const nextUrl = new URL(window.location.href);
        nextUrl.searchParams.set("event", d.event.id);
        window.history.replaceState(null, "", nextUrl.toString());
      } catch (_err) {}
    } catch (err) {
      setNote(eventFeedback, err.message, true);
    }
  }

  evModalPrevBtn.addEventListener("click", () => {
    const tid = evModalPrevBtn.dataset.targetId || "";
    if (tid) openEventModalById(tid);
  });
  evModalNextBtn.addEventListener("click", () => {
    const tid = evModalNextBtn.dataset.targetId || "";
    if (tid) openEventModalById(tid);
  });
  document.addEventListener("keydown", (e) => {
    if (!eventModal.classList.contains("show")) return;
    const tag = ((e.target && e.target.tagName) || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    if (e.key === "ArrowLeft" && evModalPrevBtn.dataset.targetId) {
      openEventModalById(evModalPrevBtn.dataset.targetId);
    } else if (e.key === "ArrowRight" && evModalNextBtn.dataset.targetId) {
      openEventModalById(evModalNextBtn.dataset.targetId);
    } else if (e.key === "Escape") {
      closeEventModal();
    }
  });

  document.getElementById("evModalCloseBtn").addEventListener("click", closeEventModal);
  evModalVideo.addEventListener("error", () => {
    if (evModalVideo.getAttribute("src")) {
      evModalNote.textContent = "Could not play this video clip in your browser. Tap Refresh Clip to retry.";
      evModalRefreshBtn.style.display = "inline-flex";
    }
  });
  eventModal.addEventListener("click", (e) => { if (e.target === eventModal) closeEventModal(); });
  evModalTimelineBtn.addEventListener("click", () => {
    closeEventModal();
    const tabBtn = document.querySelector('.tab-btn[data-tab="events"]');
    if (tabBtn) tabBtn.click();
  });
  evModalRefreshBtn.addEventListener("click", () => {
    if (activeEventObj && activeEventObj.id) openEventModalById(activeEventObj.id);
  });
  evModalAnalyzeBtn.addEventListener("click", async () => {
    if (!activeEventObj) return;
    evModalAnalyzeBtn.disabled = true;
    evModalAnalyzeBtn.textContent = "Analyzing...";
    const r = await fetch(apiBase + "api/events/" + activeEventObj.id + "/analyze", { method: "POST" });
    const d = await r.json();
    if (r.ok && d.ok && d.event) {
      openEventModal(d.event, activeNeighbors);
      refreshEvents();
    } else {
      evModalAnalyzeBtn.disabled = false;
      evModalAnalyzeBtn.textContent = "Analyze Now";
      evModalNote.textContent = d.error || "Could not analyze snapshot.";
    }
  });
  async function runAskEvent(question) {
    if (!activeEventObj) return;
    const q = String(question || "").trim();
    if (!q) {
      evModalAskInput.focus();
      setNote(evModalAskFeedback, "Enter a question about this alert first.", true);
      return;
    }
    evModalAskBtn.disabled = true;
    evModalAskBtn.textContent = "Inspecting...";
    setNote(evModalAskFeedback, "Analyzing saved alert media...", false);
    try {
      const r = await fetch(apiBase + "api/events/" + activeEventObj.id + "/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, save_to_kb: false })
      });
      const d = await r.json();
      if (r.ok && d.ok) {
        evModalAskAnswer.textContent = d.answer || "";
        evModalAskMeta.textContent = (d.frames_used > 1 ? (d.frames_used + " video frames") : "Snapshot") + " · " + ((d.latency_ms || 0) / 1000).toFixed(1) + "s";
        evModalAskBox.classList.add("show");
        setNote(evModalAskFeedback, "", false);
        lastEvAskPayload = {
          title: "Watch Follow-Up (" + (activeEventObj.camera_name || "Camera") + "): " + q.slice(0, 44),
          content: "Camera: " + (activeEventObj.camera_name || "") + "\\nTime: " + (activeEventObj.created_at || "") + "\\nQuestion: " + q + "\\nAnswer: " + (d.answer || "")
        };
        evModalAskSaveKbBtn.disabled = !healthState.kb_ok;
        evModalAskSaveKbBtn.title = healthState.kb_ok ? "Save this answer to Knowledge Vault" : "Knowledge Vault unavailable";
        evModalAskSaveKbBtn.textContent = "Save Answer to KB";
      } else {
        setNote(evModalAskFeedback, d.error || "Could not inspect this alert.", true);
      }
    } catch (err) {
      setNote(evModalAskFeedback, err.message, true);
    } finally {
      evModalAskBtn.disabled = false;
      evModalAskBtn.textContent = "Ask AI";
    }
  }
  evModalAskBtn.addEventListener("click", () => runAskEvent(evModalAskInput.value));
  evModalAskInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); runAskEvent(evModalAskInput.value); }
  });
  document.querySelectorAll(".ev-ask-chip").forEach((b) => {
    b.addEventListener("click", () => {
      evModalAskInput.value = b.dataset.q || "";
      runAskEvent(evModalAskInput.value);
    });
  });
  evModalAskSaveKbBtn.addEventListener("click", async () => {
    if (!lastEvAskPayload) return;
    evModalAskSaveKbBtn.disabled = true;
    evModalAskSaveKbBtn.textContent = "Saving...";
    const r = await fetch(apiBase + "api/save-note-kb", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(lastEvAskPayload)
    });
    const d = await r.json();
    if (r.ok && d.ok) {
      evModalAskSaveKbBtn.textContent = "Saved to KB";
      setNote(evModalAskFeedback, "Follow-up answer saved to Knowledge Vault.", false);
    } else {
      evModalAskSaveKbBtn.disabled = false;
      evModalAskSaveKbBtn.textContent = "Save Answer to KB";
      setNote(evModalAskFeedback, d.error || "Could not save answer.", true);
    }
  });
  evModalSaveKbBtn.addEventListener("click", async () => {
    if (!activeEventObj) return;
    evModalSaveKbBtn.disabled = true;
    evModalSaveKbBtn.textContent = "Saving...";
    const r = await fetch(apiBase + "api/events/" + activeEventObj.id + "/save-kb", { method: "POST" });
    const d = await r.json();
    if (r.ok && d.ok) {
      activeEventObj.saved_to_kb = true;
      evModalSaveKbBtn.textContent = "Saved to KB";
      refreshEvents();
    } else {
      evModalSaveKbBtn.disabled = false;
      evModalSaveKbBtn.textContent = "Save to KB";
      evModalNote.textContent = d.error || "Could not save event to Knowledge Vault.";
    }
  });

  initClipPresets();
  const initialDeepEventId = new URLSearchParams(window.location.search).get("event");
  if (initialDeepEventId) {
    const tabBtn = document.querySelector('.tab-btn[data-tab="events"]');
    if (tabBtn) tabBtn.click();
    openEventModalById(initialDeepEventId.trim());
    refreshHealth().then(() => {
      setTimeout(() => {
        Promise.all([refreshCameras(), refreshEvents(), refreshStorage()]);
      }, 700);
    });
  } else {
    refreshHealth().then(() => Promise.all([refreshCameras(), refreshEvents(), refreshStorage()]));
  }
})();
</script>
</body>
</html>
"""


def make_handler(engine: WatchEngine):
    class WatchHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            if length > 2_000_000:
                raise ValueError("Request body too large.")
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_HEAD(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in {"/", "/index.html"}:
                body_len = len(WEB_HTML.encode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(body_len))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if path == "/api/health":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            m_clip = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/clip", path)
            if m_clip:
                clip = engine.store.get_event_clip_path(m_clip.group(1))
                if not clip:
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    return
                size = clip.stat().st_size
                range_hdr = str(self.headers.get("Range") or "").strip()
                if range_hdr.startswith("bytes="):
                    try:
                        start_s, end_s = range_hdr[6:].split("-", 1)
                        start = int(start_s) if start_s else 0
                        end = int(end_s) if end_s else size - 1
                        start = max(0, min(start, size - 1))
                        end = max(start, min(end, size - 1))
                        self.send_response(206)
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                        self.send_header("Content-Length", str(end - start + 1))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    except Exception:
                        pass
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            m_thumb = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/thumb", path)
            if m_thumb:
                thumb = engine.store.get_event_thumb_path(m_thumb.group(1))
                if not thumb:
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(thumb.stat().st_size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if path in {"/", "/index.html"}:
                self._send_html(200, WEB_HTML)
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/health":
                auth_header = str(self.headers.get("Authorization") or "")
                vlm_ok, model_id, ai_reason = probe_vlm_endpoint(engine.hub_url, engine.control_hub_url)
                kb_ok = probe_kb_available(engine.control_hub_url, auth_header=auth_header)
                recs = probe_vision_recommendations(engine.control_hub_url, auth_header=auth_header)
                dash_url = f"{engine.control_hub_url.rstrip('/')}/dashboard/" if engine.control_hub_url else "/dashboard/"
                self._send_json(200, {
                    "ok": True,
                    "service": "ramdeck_private_watch",
                    "hub_vlm_ok": vlm_ok,
                    "ai_reason": ai_reason,
                    "model_id": model_id,
                    "dashboard_url": dash_url,
                    "recommended_vision_models": recs,
                    "storage": engine.store.storage_stats(),
                    "ffmpeg_ok": bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
                    "kb_ok": kb_ok,
                    "camera_count": len(engine.store.list_cameras()),
                    "event_count": engine.store.count_events(),
                })
                return
            if path == "/api/storage":
                auth_header = str(self.headers.get("Authorization") or "")
                self._send_json(200, {
                    "ok": True,
                    "stats": engine.store.storage_stats(),
                    "settings": engine.store.get_settings(),
                    "nodes": probe_cluster_storage_nodes(engine.control_hub_url, auth_header=auth_header),
                })
                return
            if path == "/api/cameras":
                self._send_json(200, {"ok": True, "cameras": [sanitize_camera_for_api(c) for c in engine.store.list_cameras()]})
                return
            if path == "/api/cameras/detect-webcams":
                self._send_json(200, {"ok": True, "webcams": detect_local_webcams()})
                return
            m_snap = re.fullmatch(r"/api/cameras/([a-zA-Z0-9_-]+)/snapshot", path)
            if m_snap:
                try:
                    data = engine.get_live_snapshot(m_snap.group(1), max_age_sec=2.0)
                except KeyError:
                    self._send_json(404, {"ok": False, "error": "Camera not found."})
                    return
                except Exception as exc:
                    self._send_json(502, {"ok": False, "error": scrub_credentials_in_text(str(exc))})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/events":
                severity = (qs.get("severity") or [""])[0]
                if "page" in qs or "q" in qs or "camera" in qs or "date" in qs or "has_clip" in qs:
                    res = engine.store.query_events(
                        severity=severity,
                        camera=(qs.get("camera") or [""])[0],
                        q=(qs.get("q") or [""])[0],
                        date=(qs.get("date") or [""])[0],
                        has_clip=str((qs.get("has_clip") or ["0"])[0]).lower() in {"1", "true", "yes"},
                        page=int((qs.get("page") or ["1"])[0] or 1),
                        page_size=int((qs.get("page_size") or ["8"])[0] or 8),
                    )
                    self._send_json(200, {"ok": True, **res})
                else:
                    limit = int((qs.get("limit") or ["50"])[0] or 50)
                    res = engine.store.query_events(severity=severity, page=1, page_size=min(48, max(1, limit)))
                    if limit > 48:
                        res["events"] = engine.store.list_events(severity=severity, limit=limit)
                    self._send_json(200, {"ok": True, **res})
                return
            m_clip = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/clip", path)
            if m_clip:
                clip = engine.store.get_event_clip_path(m_clip.group(1))
                if not clip:
                    self._send_json(404, {"ok": False, "error": "Clip not found."})
                    return
                size = clip.stat().st_size
                range_hdr = str(self.headers.get("Range") or "").strip()
                if range_hdr.startswith("bytes="):
                    try:
                        start_s, end_s = range_hdr[6:].split("-", 1)
                        start = int(start_s) if start_s else 0
                        end = int(end_s) if end_s else size - 1
                        start = max(0, min(start, size - 1))
                        end = max(start, min(end, size - 1))
                        chunk_len = end - start + 1
                        with clip.open("rb") as fh:
                            fh.seek(start)
                            chunk = fh.read(chunk_len)
                        self.send_response(206)
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                    except Exception:
                        pass
                data = clip.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            m = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/thumb", path)
            if m:
                thumb = engine.store.get_event_thumb_path(m.group(1))
                if not thumb:
                    self._send_json(404, {"ok": False, "error": "Thumbnail not found."})
                    return
                data = thumb.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            m_ev_get = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)", path)
            if m_ev_get:
                ev = engine.store.get_event(m_ev_get.group(1))
                if not ev:
                    self._send_json(404, {"ok": False, "error": "Event not found."})
                    return
                neighbors = engine.store.get_event_neighbors(ev["id"])
                self._send_json(200, {"ok": True, "event": ev, "neighbors": neighbors})
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/cameras":
                try:
                    cam = engine.store.add_camera(self._read_json())
                    self._send_json(201, {"ok": True, "camera": sanitize_camera_for_api(cam)})
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": f"Invalid camera payload: {exc}"})
                return
            if path == "/api/cameras/test-webhook":
                body = self._read_json()
                raw_hook = str(body.get("webhook_url") or "").strip()
                cam_id = str(body.get("camera_id") or "").strip()
                cam_name = str(body.get("camera_name") or "Camera").strip() or "Camera"
                existing = engine.store.get_camera(cam_id) if cam_id else None
                if (not raw_hook or "***" in raw_hook) and existing:
                    raw_hook = str(existing.get("webhook_url") or "").strip()
                    cam_name = existing.get("name") or cam_name
                if not raw_hook:
                    self._send_json(400, {"ok": False, "error": "Enter an alert webhook URL first."})
                    return
                thumb_bytes: bytes | None = None
                if existing:
                    try:
                        thumb_bytes = engine.get_live_snapshot(existing["id"], max_age_sec=30.0)
                    except Exception:
                        thumb_bytes = None
                sample_event = {
                    "id": "test-" + uuid.uuid4().hex[:8],
                    "camera_id": existing["id"] if existing else "test",
                    "camera_name": cam_name,
                    "created_at": _utc_now_iso(),
                    "matched_rules": ["Test alert"],
                    "severity": "alert",
                    "summary": f"Test alert from RAMDeck Private Watch ({cam_name}).",
                }
                ok, status_code, msg = send_webhook_notification(raw_hook, sample_event, thumb_bytes=thumb_bytes, timeout=8.0)
                if ok:
                    self._send_json(200, {"ok": True, "target": detect_webhook_target(raw_hook), "status_code": status_code, "message": msg})
                else:
                    self._send_json(502 if status_code else 400, {"ok": False, "target": detect_webhook_target(raw_hook), "status_code": status_code, "error": msg})
                return
            if path == "/api/cameras/test":
                body = self._read_json()
                stype = str(body.get("source_type") or "rtsp").strip().lower()
                surl = str(body.get("source_url") or "").strip()
                cam_id = str(body.get("camera_id") or "").strip()
                if (not surl or "***" in surl) and cam_id:
                    existing = engine.store.get_camera(cam_id)
                    if existing:
                        surl = existing["source_url"]
                        stype = stype or existing["source_type"]
                if not surl:
                    self._send_json(400, {"ok": False, "error": "Enter a stream URL or select a webcam first."})
                    return
                try:
                    raw, _ = grab_frame_from_source(stype, surl, clip_cursor=0)
                    preview = _normalize_jpeg_bytes(raw, max_edge=640, quality=78)
                    data_url = "data:image/jpeg;base64," + base64.b64encode(preview).decode("ascii")
                    self._send_json(200, {"ok": True, "preview_data_url": data_url})
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": scrub_credentials_in_text(str(exc))})
                except Exception as exc:
                    self._send_json(502, {"ok": False, "error": scrub_credentials_in_text(f"Connection test failed: {exc}")})
                return
            m_check = re.fullmatch(r"/api/cameras/([a-zA-Z0-9_-]+)/check", path)
            if m_check:
                try:
                    res = engine.check_camera(m_check.group(1), force=True)
                    self._send_json(200 if res.get("ok") else 502, res)
                except KeyError:
                    self._send_json(404, {"ok": False, "error": "Camera not found."})
                return
            m_rec = re.fullmatch(r"/api/cameras/([a-zA-Z0-9_-]+)/record-clip", path)
            if m_rec:
                body = self._read_json()
                dur = body.get("duration_sec")
                analyze = bool(body.get("analyze", True))
                code, payload = engine.record_camera_clip_event(m_rec.group(1), duration_sec=dur, analyze=analyze)
                self._send_json(code, payload)
                return
            if path == "/api/ask-live":
                body = self._read_json()
                code, payload = engine.ask_live_cameras(str(body.get("question") or ""), camera_id=str(body.get("camera_id") or ""))
                self._send_json(code, payload)
                return
            if path == "/api/daily-briefing":
                body = self._read_json()
                code, payload = engine.generate_daily_briefing(limit=int(body.get("limit") or 30))
                self._send_json(code, payload)
                return
            if path == "/api/save-note-kb":
                auth_header = str(self.headers.get("Authorization") or "")
                body = self._read_json()
                code, payload = engine.save_note_to_kb(str(body.get("title") or ""), str(body.get("content") or ""), auth_header=auth_header)
                self._send_json(code, payload)
                return
            if path == "/api/storage":
                try:
                    updated = engine.store.update_settings(self._read_json())
                    self._send_json(200, {"ok": True, "settings": updated, "stats": engine.store.storage_stats()})
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return
            if path == "/api/events/clear":
                deleted = engine.store.clear_events()
                self._send_json(200, {"ok": True, "deleted": deleted, "stats": engine.store.storage_stats()})
                return
            if path == "/api/switch-model":
                if not engine.control_hub_url:
                    self._send_json(400, {"ok": False, "error": "No RAMDeck Hub connected for model switching."})
                    return
                body = self._read_json()
                auth_header = str(self.headers.get("Authorization") or "")
                headers = {"Authorization": auth_header} if auth_header else None
                try:
                    resp = _http_post_json(
                        f"{engine.control_hub_url.rstrip('/')}/api/v1/inference/assign-primary",
                        {
                            "node_id": str(body.get("node_id") or ""),
                            "model_path": str(body.get("model_path") or ""),
                            "routing_mode": str(body.get("routing_mode") or "standalone_nvme"),
                        },
                        timeout=120.0,
                        headers=headers,
                    )
                    self._send_json(200, {"ok": True, "result": resp})
                except Exception as exc:
                    self._send_json(502, {"ok": False, "error": scrub_credentials_in_text(f"Could not switch model: {exc}")})
                return
            if path == "/api/analyze-clip":
                ct = str(self.headers.get("Content-Type") or "")
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0 or not ct.lower().startswith("multipart/form-data"):
                    self._send_json(400, {"ok": False, "error": "Upload a video file using multipart/form-data."})
                    return
                if length > 90_000_000:
                    self._send_json(400, {"ok": False, "error": "Clip exceeds 64 MB limit."})
                    return
                fields, files = parse_multipart_form(ct, self.rfile.read(length))
                vpair = files.get("video")
                if not vpair:
                    self._send_json(400, {"ok": False, "error": "Missing video upload field."})
                    return
                fname, vbytes = vpair
                suffix = os.path.splitext(fname)[1] or ".mp4"
                rules = _normalize_rules(fields.get("rules", ""))
                cam_name = (fields.get("camera_name") or "Clip Scan").strip()[:60]
                motion_thresh = float(fields.get("motion_threshold") or DEFAULT_MOTION_THRESHOLD)
                sample_frames = int(fields.get("sample_frames") or 6)
                try:
                    res = engine.analyze_clip(
                        video_bytes=vbytes,
                        suffix=suffix,
                        rules=rules,
                        camera_name=cam_name,
                        motion_threshold=motion_thresh,
                        sample_frames=sample_frames,
                    )
                    self._send_json(200, res)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send_json(502, {"ok": False, "error": f"Clip scan failed: {exc}"})
                return
            if path == "/api/events/analyze-pending":
                body = self._read_json()
                code, payload = engine.run_pending_batch(
                    max_events=int(body.get("limit") or 30),
                    require_idle=False,
                )
                self._send_json(code, payload)
                return
            m_ev_analyze = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/analyze", path)
            if m_ev_analyze:
                code, payload = engine.analyze_event(m_ev_analyze.group(1), respect_cooldown=False)
                self._send_json(code, payload)
                return
            m_ev_ask = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/ask", path)
            if m_ev_ask:
                auth_header = str(self.headers.get("Authorization") or "")
                body = self._read_json()
                code, payload = engine.ask_event(
                    m_ev_ask.group(1),
                    str(body.get("question") or ""),
                    save_to_kb=bool(body.get("save_to_kb", False)),
                    auth_header=auth_header,
                )
                self._send_json(code, payload)
                return
            m_kb = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)/save-kb", path)
            if m_kb:
                auth_header = str(self.headers.get("Authorization") or "")
                code, payload = engine.save_event_to_kb(m_kb.group(1), auth_header=auth_header)
                self._send_json(code, payload)
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_PATCH(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            m = re.fullmatch(r"/api/cameras/([a-zA-Z0-9_-]+)", path)
            if not m:
                self._send_json(404, {"ok": False, "error": "Not found"})
                return
            try:
                cam = engine.store.update_camera(m.group(1), self._read_json())
                if not cam:
                    self._send_json(404, {"ok": False, "error": "Camera not found."})
                    return
                self._send_json(200, {"ok": True, "camera": sanitize_camera_for_api(cam)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})

        def do_DELETE(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            m_cam = re.fullmatch(r"/api/cameras/([a-zA-Z0-9_-]+)", path)
            if m_cam:
                ok = engine.store.delete_camera(m_cam.group(1))
                self._send_json(200 if ok else 404, {"ok": ok})
                return
            m_ev = re.fullmatch(r"/api/events/([a-zA-Z0-9_-]+)", path)
            if m_ev:
                ok = engine.store.delete_event(m_ev.group(1))
                self._send_json(200 if ok else 404, {"ok": ok})
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

    return WatchHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="RAMDeck Vision — Private Home Watch server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8768, help="Bind port (default: 8768)")
    parser.add_argument(
        "--hub",
        default=os.environ.get("RAMDECK_HUB_URL", "http://ramdeck.local:8420"),
        help="RAMDeck Hub or direct vision model endpoint URL",
    )
    parser.add_argument(
        "--register-hub",
        default=os.environ.get("RAMDECK_REGISTER_HUB_URL", ""),
        help="Optional RAMDeck Hub URL for /vision/watch/ registration",
    )
    parser.add_argument(
        "--kb-hub",
        default=os.environ.get("RAMDECK_KB_HUB_URL", ""),
        help="Optional RAMDeck Hub URL for Knowledge Vault saves (defaults to --register-hub or --hub)",
    )
    parser.add_argument(
        "--app-id",
        default="watch",
        help="Hub Vision app ID (default: watch)",
    )
    parser.add_argument(
        "--title",
        default="Private Watch",
        help="Display title registered with the Hub (default: Private Watch)",
    )
    parser.add_argument(
        "--data-dir",
        default=os.path.join(os.path.expanduser("~"), ".ramdeck", "vision_watch"),
        help="Local Worker Node folder for SQLite events and thumbnails",
    )
    args = parser.parse_args()

    adv_host = _detect_lan_ip() if args.host in {"0.0.0.0", "::"} else args.host
    register_hub = (args.register_hub or "").strip() or args.hub
    control_hub = (args.kb_hub or "").strip() or register_hub
    app_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(args.app_id or "watch")).lower() or "watch"
    app_title = str(args.title or "Private Watch").strip() or "Private Watch"
    store = WatchStore(args.data_dir)
    engine = WatchEngine(hub_url=args.hub, control_hub_url=control_hub, store=store)
    engine.start_poller()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    _start_hub_registration_loop(
        register_hub,
        app_id=app_id,
        upstream_url=f"http://{adv_host}:{args.port}",
        title=app_title,
        description="Local RTSP and video clip camera alerts powered by your home Hub.",
    )
    print(f"{app_title} ({app_id}) running at http://{adv_host}:{args.port} -> VLM {args.hub}", flush=True)
    if register_hub.rstrip("/") != args.hub.rstrip("/"):
        print(f"  Registered with Hub: {register_hub}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop_poller()
        server.server_close()


if __name__ == "__main__":
    main()
