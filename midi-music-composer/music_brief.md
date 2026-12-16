# Creative Brief — Local 8-Bar Lo-Fi Chill-Hop Track

- **Tempo:** `92 BPM` (`4/4` time, `8 bars = 32 beats`)
- **Starter Helpers (`from midi_renderer import build_midi_and_wav, chord_hits, drum_bar, pad_bar`):**
  - `chord_hits(bar_idx, pitches, beats=(0.0, 2.0), dur=1.75, vel=72)` emits polyphonic Rhodes chords per bar.
  - `drum_bar(bar_idx, kick_beats=(0.0, 2.5), snare_beats=(1.0, 3.0), hat_step=0.5)` emits Kick + Snare + Hats per bar.
  - `pad_bar(bar_idx, pitches, dur=3.9, vel=56)` emits sustained String Ensemble pads across bars.
  - Keep `compose_beat.py` clean and loop-driven (~35–45 lines) using these helpers and concise `verify_track.py` checks (`--build --min-tracks 4` for `track_v1`, `--build --min-tracks 5` for `track_v2`).
- **Key & Progression:** D minor / C major extensions (`~21s–25s` full loop)
  - Bar 1: `Dm9` (`[50, 57, 60, 64, 69]`, bass root `D2 = 38`)
  - Bar 2: `G13` (`[53, 55, 59, 64, 69]`, bass root `G2 = 43` or `G1 = 31`)
  - Bar 3: `Cmaj9` (`[48, 55, 59, 62, 64]`, bass root `C2 = 36`)
  - Bar 4: `A7` (`[49, 55, 57, 64, 67]`, bass root `A1 = 33`)
  - Bar 5: `Dm9` | Bar 6: `G13` | Bar 7: `Cmaj9` | Bar 8: `Dm9` (home resolution)

## Take 1 Instruments (`track_v1`)
1. **Electric Piano** (`channel 0`, GM `program 4`): Warm Rhodes chord hits with subtle lo-fi syncopation (`beat 0.0` dur `1.75` and `beat 2.0` dur `1.75`), velocity `64–78`.
2. **Electric Bass** (`channel 1`, GM `program 33`): Deep groovy root & fifth notes (`velocity 84–96`).
3. **Vibraphone Lead** (`channel 2`, GM `program 11`): Melodic D minor / Dorian top line (`MIDI 62–79`) with natural breathing rests, velocity `74–92`.
4. **Drums** (`channel 9`, GM `program 0`): Laid-back groove (`Kick=36`, `Snare=38`, `Closed Hat=42`, `Open Hat=46`).

## Take 2 Remix Target (`track_v2`)
- Preserve Take 1 (`output/track_v1.mid` and `output/track_v1.wav`).
- Layer **String Ensemble** (`channel 3`, GM `program 48`) sustained pads in bars 5–8 (`beats 16..32`, soft velocity `50–62`), lift the **Vibraphone Lead** `+12` semitones higher in bars 5–8, and weave walking bass passing notes at bar transitions.
