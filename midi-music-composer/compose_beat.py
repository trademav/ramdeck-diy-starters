#!/usr/bin/env python3
"""Render 8-bar D-minor progression with Electric Piano, Bass, Vibraphone, and Drums."""

from midi_renderer import build_midi_and_wav, chord_hits, drum_bar, pad_bar

# D-minor progression: Dm9 -> G13 -> Cmaj9 -> A7 -> Dm9 -> G13 -> Cmaj9 -> Dm9
progression = [
    ([50, 57, 60, 64, 69], 38),  # Dm9, bass D2
    ([53, 55, 59, 64, 69], 43),  # G13, bass G2
    ([48, 55, 59, 62, 64], 36),  # Cmaj9, bass C2
    ([49, 55, 57, 64, 67], 33),  # A7, bass A1
    ([50, 57, 60, 64, 69], 38),  # Dm9, bass D2
    ([53, 55, 59, 64, 69], 43),  # G13, bass G2
    ([48, 55, 59, 62, 64], 36),  # Cmaj9, bass C2
    ([50, 57, 60, 64, 69], 38),  # Dm9, bass D2
]

# Electric Piano (channel 0, GM4)
def electric_piano_chord(bar_idx, pitches, bass):
    return chord_hits(bar_idx, pitches, beats=(0.0, 2.0), dur=1.75, vel=72)

# Electric Bass (channel 1, GM33)
def electric_bass_groove(bar_idx, bass_pitch):
    base = bar_idx * 4.0
    return [[base + 0.0, 3.9, bass_pitch, 90], [base + 2.0, 3.9, bass_pitch, 90]]

# Vibraphone Lead (channel 2, GM11)
def vibraphone_lead(bar_idx):
    base = bar_idx * 4.0
    # D minor scale: D(62), E(64), F(65), G(67), A(69), B(71), C(72)
    melody = [62, 64, 65, 67, 69, 71, 72]
    notes = []
    for i, pitch in enumerate(melody):
        if i % 2 == 0:
            notes.append([base + 0.5 * i, 0.75, pitch, 80])
        else:
            notes.append([base + 0.5 * i, 0.75, pitch, 80])
    return notes

# String Ensemble (channel 3, GM48) - pad chords on bars 4-7 (bars 5-8)
def string_ensemble_pad(bar_idx, chord_pitches):
    if 3 <= bar_idx <= 6:  # bars 4-7 (0-indexed)
        return pad_bar(bar_idx, chord_pitches)
    return []

# Drums (channel 9, GM0)
def drum_pattern(bar_idx):
    return drum_bar(bar_idx, kick_beats=(0.0, 2.5), snare_beats=(1.0, 3.0), hat_step=0.5)

# Build the score
score = {
    "bpm": 92,
    "tracks": [
        {
            "name": "Electric Piano",
            "channel": 0,
            "program": 4,
            "notes": [],
        },
        {
            "name": "Electric Bass",
            "channel": 1,
            "program": 33,
            "notes": [],
        },
        {
            "name": "Vibraphone Lead",
            "channel": 2,
            "program": 11,
            "notes": [],
        },
        {
            "name": "Drums",
            "channel": 9,
            "program": 0,
            "notes": [],
        },
    ],
}

# Build v2 score with additional String Ensemble track
v2_score = {
    "bpm": 92,
    "tracks": [
        {
            "name": "Electric Piano",
            "channel": 0,
            "program": 4,
            "notes": [],
        },
        {
            "name": "Electric Bass",
            "channel": 1,
            "program": 33,
            "notes": [],
        },
        {
            "name": "Vibraphone Lead",
            "channel": 2,
            "program": 11,
            "notes": [],
        },
        {
            "name": "String Ensemble",
            "channel": 3,
            "program": 48,
            "notes": [],
        },
        {
            "name": "Drums",
            "channel": 9,
            "program": 0,
            "notes": [],
        },
    ],
}

# Populate tracks with notes
for bar_idx, (chord_pitches, bass_pitch) in enumerate(progression):
    # Electric Piano
    score["tracks"][0]["notes"].extend(electric_piano_chord(bar_idx, chord_pitches, bass_pitch))
    # Electric Bass
    score["tracks"][1]["notes"].extend(electric_bass_groove(bar_idx, bass_pitch))
    # Vibraphone Lead
    score["tracks"][2]["notes"].extend(vibraphone_lead(bar_idx))
    # Drums
    score["tracks"][3]["notes"].extend(drum_pattern(bar_idx))
    
    # String Ensemble (v2)
    v2_score["tracks"][0]["notes"].extend(electric_piano_chord(bar_idx, chord_pitches, bass_pitch))
    # Electric Bass
    v2_score["tracks"][1]["notes"].extend(electric_bass_groove(bar_idx, bass_pitch))
    # Vibraphone Lead (lifted +12 semitones on bars 4-7)
    if 3 <= bar_idx <= 6:  # bars 4-7 (0-indexed)
        # Lift notes +12 semitones
        lifted_notes = vibraphone_lead(bar_idx)
        for note in lifted_notes:
            note[2] += 12  # Raise pitch by 12 semitones
        v2_score["tracks"][2]["notes"].extend(lifted_notes)
    else:
        v2_score["tracks"][2]["notes"].extend(vibraphone_lead(bar_idx))
    # String Ensemble pad chords on bars 4-7
    v2_score["tracks"][3]["notes"].extend(string_ensemble_pad(bar_idx, chord_pitches))
    # Drums
    v2_score["tracks"][4]["notes"].extend(drum_pattern(bar_idx))

# Render MIDI and WAV
build_midi_and_wav(score, "track_v1")
build_midi_and_wav(v2_score, "track_v2")