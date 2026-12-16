# RAMDeck Local AI Music Composer (DIY Auto-Build Project)

Compose multi-track **Format 1 MIDI (`.mid` stems for GarageBand, Logic Pro or FL Studio)** and stereo **`.wav` audio** locally inside **RAMDeck Auto-Build** at `$0/mo` cloud fees.

## Starting Folder Contents
- `music_brief.md`: Key (`D minor`), progression (`Dm9 -> G13 -> Cmaj9 -> A7`), `92 BPM`, and instrument roles.
- `midi_renderer.py`: Zero-pip-dependency helper (`build_midi_and_wav`) converting Python score dictionaries into multi-track `.mid` + FluidSynth stereo `.wav`.
- `verify_track.py`: Automated check verifying `.mid` track count, duration (`>= 18.0s`), and non-silent audio volume.

## Prerequisites
1. **RAMDeck Hub** running a capable local coding model (such as `Qwen3-Coder-30B-A3B-Instruct-Q4_K_M`) with **Lab Mode -> Auto-Build (Beta)** enabled.
2. **FluidSynth + GM SoundFont** (`brew install fluid-synth` on macOS, `sudo apt install fluidsynth fluid-soundfont-gm` on Linux, and place `FluidR3_GM.sf2` in this folder locally — not bundled in git to keep the starter lightweight) or open the generated `.mid` stems directly in **GarageBand / Logic Pro / FL Studio**.

## How to Build It Yourself
1. Open the RAMDeck Dashboard (`http://ramdeck.local:8420/dashboard/`), switch **Chat** to **⚡ Auto-Build -> Edit a Folder on My Computer**, and paste the one-line helper command inside this folder.
2. Ask Auto-Build to read `music_brief.md` and `midi_renderer.py`, write `compose_beat.py` creating Take 1 (`output/track_v1.mid` and `output/track_v1.wav`), and verify with:
   ```bash
   python3 compose_beat.py && python3 verify_track.py output/track_v1.mid output/track_v1.wav --min-tracks 4
   ```
3. Send a plain-English follow-up prompt adding **String Ensemble (`program 48`)** pads and an octave-lifted Vibraphone lead in bars 5–8 to export `output/track_v2.mid` and `output/track_v2.wav`, verified with `--min-tracks 5`.

— The TradeMAV Team
