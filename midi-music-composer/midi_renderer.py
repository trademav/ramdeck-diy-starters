"""Zero-dependency Standard MIDI File (Format 1) + FluidSynth stereo WAV renderer."""

from __future__ import annotations

import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUTPUT_DIR = HERE / "output"
SOUNDFONT = HERE / "FluidR3_GM.sf2"
TPQ = 480


def _encode_vlq(value: int) -> bytes:
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def chord_hits(
    bar_idx: int,
    pitches: list[int],
    beats: tuple[float, ...] = (0.0, 2.0),
    dur: float = 1.75,
    vel: int = 72,
) -> list[list[float]]:
    """Build polyphonic chord hits across a 4/4 bar starting at `bar_idx * 4.0`."""
    base = bar_idx * 4.0
    return [[base + float(b), dur, int(p), vel] for b in beats for p in pitches]


def pad_bar(bar_idx: int, pitches: list[int], dur: float = 3.9, vel: int = 56) -> list[list[float]]:
    """Build warm sustained pad chords spanning a full 4/4 bar."""
    base = bar_idx * 4.0
    return [[base, dur, int(p), vel] for p in pitches]


def drum_bar(
    bar_idx: int,
    kick_beats: tuple[float, ...] = (0.0, 2.5),
    snare_beats: tuple[float, ...] = (1.0, 3.0),
    hat_step: float = 0.5,
) -> list[list[float]]:
    """Build Kick (36), Snare (38), and swinging Closed/Open Hats (42/46) for one bar."""
    base = bar_idx * 4.0
    out: list[list[float]] = []
    for b in kick_beats:
        out.append([base + float(b), 0.35, 36, 94])
    for b in snare_beats:
        out.append([base + float(b), 0.3, 38, 84])
    steps = max(1, int(round(4.0 / max(0.25, hat_step))))
    for i in range(steps):
        pos = base + i * hat_step
        is_open = i == steps - 1
        out.append([pos, 0.35 if is_open else 0.18, 46 if is_open else 42, 66 if is_open else 56])
    return out


def build_midi_and_wav(score: dict[str, Any], stem_name: str = "track_v1") -> dict[str, Any]:
    """Write Format 1 multi-track `.mid` into `output/<stem_name>.mid` and render `.wav` via FluidSynth."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    bpm = max(60, min(160, int(round(float(score.get("bpm") or 92)))))
    tracks = score.get("tracks") or []
    if not tracks:
        raise ValueError("Score must contain at least one track")

    us_per_beat = int(round(60_000_000 / bpm))
    t0 = bytearray(b"\x00\xFF\x58\x04\x04\x02\x18\x08\x00\xFF\x51\x03" + us_per_beat.to_bytes(3, "big") + b"\x00\xFF\x2F\x00")
    chunks: list[bytes] = [b"MTrk" + struct.pack(">I", len(t0)) + bytes(t0)]

    total_notes = 0
    track_count = 0
    for tr in tracks:
        ch = max(0, min(15, int(tr.get("channel", 0))))
        prog = max(0, min(127, int(tr.get("program", 0))))
        name = str(tr.get("name") or f"Track {track_count + 1}")[:40]
        events: list[tuple[int, int, int, int, int]] = []
        for ev in tr.get("notes") or []:
            if not isinstance(ev, (list, tuple)) or len(ev) < 4:
                continue
            beat, dur = float(ev[0]), float(ev[1])
            pitch, vel = max(21, min(108, int(round(float(ev[2]))))), max(20, min(127, int(round(float(ev[3])))))
            if beat < 0.0 or beat >= 32.0 or dur <= 0.01:
                continue
            dur = min(dur, 32.5 - beat)
            t_on = int(round(beat * TPQ))
            t_off = max(t_on + 24, int(round((beat + dur) * TPQ)))
            events.append((t_on, 1, 0x90 | ch, pitch, vel))
            events.append((t_off, 0, 0x80 | ch, pitch, 0))
            total_notes += 1
        if not events:
            continue
        track_count += 1
        events.sort(key=lambda x: (x[0], x[1], x[3]))
        tb = bytearray()
        nb = name.encode("ascii", errors="ignore")
        tb += b"\x00\xFF\x03" + _encode_vlq(len(nb)) + nb
        if ch != 9:
            tb += b"\x00" + bytes([0xC0 | ch, prog, 0x00, 0xB0 | ch, 91, 48])
        else:
            tb += b"\x00" + bytes([0xB0 | ch, 91, 22])
        prev = 0
        for tick, _, st, d1, d2 in events:
            tb += _encode_vlq(max(0, tick - prev)) + bytes([st, d1, d2])
            prev = tick
        tb += b"\x00\xFF\x2F\x00"
        chunks.append(b"MTrk" + struct.pack(">I", len(tb)) + bytes(tb))

    mid_path = OUTPUT_DIR / f"{stem_name}.mid"
    mid_path.write_bytes(b"MThd" + struct.pack(">IHHH", 6, 1, len(chunks), TPQ) + b"".join(chunks))

    wav_path = OUTPUT_DIR / f"{stem_name}.wav"
    if shutil.which("fluidsynth") and SOUNDFONT.exists():
        raw_wav = OUTPUT_DIR / f"{stem_name}.raw.wav"
        subprocess.run(
            ["fluidsynth", "-ni", "-g", "0.85", "-R", "1", "-C", "1", "-r", "44100", "-F", str(raw_wav), str(SOUNDFONT), str(mid_path)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if shutil.which("ffmpeg"):
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(raw_wav), "-af", "loudnorm=I=-15:TP=-1.5:LRA=9", "-ar", "44100", "-ac", "2", str(wav_path)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            raw_wav.unlink(missing_ok=True)
        else:
            raw_wav.replace(wav_path)

    return {
        "mid_path": str(mid_path),
        "wav_path": str(wav_path),
        "music_tracks": track_count,
        "total_notes": total_notes,
        "bpm": bpm,
    }
