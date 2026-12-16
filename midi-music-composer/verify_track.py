"""Verify rendered MIDI and WAV track integrity for RAMDeck Auto-Build."""

from __future__ import annotations

import argparse
import re
import struct
import subprocess
import sys
from pathlib import Path


def parse_midi_info(mid_path: Path) -> tuple[int, int]:
    raw = mid_path.read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise AssertionError(f"Invalid MIDI header in {mid_path}")
    _, fmt, ntrks, tpq = struct.unpack(">IHHH", raw[4:14])
    pos = 14
    active_tracks = 0
    for _ in range(ntrks):
        if pos + 8 > len(raw) or raw[pos : pos + 4] != b"MTrk":
            raise AssertionError(f"Corrupt MTrk chunk in {mid_path}")
        tlen = struct.unpack(">I", raw[pos + 4 : pos + 8])[0]
        chunk = raw[pos + 8 : pos + 8 + tlen]
        if any(0x90 <= b <= 0x9F for b in chunk):
            active_tracks += 1
        pos += 8 + tlen
    return active_tracks, tpq


def check_wav(wav_path: Path) -> tuple[float, float, float]:
    dur = float(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(wav_path)],
            text=True,
        ).strip()
    )
    vd = subprocess.run(["ffmpeg", "-i", str(wav_path), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, check=True)
    m_mean = re.search(r"mean_volume:\s*([-0-9.]+)\s*dB", vd.stderr)
    m_max = re.search(r"max_volume:\s*([-0-9.]+)\s*dB", vd.stderr)
    mean_db = float(m_mean.group(1)) if m_mean else -99.0
    max_db = float(m_max.group(1)) if m_max else -99.0
    return dur, mean_db, max_db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mid_path", type=Path)
    ap.add_argument("wav_path", type=Path)
    ap.add_argument("--min-tracks", type=int, default=4)
    ap.add_argument("--build", action="store_true", help="Run compose_beat.py before validating outputs")
    args = ap.parse_args()

    if args.build:
        compose_script = Path(__file__).resolve().parent / "compose_beat.py"
        if not compose_script.exists():
            raise SystemExit(f"Missing build script: {compose_script}")
        subprocess.run([sys.executable, str(compose_script)], check=True)

    if not args.mid_path.exists():
        raise SystemExit(f"Missing MIDI file: {args.mid_path}")
    if not args.wav_path.exists():
        raise SystemExit(f"Missing WAV file: {args.wav_path}")

    ntrks, tpq = parse_midi_info(args.mid_path)
    if ntrks < args.min_tracks:
        raise SystemExit(f"Expected >= {args.min_tracks} active MIDI tracks, found {ntrks}")

    dur, mean_db, max_db = check_wav(args.wav_path)
    if dur < 18.0:
        raise SystemExit(f"Expected WAV duration >= 18.0s for 8 bars @ 92 BPM, got {dur:.2f}s")
    if mean_db < -32.0 or max_db < -10.0:
        raise SystemExit(f"Audio too quiet/silent: mean={mean_db} dB, max={max_db} dB")

    print(f"PASS: {args.mid_path.name} ({ntrks} active tracks, {tpq} TPQ) | {args.wav_path.name} ({dur:.2f}s, mean={mean_db:.1f} dB, max={max_db:.1f} dB)")


if __name__ == "__main__":
    main()
