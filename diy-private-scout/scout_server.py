#!/usr/bin/env python3
"""Zero-dependency local AI scout that screens RSS, Atom, JSON, and web feeds via RAMDeck."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from html import unescape
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
EXAMPLE_CONFIG_PATH = APP_DIR / "watches.example.json"
CONFIG_PATH = DATA_DIR / "scout_config.json"
STATE_PATH = DATA_DIR / "scout_state.json"
JOURNAL_PATH = DATA_DIR / "scout_journal.jsonl"
INDEX_HTML_PATH = APP_DIR / "index.html"

DEFAULT_HUB_URL = "http://ramdeck.local:8420"
DEFAULT_PORT = 8787
MAX_SEEN_IDS = 2000
MAX_HISTORY_ITEMS = 200
# Rough blended cloud frontier-model rate ($/1M tokens) for savings display only.
CLOUD_REFERENCE_USD_PER_MTOK = 5.00

_STANDARD_UA = "Mozilla/5.0 (compatible; RAMDeckPrivateScout/1.0; +https://ramdeck.com)"
_SEC_UA = "RAMDeckPrivateScout/1.0 (local-rss-reader; contact: support@ramdeck.com)"
_STRIP_TAG_RE = re.compile(r"<[^>]+>")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I | re.M)
_WS_RE = re.compile(r"\s+")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_text(raw: str, max_len: int = 1200) -> str:
    if not raw:
        return ""
    txt = unescape(raw)
    txt = _STRIP_TAG_RE.sub(" ", txt)
    txt = _WS_RE.sub(" ", txt).strip()
    return txt[:max_len]


def _make_item_id(watch_id: str, guid_or_link: str, title: str) -> str:
    basis = f"{watch_id}|{guid_or_link.strip()}|{title.strip()}".encode("utf-8", errors="ignore")
    return hashlib.sha256(basis).hexdigest()[:20]


class _SimpleHTMLTextExtractor(HTMLParser):
    """Extracts page title and visible body text from plain HTML pages."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        low = tag.lower()
        if low in ("script", "style", "noscript", "svg"):
            self._skip_depth += 1
        elif low == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in ("script", "style", "noscript", "svg") and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = data.strip()
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        else:
            self.text_parts.append(cleaned)


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _find_child_text(elem: ET.Element, *names: str) -> str:
    want = {n.lower() for n in names}
    for child in elem:
        if _local_tag(child.tag) in want:
            if child.text and child.text.strip():
                return child.text.strip()
            inner = "".join(child.itertext()).strip()
            if inner:
                return inner
    return ""


def _find_atom_link(elem: ET.Element) -> str:
    first_href = ""
    for child in elem:
        if _local_tag(child.tag) == "link":
            href = (child.attrib.get("href") or "").strip()
            if href:
                rel = (child.attrib.get("rel") or "alternate").lower()
                if rel == "alternate":
                    return href
                if not first_href:
                    first_href = href
            elif child.text and child.text.strip():
                return child.text.strip()
    return first_href


def parse_feed_payload(raw_bytes: bytes, content_type: str, source_url: str, max_items: int = 10) -> list[dict[str, str]]:
    """Parses RSS 2.0, Atom, JSON Feed/list, or plain HTML into normalized item dicts."""
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if not text:
        return []
    ctype = (content_type or "").lower()

    # 1. JSON Feed or JSON list of dicts
    if "json" in ctype or text.startswith(("{", "[")):
        try:
            obj = json.loads(text)
            raw_list: list[Any] = []
            if isinstance(obj, list):
                raw_list = obj
            elif isinstance(obj, dict):
                for key in ("items", "entries", "results", "data", "articles"):
                    if isinstance(obj.get(key), list):
                        raw_list = obj[key]
                        break
            items: list[dict[str, str]] = []
            for entry in raw_list[:max_items]:
                if not isinstance(entry, dict):
                    continue
                title = _clean_text(str(entry.get("title") or entry.get("headline") or entry.get("name") or ""), 220)
                link = str(entry.get("url") or entry.get("link") or entry.get("id") or source_url).strip()
                summary = _clean_text(
                    str(entry.get("summary") or entry.get("content_text") or entry.get("content_html") or entry.get("description") or ""),
                    1200,
                )
                pub = str(entry.get("date_published") or entry.get("published") or entry.get("updated") or "").strip()
                guid = str(entry.get("id") or link or title)
                if title or summary:
                    items.append(
                        {
                            "guid": guid,
                            "title": title or summary[:90],
                            "link": link,
                            "summary": summary,
                            "published": pub,
                            "source_url": source_url,
                        }
                    )
            if items:
                return items
        except json.JSONDecodeError:
            pass

    # 2. RSS 2.0 or Atom XML (namespace-agnostic)
    if text.startswith("<") and ("<rss" in text[:600].lower() or "<feed" in text[:600].lower() or "<item" in text.lower() or "<entry" in text.lower()):
        try:
            root = ET.fromstring(raw_bytes)
            xml_items = [el for el in root.iter() if _local_tag(el.tag) in ("item", "entry")]
            if xml_items:
                out: list[dict[str, str]] = []
                for el in xml_items[:max_items]:
                    title = _clean_text(_find_child_text(el, "title"), 240)
                    link = _find_atom_link(el) or _find_child_text(el, "link") or source_url
                    summary = _clean_text(_find_child_text(el, "description", "summary", "content", "encoded"), 1200)
                    pub = _clean_text(_find_child_text(el, "pubDate", "updated", "published"), 80)
                    guid = _find_child_text(el, "guid", "id") or link or title
                    if title or summary:
                        out.append(
                            {
                                "guid": guid,
                                "title": title or summary[:90],
                                "link": link.strip(),
                                "summary": summary,
                                "published": pub,
                                "source_url": source_url,
                            }
                        )
                return out
        except ET.ParseError:
            pass

    # 3. Plain HTML webpage fallback (single snapshot item)
    parser = _SimpleHTMLTextExtractor()
    try:
        parser.feed(text)
    except Exception:
        pass
    title = _clean_text(" ".join(parser.title_parts), 220) or source_url
    body = _clean_text(" ".join(parser.text_parts), 1600)
    if not body:
        return []
    return [
        {
            "guid": hashlib.sha256(f"{source_url}|{body[:600]}".encode("utf-8", errors="ignore")).hexdigest()[:16],
            "title": title,
            "link": source_url,
            "summary": body,
            "published": _utc_now_iso(),
            "source_url": source_url,
        }
    ]


def fetch_feed_items(url: str, max_items: int = 8, timeout: float = 15.0) -> list[dict[str, str]]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported feed URL scheme: {url}")
    ua = _SEC_UA if "sec.gov" in (parsed.netloc or "").lower() else _STANDARD_UA
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, text/html;q=0.9, */*;q=0.5"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "")
        raw = resp.read(2 * 1024 * 1024)
    return parse_feed_payload(raw, ctype, url, max_items=max_items)


def _auth_headers(api_key: str) -> dict[str, str]:
    hdrs = {"Content-Type": "application/json"}
    tok = (api_key or "").strip()
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def _extract_model_stem(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    name = re.split(r"[\\/]", txt)[-1].strip()
    return name[:-5] if name.lower().endswith(".gguf") else name


def check_hub_status(hub_url: str, api_key: str = "", timeout: float = 5.0) -> dict[str, Any]:
    base = hub_url.rstrip("/")
    req = urllib.request.Request(f"{base}/v1/models", headers=_auth_headers(api_key))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = [str(m.get("id") or "") for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
        active_model = ""
        try:
            st_req = urllib.request.Request(f"{base}/api/v1/cluster/status", headers=_auth_headers(api_key))
            with urllib.request.urlopen(st_req, timeout=min(4.0, timeout)) as st_resp:
                st_data = json.loads(st_resp.read().decode("utf-8", errors="replace"))
            primary = st_data.get("primary") if isinstance(st_data, dict) else {}
            if isinstance(primary, dict):
                active_model = _extract_model_stem(primary.get("active_model_name") or "")
            if not active_model and isinstance(st_data, dict):
                active_model = _extract_model_stem(
                    st_data.get("active_model_name") or st_data.get("active_model") or ""
                )
        except Exception:
            pass
        return {
            "online": True,
            "hub_url": base,
            "active_model": active_model or (models[0] if models else ""),
            "models": models,
            "error": "",
        }
    except Exception as exc:
        return {
            "online": False,
            "hub_url": base,
            "active_model": "",
            "models": [],
            "error": str(exc),
        }


def parse_llm_verdict(content: str) -> dict[str, Any]:
    """Strips thinking tags / code fences and extracts the first complete JSON verdict object."""
    cleaned = _THINK_BLOCK_RE.sub("", content or "").strip()
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    start = cleaned.find("{")
    if start == -1:
        raise ValueError("No JSON object found in model output")
    data, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    if not isinstance(data, dict):
        raise ValueError("Verdict JSON is not an object")
    raw_score = data.get("score", 0)
    try:
        score = max(0, min(100, int(round(float(raw_score)))))
    except (TypeError, ValueError):
        score = 0
    raw_bullets = data.get("bullets") or []
    bullets = [_clean_text(str(b), 180) for b in raw_bullets if str(b).strip()][:3]
    return {
        "match": bool(data.get("match", False)),
        "score": score,
        "headline": _clean_text(str(data.get("headline") or ""), 160),
        "reason": _clean_text(str(data.get("reason") or ""), 280),
        "bullets": bullets,
    }


def evaluate_item_with_ramdeck(
    *,
    hub_url: str,
    api_key: str,
    model: str,
    watch: dict[str, Any],
    item: dict[str, str],
    timeout: float = 90.0,
) -> tuple[dict[str, Any], int]:
    """Asks the local RAMDeck model to score one feed item against plain-English rules."""
    resolved_model = (model or "").strip() or "default"

    system_msg = (
        "You are a strict personal research & deal alert filter running privately on a home network. "
        "Decide whether the feed item genuinely meets the user's alert criteria. "
        "Reject spam, unrelated products, accessories, routine chatter, opinion listicles, and weak matches. "
        "Keep reason under 20 words and each bullet under 12 words. "
        "Reply ONLY with ONE valid JSON object (no markdown, no extra text):\n"
        '{"match": true/false, "score": 0-100, "headline": "short alert title", '
        '"reason": "one crisp sentence explaining why it matched or was rejected", '
        '"bullets": ["fact 1", "fact 2", "action/note"]}'
    )
    private_notes = (watch.get("private_notes") or "").strip()
    user_msg = (
        f"WATCH NAME: {watch.get('name', 'Custom Watch')}\n"
        f"ALERT CRITERIA: {watch.get('criteria', '')}\n"
        f"PRIVATE NOTES: {private_notes or '(none)'}\n\n"
        f"ITEM TITLE: {item.get('title', '')}\n"
        f"ITEM LINK: {item.get('link', '')}\n"
        f"ITEM PUBLISHED: {item.get('published', '')}\n"
        f"ITEM SUMMARY: {item.get('summary', '')}\n"
    )
    payload: dict[str, Any] = {
        "model": resolved_model,
        "temperature": 0.1,
        "max_tokens": 500,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ],
    }
    req = urllib.request.Request(
        f"{hub_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=_auth_headers(api_key),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 422):
            payload.pop("response_format", None)
            retry_req = urllib.request.Request(
                f"{hub_url.rstrip('/')}/v1/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers=_auth_headers(api_key),
                method="POST",
            )
            with urllib.request.urlopen(retry_req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
        else:
            raise

    choices = body.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")
    usage = body.get("usage") or {}
    tokens = int(usage.get("total_tokens") or 0)
    if tokens <= 0:
        tokens = max(120, (len(system_msg) + len(user_msg) + len(content)) // 4)

    verdict = parse_llm_verdict(content)
    if not verdict["headline"]:
        verdict["headline"] = item.get("title", "")[:140]
    return verdict, tokens


def dispatch_alerts(alerts_cfg: dict[str, Any], watch_name: str, alert_entry: dict[str, Any]) -> list[str]:
    """Dispatches a matched alert across any configured zero-dependency channels."""
    sent_via: list[str] = []
    title = f"[{watch_name}] {alert_entry['headline']} ({alert_entry['score']}/100)"
    bullets_txt = "\n".join(f"- {b}" for b in (alert_entry.get("bullets") or []))
    body = f"{alert_entry.get('reason', '')}\n{bullets_txt}\n{alert_entry.get('link', '')}".strip()

    ntfy_topic = str(alerts_cfg.get("ntfy_topic") or "").strip().strip("/")
    if ntfy_topic:
        try:
            ntfy_url = f"https://ntfy.sh/{urllib.parse.quote(ntfy_topic, safe='')}"
            req = urllib.request.Request(
                ntfy_url,
                data=body.encode("utf-8"),
                headers={
                    "Title": title[:200],
                    "Priority": "high" if int(alert_entry.get("score", 0)) >= 85 else "default",
                    "Click": str(alert_entry.get("link") or ""),
                },
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10).read()
            sent_via.append("ntfy")
        except Exception:
            pass

    discord_url = str(alerts_cfg.get("discord_webhook") or "").strip()
    if discord_url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        try:
            payload = {
                "content": f"**{title}**\n{body[:1800]}",
                "allowed_mentions": {"parse": []},
            }
            req = urllib.request.Request(
                discord_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": _STANDARD_UA},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10).read()
            sent_via.append("discord")
        except Exception:
            pass

    tg_tok = str(alerts_cfg.get("telegram_bot_token") or "").strip()
    tg_chat = str(alerts_cfg.get("telegram_chat_id") or "").strip()
    if tg_tok and tg_chat:
        try:
            tg_url = f"https://api.telegram.org/bot{tg_tok}/sendMessage"
            payload = {"chat_id": tg_chat, "text": f"{title}\n\n{body}"[:3900]}
            req = urllib.request.Request(
                tg_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10).read()
            sent_via.append("telegram")
        except Exception:
            pass

    if bool(alerts_cfg.get("desktop_notify", False)) and sys.platform == "darwin":
        try:
            safe_title = title.replace("\\", "").replace('"', "'")[:80]
            safe_msg = (alert_entry.get("reason") or "").replace("\\", "").replace('"', "'")[:180]
            subprocess.Popen(
                ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            sent_via.append("desktop")
        except Exception:
            pass

    return sent_via


def _default_state() -> dict[str, Any]:
    return {
        "seen_ids": [],
        "alerts": [],
        "blocked": [],
        "last_scan_by_watch": {},
        "stats": {
            "items_screened": 0,
            "noise_blocked": 0,
            "matches_sent": 0,
            "tokens_processed": 0,
        },
        "last_error": "",
    }


def save_alert_to_kb(
    hub_url: str,
    api_key: str,
    watch_name: str,
    alert_entry: dict[str, Any],
    timeout: float = 15.0,
) -> bool:
    """Best-effort save of a matched deal alert into RAMDeck Knowledge Vault."""
    if not hub_url:
        return False
    note_id = f"scout-{alert_entry.get('id', 'alert')}"
    headline = str(alert_entry.get("headline") or alert_entry.get("title") or "Deal Alert")[:60]
    bullets_txt = "\n".join(f"- {b}" for b in (alert_entry.get("bullets") or []))
    content_lines = [
        f"Watch: {watch_name}",
        f"Score: {alert_entry.get('score', 0)}/100",
        f"Title: {alert_entry.get('title', '')}",
        f"Published: {alert_entry.get('published', '')}",
        f"Link: {alert_entry.get('link', '')}",
        "",
        str(alert_entry.get("reason") or ""),
    ]
    if bullets_txt:
        content_lines.extend(["", bullets_txt])
    payload = {
        "note_id": note_id,
        "title": f"Deal Scout ({watch_name}): {headline}",
        "content": "\n".join(content_lines).strip(),
        "recorded_at": str(alert_entry.get("screened_at") or _utc_now_iso()),
        "source": "ramdeck_scout",
        "force": True,
    }
    try:
        req = urllib.request.Request(
            f"{hub_url.rstrip('/')}/api/v1/kb/note",
            data=json.dumps(payload).encode("utf-8"),
            headers=_auth_headers(api_key),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _append_journal(journal_path: Path, entry: dict[str, Any]) -> None:
    try:
        journal_path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(entry)
        row.setdefault("ts", _utc_now_iso())
        with journal_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def load_config(config_path: Path = CONFIG_PATH, hub_override: str = "") -> dict[str, Any]:
    if not config_path.is_file():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        seed = json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
        config_path.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    env_hub = os.environ.get("RAMDECK_HUB_URL", "").strip()
    if hub_override:
        cfg["hub_url"] = hub_override.rstrip("/")
    elif env_hub and cfg.get("hub_url", DEFAULT_HUB_URL) == DEFAULT_HUB_URL:
        cfg["hub_url"] = env_hub.rstrip("/")
    cfg.setdefault("hub_url", DEFAULT_HUB_URL)
    cfg.setdefault("api_key", "")
    cfg.setdefault("model", "")
    cfg.setdefault("alerts", {})
    if isinstance(cfg["alerts"], dict):
        cfg["alerts"].setdefault("save_to_kb", True)
    cfg.setdefault("watches", [])
    return cfg


def save_config(cfg: dict[str, Any], config_path: Path = CONFIG_PATH) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


def load_state(state_path: Path = STATE_PATH) -> dict[str, Any]:
    if not state_path.is_file():
        return _default_state()
    try:
        st = json.loads(state_path.read_text(encoding="utf-8"))
        base = _default_state()
        base.update(st)
        return base
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any], state_path: Path = STATE_PATH) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state["seen_ids"] = list(state.get("seen_ids") or [])[-MAX_SEEN_IDS:]
    state["alerts"] = list(state.get("alerts") or [])[:MAX_HISTORY_ITEMS]
    state["blocked"] = list(state.get("blocked") or [])[:MAX_HISTORY_ITEMS]
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


class ScoutEngine:
    """Thread-safe coordinator for watches, background polling, and local persistence."""

    def __init__(
        self,
        *,
        config_path: Path = CONFIG_PATH,
        state_path: Path = STATE_PATH,
        journal_path: Path = JOURNAL_PATH,
        hub_override: str = "",
    ) -> None:
        self.config_path = config_path
        self.state_path = state_path
        self.journal_path = journal_path
        self.lock = threading.Lock()
        self.scan_lock = threading.Lock()
        self.config = load_config(config_path, hub_override=hub_override)
        self.state = load_state(state_path)
        self.scanning = False
        self.scan_status = "Idle"
        self._stop_event = threading.Event()

    def estimated_cloud_saved_usd(self) -> float:
        toks = int(self.state.get("stats", {}).get("tokens_processed", 0))
        return round((toks / 1_000_000.0) * CLOUD_REFERENCE_USD_PER_MTOK, 4)

    def get_snapshot(self, check_hub: bool = True) -> dict[str, Any]:
        with self.lock:
            cfg = json.loads(json.dumps(self.config))
            st = json.loads(json.dumps(self.state))
            scanning = self.scanning
            scan_status = self.scan_status
        hub_status = (
            check_hub_status(cfg.get("hub_url", DEFAULT_HUB_URL), api_key=cfg.get("api_key", ""))
            if check_hub
            else {"online": None, "hub_url": cfg.get("hub_url", DEFAULT_HUB_URL), "active_model": cfg.get("model", ""), "models": [], "error": ""}
        )
        st["stats"]["estimated_cloud_saved_usd"] = round(
            (int(st["stats"].get("tokens_processed", 0)) / 1_000_000.0) * CLOUD_REFERENCE_USD_PER_MTOK,
            4,
        )
        return {
            "config": cfg,
            "hub": hub_status,
            "stats": st["stats"],
            "alerts": st["alerts"],
            "blocked": st["blocked"],
            "last_scan_by_watch": st["last_scan_by_watch"],
            "last_error": st.get("last_error", ""),
            "scanning": scanning,
            "scan_status": scan_status,
        }

    def update_config(self, new_cfg: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            merged = dict(self.config)
            if "hub_url" in new_cfg:
                merged["hub_url"] = str(new_cfg["hub_url"] or DEFAULT_HUB_URL).strip().rstrip("/")
            if "api_key" in new_cfg:
                merged["api_key"] = str(new_cfg["api_key"] or "").strip()
            if "model" in new_cfg:
                merged["model"] = str(new_cfg["model"] or "").strip()
            if isinstance(new_cfg.get("alerts"), dict):
                merged["alerts"] = {
                    "ntfy_topic": str(new_cfg["alerts"].get("ntfy_topic") or "").strip(),
                    "discord_webhook": str(new_cfg["alerts"].get("discord_webhook") or "").strip(),
                    "telegram_bot_token": str(new_cfg["alerts"].get("telegram_bot_token") or "").strip(),
                    "telegram_chat_id": str(new_cfg["alerts"].get("telegram_chat_id") or "").strip(),
                    "desktop_notify": bool(new_cfg["alerts"].get("desktop_notify", False)),
                    "save_to_kb": bool(new_cfg["alerts"].get("save_to_kb", True)),
                }
            if isinstance(new_cfg.get("watches"), list):
                clean_watches: list[dict[str, Any]] = []
                for w in new_cfg["watches"]:
                    if not isinstance(w, dict):
                        continue
                    wid = re.sub(r"[^a-z0-9_-]", "-", str(w.get("id") or w.get("name") or "watch").lower()).strip("-") or f"watch-{len(clean_watches)+1}"
                    feeds = [str(u).strip() for u in (w.get("feeds") or []) if str(u).strip()]
                    clean_watches.append(
                        {
                            "id": wid,
                            "name": str(w.get("name") or wid).strip()[:100],
                            "category": str(w.get("category") or "Custom").strip()[:40],
                            "enabled": bool(w.get("enabled", True)),
                            "interval_min": max(1, min(1440, int(w.get("interval_min") or 15))),
                            "min_score": max(0, min(100, int(w.get("min_score") or 70))),
                            "feeds": feeds,
                            "criteria": str(w.get("criteria") or "").strip()[:1200],
                            "private_notes": str(w.get("private_notes") or "").strip()[:1200],
                        }
                    )
                merged["watches"] = clean_watches
            self.config = merged
            save_config(merged, self.config_path)
        return self.get_snapshot(check_hub=True)

    def reset_history(self) -> None:
        with self.lock:
            self.state = _default_state()
            save_state(self.state, self.state_path)

    def get_journal_summary(self, limit: int = 200) -> dict[str, Any]:
        safe_limit = max(1, min(1000, int(limit or 200)))
        first_ts = ""
        last_ts = ""
        total_scans = 0
        total_items = 0
        total_matched = 0
        total_blocked = 0
        total_tokens = 0
        alerts: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        entries: list[dict[str, Any]] = []
        if self.journal_path.is_file():
            try:
                with self.journal_path.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(row, dict):
                            continue
                        ts = str(row.get("ts") or "")
                        if ts:
                            if not first_ts or ts < first_ts:
                                first_ts = ts
                            if not last_ts or ts > last_ts:
                                last_ts = ts
                        entries.append(row)
                        if row.get("type") == "scan":
                            total_scans += 1
                        elif row.get("type") == "item":
                            total_items += 1
                            total_tokens += int(row.get("tokens") or 0)
                            if row.get("match"):
                                total_matched += 1
                                alerts.append(row)
                            else:
                                total_blocked += 1
                                blocked.append(row)
            except Exception:
                pass
        alerts.reverse()
        blocked.reverse()
        entries_tail = entries[-safe_limit:]
        entries_tail.reverse()
        return {
            "first_ts": first_ts,
            "last_ts": last_ts,
            "total_scans": total_scans,
            "total_items": total_items,
            "total_matched": total_matched,
            "total_blocked": total_blocked,
            "total_tokens": total_tokens,
            "estimated_cloud_saved_usd": round((total_tokens / 1_000_000.0) * CLOUD_REFERENCE_USD_PER_MTOK, 4),
            "alerts": alerts[:safe_limit],
            "blocked_sample": blocked[:safe_limit],
            "entries": entries_tail,
        }

    def render_demo_receipt_md(self) -> str:
        with self.lock:
            active_watches = [
                w.get("name") or w.get("id")
                for w in (self.config.get("watches") or [])
                if w.get("enabled", True)
            ]
        js = self.get_journal_summary(limit=200)
        lines = [
            "# RAMDeck Private AI Scout — Live Run Receipt",
            "",
            f"- **Active Watches:** {', '.join(active_watches) if active_watches else '(none)'}",
            f"- **Run Window (UTC):** {js['first_ts'] or 'N/A'} → {js['last_ts'] or 'N/A'}",
            f"- **Total Scans:** {js['total_scans']}",
            f"- **Items Screened:** {js['total_items']}",
            f"- **Noise Blocked Locally:** {js['total_blocked']}",
            f"- **Real Alerts Caught:** {js['total_matched']}",
            f"- **Tokens Processed:** {js['total_tokens']:,}",
            "- **Cloud API Spend:** $0.00",
            "",
            "## Real Alerts Caught",
            "",
        ]
        if js["alerts"]:
            for a in js["alerts"]:
                ch = ", ".join(a.get("alerted_via") or []) or "ui"
                lines.append(
                    f"- **[{a.get('ts', '')}] {a.get('headline', a.get('title', ''))}** "
                    f"(Score: {a.get('score', 0)}/100, Watch: {a.get('watch_name', '')}, Sent: {ch})"
                )
                if a.get("reason"):
                    lines.append(f"  - Reason: {a['reason']}")
                if a.get("link"):
                    lines.append(f"  - Link: {a['link']}")
        else:
            lines.append("- No real matches caught yet. Scout continues polling 24/7.")
        lines.extend(["", "## Sample Noise Filtered Out Locally", ""])
        for b in js["blocked_sample"][:20]:
            lines.append(f"- **[{b.get('score', 0)}/100] {b.get('title', '')}** — {b.get('reason', '')}")
        if not js["blocked_sample"]:
            lines.append("- No filtered items recorded yet.")
        lines.append("")
        return "\n".join(lines)

    def run_scan(
        self,
        *,
        watch_id: Optional[str] = None,
        max_items_per_feed: int = 4,
        rescan: bool = False,
        only_due: bool = False,
    ) -> dict[str, Any]:
        if not self.scan_lock.acquire(blocking=False):
            return {"ok": False, "error": "Scan already in progress"}

        max_items_per_feed = max(1, min(15, int(max_items_per_feed)))
        summary = {"ok": True, "screened": 0, "matched": 0, "blocked": 0, "tokens": 0, "errors": [], "new_alerts": [], "new_blocked": []}
        try:
            with self.lock:
                self.scanning = True
                self.scan_status = "Starting scan..."
                cfg = json.loads(json.dumps(self.config))
                seen_set = set(self.state.get("seen_ids") or [])
                last_scans = dict(self.state.get("last_scan_by_watch") or {})

            hub_url = cfg.get("hub_url", DEFAULT_HUB_URL)
            api_key = cfg.get("api_key", "")
            model = cfg.get("model", "")
            alerts_cfg = cfg.get("alerts") or {}

            target_watches = []
            now_ts = time.time()
            for w in cfg.get("watches") or []:
                if watch_id:
                    if w.get("id") == watch_id:
                        target_watches.append(w)
                    continue
                if not w.get("enabled", True):
                    continue
                if only_due:
                    last_iso = last_scans.get(w["id"])
                    if last_iso:
                        try:
                            last_ts = datetime.fromisoformat(last_iso).timestamp()
                            if (now_ts - last_ts) < max(60, int(w.get("interval_min", 15)) * 60):
                                continue
                        except Exception:
                            pass
                target_watches.append(w)

            if not target_watches:
                return summary

            for w in target_watches:
                wname = w.get("name", w["id"])
                fetched: list[dict[str, str]] = []
                for feed_url in w.get("feeds") or []:
                    with self.lock:
                        self.scan_status = f"Fetching feed for {wname}..."
                    try:
                        # Take a balanced sample from each feed URL.
                        per_feed = fetch_feed_items(feed_url, max_items=max_items_per_feed)
                        fetched.extend(per_feed)
                    except Exception as exc:
                        summary["errors"].append(f"{w['id']} feed {feed_url}: {exc}")

                # Cap total evaluated items per watch per run for snappy responses.
                cap = max(max_items_per_feed, min(12, max_items_per_feed * max(1, len(w.get("feeds") or []))))
                fresh: list[tuple[str, dict[str, str]]] = []
                batch_seen: set[str] = set()
                for item in fetched:
                    iid = _make_item_id(w["id"], item.get("guid") or item.get("link") or "", item.get("title") or "")
                    if iid in batch_seen:
                        continue
                    if not rescan and iid in seen_set:
                        continue
                    batch_seen.add(iid)
                    fresh.append((iid, item))
                    if len(fresh) >= cap:
                        break

                min_score = int(w.get("min_score", 70))
                w_screened = 0
                w_matched = 0
                w_blocked = 0
                w_tokens = 0
                w_err_start = len(summary["errors"])
                for idx, (iid, item) in enumerate(fresh, 1):
                    with self.lock:
                        self.scan_status = f"Screening {idx}/{len(fresh)} for {wname}..."
                    try:
                        verdict, tokens = evaluate_item_with_ramdeck(
                            hub_url=hub_url,
                            api_key=api_key,
                            model=model,
                            watch=w,
                            item=item,
                        )
                    except (ValueError, json.JSONDecodeError) as exc:
                        err_msg = f"{w['id']} verdict parse error on '{item.get('title', '')[:60]}': {exc}"
                        summary["errors"].append(err_msg)
                        continue
                    except Exception as exc:
                        err_msg = f"{w['id']} LLM error on '{item.get('title', '')[:60]}': {exc}"
                        summary["errors"].append(err_msg)
                        break

                    is_alert = bool(verdict["match"]) and int(verdict["score"]) >= min_score
                    record = {
                        "id": iid,
                        "watch_id": w["id"],
                        "watch_name": wname,
                        "category": w.get("category", "Custom"),
                        "title": item.get("title", ""),
                        "headline": verdict["headline"],
                        "link": item.get("link", ""),
                        "published": item.get("published", ""),
                        "score": int(verdict["score"]),
                        "reason": verdict["reason"],
                        "bullets": verdict["bullets"],
                        "screened_at": _utc_now_iso(),
                        "tokens": tokens,
                        "alerted_via": [],
                    }
                    if is_alert:
                        sent_via = dispatch_alerts(alerts_cfg, wname, record)
                        if bool(alerts_cfg.get("save_to_kb", True)):
                            if save_alert_to_kb(hub_url, api_key, wname, record):
                                sent_via.append("kb_vault")
                        record["alerted_via"] = sent_via
                    else:
                        if bool(verdict["match"]) and int(verdict["score"]) < min_score:
                            record["reason"] = f"Below threshold ({verdict['score']} < {min_score}): {record['reason']}"

                    w_screened += 1
                    w_tokens += tokens
                    if is_alert:
                        w_matched += 1
                    else:
                        w_blocked += 1

                    _append_journal(
                        self.journal_path,
                        {
                            "type": "item",
                            "ts": record["screened_at"],
                            "watch_id": w["id"],
                            "watch_name": wname,
                            "match": is_alert,
                            "score": record["score"],
                            "title": record["title"],
                            "headline": record["headline"],
                            "reason": record["reason"],
                            "bullets": record["bullets"],
                            "link": record["link"],
                            "published": record["published"],
                            "alerted_via": record["alerted_via"],
                            "tokens": tokens,
                        },
                    )

                    with self.lock:
                        if iid not in self.state["seen_ids"]:
                            self.state["seen_ids"].append(iid)
                        seen_set.add(iid)
                        self.state["stats"]["items_screened"] += 1
                        self.state["stats"]["tokens_processed"] += tokens
                        if is_alert:
                            self.state["stats"]["matches_sent"] += 1
                            self.state["alerts"].insert(0, record)
                            summary["matched"] += 1
                            summary["new_alerts"].append(record)
                        else:
                            self.state["stats"]["noise_blocked"] += 1
                            self.state["blocked"].insert(0, record)
                            summary["blocked"] += 1
                            summary["new_blocked"].append(record)
                        summary["screened"] += 1
                        summary["tokens"] += tokens
                        save_state(self.state, self.state_path)

                _append_journal(
                    self.journal_path,
                    {
                        "type": "scan",
                        "ts": _utc_now_iso(),
                        "watch_id": w["id"],
                        "watch_name": wname,
                        "screened": w_screened,
                        "matched": w_matched,
                        "blocked": w_blocked,
                        "tokens": w_tokens,
                        "errors": summary["errors"][w_err_start:],
                    },
                )

                with self.lock:
                    self.state["last_scan_by_watch"][w["id"]] = _utc_now_iso()
                    self.state["last_error"] = "; ".join(summary["errors"][-3:])
                    save_state(self.state, self.state_path)

            return summary
        finally:
            with self.lock:
                self.scanning = False
                self.scan_status = "Idle"
            self.scan_lock.release()

    def start_background_scheduler(self) -> None:
        def _loop() -> None:
            while not self._stop_event.wait(30.0):
                try:
                    self.run_scan(max_items_per_feed=5, rescan=False, only_due=True)
                except Exception:
                    pass

        threading.Thread(target=_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()


def make_handler(engine: ScoutEngine) -> type[BaseHTTPRequestHandler]:
    class ScoutHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: HTTPStatus, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                html_bytes = INDEX_HTML_PATH.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html_bytes)
                return
            if path == "/api/state":
                self._send_json(HTTPStatus.OK, engine.get_snapshot(check_hub=True))
                return
            if path == "/api/journal":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    lim = int((qs.get("limit") or ["200"])[0])
                except ValueError:
                    lim = 200
                self._send_json(HTTPStatus.OK, engine.get_journal_summary(limit=lim))
                return
            if path == "/api/export-receipt":
                raw = engine.render_demo_receipt_md().encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="ramdeck_scout_receipt.md"')
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
                return

            if path == "/api/config":
                snap = engine.update_config(body)
                self._send_json(HTTPStatus.OK, snap)
                return

            if path == "/api/scan":
                watch_id = str(body.get("watch_id") or "").strip() or None
                max_items = int(body.get("max_items_per_feed") or 3)
                rescan = bool(body.get("rescan", False))
                sync = bool(body.get("sync", False))
                if sync:
                    res = engine.run_scan(watch_id=watch_id, max_items_per_feed=max_items, rescan=rescan)
                    self._send_json(HTTPStatus.OK, res)
                    return
                if engine.scanning:
                    self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": "Scan already running"})
                    return
                threading.Thread(
                    target=engine.run_scan,
                    kwargs={"watch_id": watch_id, "max_items_per_feed": max_items, "rescan": rescan},
                    daemon=True,
                ).start()
                self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "started": True})
                return

            if path == "/api/reset-history":
                engine.reset_history()
                self._send_json(HTTPStatus.OK, engine.get_snapshot(check_hub=False))
                return

            if path == "/api/test-alert":
                with engine.lock:
                    alerts_cfg = dict(engine.config.get("alerts") or {})
                sent = dispatch_alerts(
                    alerts_cfg,
                    "Test Alert",
                    {
                        "headline": "RAMDeck Private AI Scout Connected",
                        "score": 100,
                        "reason": "Your local alert channel is configured and ready ($0/mo).",
                        "bullets": ["Private local filtering active", "No cloud API tokens billed"],
                        "link": "https://ramdeck.com/",
                    },
                )
                self._send_json(HTTPStatus.OK, {"ok": bool(sent), "sent_via": sent})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return ScoutHandler


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="RAMDeck Private AI Scout — zero-dependency deal, RAM, stock & news alert filter.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Web UI port (default: {DEFAULT_PORT})")
    parser.add_argument("--hub", default="", help="Override RAMDeck Hub URL (default: http://ramdeck.local:8420)")
    parser.add_argument("--once", action="store_true", help="Run one scan cycle and exit (great for cron/Task Scheduler)")
    parser.add_argument("--watch", default="", help="Scan only one watch id with --once")
    parser.add_argument("--max-items", type=int, default=4, help="Max items fetched per feed URL (default: 4)")
    parser.add_argument("--rescan", action="store_true", help="Ignore seen cache during --once")
    args = parser.parse_args(argv)

    engine = ScoutEngine(hub_override=args.hub)
    if args.once:
        res = engine.run_scan(
            watch_id=args.watch.strip() or None,
            max_items_per_feed=args.max_items,
            rescan=args.rescan,
        )
        print(json.dumps({
            "screened": res["screened"],
            "matched": res["matched"],
            "blocked": res["blocked"],
            "tokens": res["tokens"],
            "errors": res["errors"],
            "alerts": [{"watch": a["watch_name"], "score": a["score"], "headline": a["headline"], "reason": a["reason"], "link": a["link"]} for a in res["new_alerts"]],
            "blocked_sample": [{"watch": b["watch_name"], "score": b["score"], "title": b["title"], "reason": b["reason"]} for b in res["new_blocked"][:8]],
        }, indent=2))
        return 0 if not res["errors"] or res["screened"] > 0 else 1

    engine.start_background_scheduler()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    print(f"RAMDeck Private AI Scout running at http://{args.host}:{args.port}")
    print(f"Connected Hub target: {engine.config.get('hub_url')}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
