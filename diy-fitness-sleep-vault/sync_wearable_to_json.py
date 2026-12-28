#!/usr/bin/env python3
"""Convert local wearable exports into daily_wellness.json for Fitness & Sleep Vault.

Pure Python 3 standard library — zero cloud uploads, zero third-party packages required.

Supported inputs:
  --apple-health <export.zip|export.xml>   Apple Health export (streaming XML parser)
  --gadgetbridge <Gadgetbridge.db>         Android open-source Gadgetbridge SQLite export
  --csv <wearable.csv>                     Garmin, Oura, Whoop, Fitbit, Strava or Health Connect CSV
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sqlite3
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_OUTPUT = Path.home() / "RAMDeck" / "fitness_vault" / "daily_wellness.json"
DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _num_or_none(raw: Any) -> float | None:
    if raw is None:
        return None
    s = re.sub(r"[^0-9.\-]", "", str(raw).strip())
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_iso_dt(raw: str) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    s = re.sub(r" ([+-]\d{2})(\d{2})$", r"T\1:\2", s)
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    s = re.sub(r"T([+-]\d{2}:\d{2})$", r"\1", s)
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        m = DATE_RE.search(s)
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _date_key(raw: Any) -> str | None:
    m = DATE_RE.search(str(raw or ""))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def parse_apple_health(path: Path) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"steps": 0.0, "rhr": [], "hrv": [], "sleep_min": 0.0, "workout": "", "workout_min": 0.0}
    )

    def _consume(stream: io.BufferedIOBase) -> None:
        for _event, elem in ET.iterparse(stream, events=("end",)):
            tag = elem.tag
            if tag == "Record":
                rtype = elem.attrib.get("type", "")
                start = elem.attrib.get("startDate", "")
                end = elem.attrib.get("endDate", "")
                if rtype == "HKQuantityTypeIdentifierStepCount":
                    dk = _date_key(start)
                    val = _num_or_none(elem.attrib.get("value"))
                    if dk and val is not None:
                        buckets[dk]["steps"] += val
                elif rtype == "HKQuantityTypeIdentifierRestingHeartRate":
                    dk = _date_key(start)
                    val = _num_or_none(elem.attrib.get("value"))
                    if dk and val is not None:
                        buckets[dk]["rhr"].append(val)
                elif rtype == "HKQuantityTypeIdentifierHeartRateVariabilitySDNN":
                    dk = _date_key(start)
                    val = _num_or_none(elem.attrib.get("value"))
                    if dk and val is not None:
                        buckets[dk]["hrv"].append(val)
                elif rtype == "HKCategoryTypeIdentifierSleepAnalysis":
                    val_str = elem.attrib.get("value", "")
                    if "Asleep" in val_str:
                        dk = _date_key(end or start)
                        t1 = _parse_iso_dt(start)
                        t2 = _parse_iso_dt(end)
                        if dk and t1 and t2 and t2 > t1:
                            mins = (t2 - t1).total_seconds() / 60.0
                            if 0 < mins < 1440:
                                buckets[dk]["sleep_min"] += mins
                elem.clear()
            elif tag == "Workout":
                dk = _date_key(elem.attrib.get("startDate", ""))
                if dk:
                    wtype = elem.attrib.get("workoutActivityType", "").replace("HKWorkoutActivityType", "")
                    dur = _num_or_none(elem.attrib.get("duration")) or 0.0
                    b = buckets[dk]
                    if wtype and (not b["workout"] or dur >= b["workout_min"]):
                        b["workout"] = wtype
                    b["workout_min"] += dur
                elem.clear()

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            xml_names = [n for n in zf.namelist() if n.endswith("export.xml")]
            if not xml_names:
                raise ValueError(f"No export.xml found inside {path}")
            with zf.open(xml_names[0], "r") as stream:
                _consume(stream)
    else:
        with path.open("rb") as stream:
            _consume(stream)

    out: list[dict[str, Any]] = []
    for dk in sorted(buckets.keys()):
        b = buckets[dk]
        out.append(
            {
                "date": dk,
                "sleep_hrs": round(b["sleep_min"] / 60.0, 2) if b["sleep_min"] > 0 else None,
                "hrv_ms": round(sum(b["hrv"]) / len(b["hrv"])) if b["hrv"] else None,
                "rhr_bpm": round(sum(b["rhr"]) / len(b["rhr"])) if b["rhr"] else None,
                "steps": round(b["steps"]) if b["steps"] > 0 else None,
                "workout": b["workout"],
                "workout_min": round(b["workout_min"]) if b["workout_min"] > 0 else 0,
                "tags": [],
                "note": "",
            }
        )
    return out


def parse_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            return []
        norm_fields = {
            re.sub(r"[^a-z0-9]+", "_", k.lower()).strip("_"): k for k in reader.fieldnames if k
        }

        def _pick(cands: tuple[str, ...]) -> str | None:
            for c in cands:
                if c in norm_fields:
                    return norm_fields[c]
            for c in cands:
                for nk, orig in norm_fields.items():
                    if c in nk:
                        return orig
            return None

        c_date = _pick(("date", "day", "calendar_date", "cycle_start_time", "timestamp", "sleep_date"))
        if not c_date:
            raise ValueError(f"Could not locate a date column in {path.name} (columns: {reader.fieldnames})")
        c_sleep = _pick(("sleep_hrs", "sleep_hours", "total_sleep_hours", "asleep_hours", "total_sleep", "sleep_duration", "minutes_asleep", "sleep_min", "sleep"))
        c_hrv = _pick(("hrv_ms", "hrv", "avg_hrv", "average_hrv", "hrv_sdnn", "sdnn", "rmssd", "heart_rate_variability"))
        c_rhr = _pick(("rhr_bpm", "rhr", "resting_hr", "resting_heart_rate", "lowest_heart_rate", "avg_resting_hr"))
        c_steps = _pick(("steps", "step_count", "total_steps", "daily_steps"))
        c_workout = _pick(("workout", "activity", "activity_type", "sport", "workout_type"))
        c_wmin = _pick(("workout_min", "duration_min", "active_minutes", "moving_time_min", "exercise_minutes"))
        c_tags = _pick(("tags", "habits"))
        c_note = _pick(("note", "notes", "journal"))

        sleep_is_min = bool(c_sleep and re.search(r"min|duration_min", c_sleep.lower()))
        rows: list[dict[str, Any]] = []
        for row in reader:
            dk = _date_key(row.get(c_date, ""))
            if not dk:
                continue
            sh = _num_or_none(row.get(c_sleep)) if c_sleep else None
            if sh is not None and (sleep_is_min or sh > 20):
                sh = round(sh / 60.0, 2)
            hrv = _num_or_none(row.get(c_hrv)) if c_hrv else None
            rhr = _num_or_none(row.get(c_rhr)) if c_rhr else None
            steps = _num_or_none(row.get(c_steps)) if c_steps else None
            wmin = _num_or_none(row.get(c_wmin)) if c_wmin else None
            raw_tags = str(row.get(c_tags, "") or "") if c_tags else ""
            rows.append(
                {
                    "date": dk,
                    "sleep_hrs": round(sh, 2) if sh is not None else None,
                    "hrv_ms": round(hrv) if hrv is not None else None,
                    "rhr_bpm": round(rhr) if rhr is not None else None,
                    "steps": round(steps) if steps is not None else None,
                    "workout": str(row.get(c_workout, "") or "").strip() if c_workout else "",
                    "workout_min": round(wmin) if wmin is not None else 0,
                    "tags": [t.strip() for t in re.split(r"[;|]", raw_tags) if t.strip()],
                    "note": str(row.get(c_note, "") or "").strip() if c_note else "",
                }
            )
    return rows


def parse_gadgetbridge(db_path: Path) -> list[dict[str, Any]]:
    """Read steps, resting heart rate & sleep minutes from Gadgetbridge's local SQLite DB."""
    buckets: dict[str, dict[str, Any]] = defaultdict(lambda: {"steps": 0.0, "hr": [], "sleep_min": 0.0})
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        sample_tables = [t for t in tables if t.endswith("_ACTIVITY_SAMPLE")]
        for tbl in sample_tables:
            cols = {r[1].upper() for r in con.execute(f'PRAGMA table_info("{tbl}")').fetchall()}
            ts_col = "TIMESTAMP" if "TIMESTAMP" in cols else None
            if not ts_col:
                continue
            step_col = "STEPS" if "STEPS" in cols else None
            hr_col = "HEART_RATE" if "HEART_RATE" in cols else None
            kind_col = "RAW_KIND" if "RAW_KIND" in cols else None
            sel = [ts_col]
            if step_col:
                sel.append(step_col)
            if hr_col:
                sel.append(hr_col)
            if kind_col:
                sel.append(kind_col)
            for row in con.execute(f'SELECT {",".join(sel)} FROM "{tbl}"'):
                rec = dict(zip(sel, row))
                ts = rec.get(ts_col)
                if not ts:
                    continue
                if ts > 10_000_000_000:
                    ts = ts / 1000.0
                dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
                dk = dt.strftime("%Y-%m-%d")
                b = buckets[dk]
                if step_col:
                    st = _num_or_none(rec.get(step_col))
                    if st and st > 0:
                        b["steps"] += st
                if hr_col:
                    hr = _num_or_none(rec.get(hr_col))
                    if hr and 30 <= hr <= 210:
                        b["hr"].append(hr)
                if kind_col:
                    kind = rec.get(kind_col)
                    if kind in (112, 121, 122, 123, 124):
                        b["sleep_min"] += 1.0
    finally:
        con.close()

    out: list[dict[str, Any]] = []
    for dk in sorted(buckets.keys()):
        b = buckets[dk]
        hrs_sorted = sorted(b["hr"])
        rhr = None
        if hrs_sorted:
            low_slice = hrs_sorted[: max(1, len(hrs_sorted) // 10)]
            rhr = round(sum(low_slice) / len(low_slice))
        out.append(
            {
                "date": dk,
                "sleep_hrs": round(b["sleep_min"] / 60.0, 2) if b["sleep_min"] > 0 else None,
                "hrv_ms": None,
                "rhr_bpm": rhr,
                "steps": round(b["steps"]) if b["steps"] > 0 else None,
                "workout": "",
                "workout_min": 0,
                "tags": [],
                "note": "",
            }
        )
    return out


def merge_days(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for src in (existing, incoming):
        for r in src:
            dk = _date_key(r.get("date"))
            if not dk:
                continue
            prev = by_date.setdefault(
                dk,
                {
                    "date": dk,
                    "sleep_hrs": None,
                    "hrv_ms": None,
                    "rhr_bpm": None,
                    "steps": None,
                    "workout": "",
                    "workout_min": 0,
                    "tags": [],
                    "note": "",
                },
            )
            for k in ("sleep_hrs", "hrv_ms", "rhr_bpm", "steps"):
                if r.get(k) is not None:
                    prev[k] = r[k]
            if r.get("workout"):
                prev["workout"] = r["workout"]
            if r.get("workout_min"):
                prev["workout_min"] = r["workout_min"]
            if r.get("tags"):
                prev["tags"] = list(dict.fromkeys([*prev["tags"], *r["tags"]]))
            if r.get("note"):
                prev["note"] = r["note"]
    return [by_date[k] for k in sorted(by_date.keys())]


def request_hub_brief(days: list[dict[str, Any]], hub_url: str, api_key: str) -> str:
    recent = days[-7:]
    summary = "\n".join(
        f"{d['date']}: sleep={d['sleep_hrs']}h, hrv={d['hrv_ms']}ms, rhr={d['rhr_bpm']}bpm, steps={d['steps']}, tags={d['tags']}"
        for d in recent
    )
    payload = {
        "model": "default",
        "temperature": 0.1,
        "max_tokens": 220,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Give a concise 3-sentence morning fitness and recovery recap strictly from these logs. "
                    "Do not give medical advice.\n\n" + summary
                ),
            },
            {"role": "user", "content": "Summarize my last 7 days and suggest one recovery habit for today."},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        f"{hub_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return str(body["choices"][0]["message"]["content"]).strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="Convert local wearable exports to daily_wellness.json")
    ap.add_argument("--apple-health", type=Path, help="Path to Apple Health export.zip or export.xml")
    ap.add_argument("--gadgetbridge", type=Path, help="Path to Android Gadgetbridge.db SQLite file")
    ap.add_argument("--csv", type=Path, help="Path to wearable CSV export")
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output daily_wellness.json path")
    ap.add_argument("--merge", action="store_true", help="Merge into existing output JSON without losing tags/notes")
    ap.add_argument("--brief", action="store_true", help="Ask your local RAMDeck Hub for a 7-day morning recap")
    ap.add_argument("--hub-url", default="http://ramdeck.local:8420", help="RAMDeck Hub URL")
    ap.add_argument("--api-key", default="", help="Optional Hub access key")
    args = ap.parse_args()

    sources: list[str] = []
    incoming: list[dict[str, Any]] = []

    if args.apple_health:
        incoming = merge_days(incoming, parse_apple_health(args.apple_health))
        sources.append("Apple Health")
    if args.gadgetbridge:
        incoming = merge_days(incoming, parse_gadgetbridge(args.gadgetbridge))
        sources.append("Gadgetbridge")
    if args.csv:
        incoming = merge_days(incoming, parse_csv(args.csv))
        sources.append("CSV")

    if not sources:
        ap.error("Provide at least one input: --apple-health, --gadgetbridge or --csv")

    existing: list[dict[str, Any]] = []
    if args.merge and args.output.exists():
        prev_obj = json.loads(args.output.read_text(encoding="utf-8"))
        existing = prev_obj.get("days", []) if isinstance(prev_obj, dict) else []

    final_days = merge_days(existing, incoming)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": " + ".join(sources),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "days": final_days,
    }
    args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {len(final_days)} days to {args.output} ({payload['source']})")

    if args.brief and final_days:
        try:
            print("\n--- Morning Recap ---")
            print(request_hub_brief(final_days, args.hub_url, args.api_key))
        except urllib.error.URLError as exc:
            print(f"Hub recap unavailable: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
