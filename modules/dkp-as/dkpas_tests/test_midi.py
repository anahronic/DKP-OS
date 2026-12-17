# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MIDI tests — SMF roundtrip, quantize, scheduler (AT-13)."""
import os
import numpy as np
import pytest

from dkpas.midi import (
    StandardMidiFile, MidiTrack, MidiEvent, parse_smf_bytes, write_smf_bytes,
    events_to_notes, notes_to_events, quantize_tick, MidiParseError, encode_vlq,
    decode_vlq, MidiScheduler,
)
from dkpas.domain.model import TempoMap, TempoEvent, TimeSignature

PPQ = 960


class TestSMFRoundtrip:
    def _build(self):
        smf = StandardMidiFile(format=1, division=PPQ)
        tr = MidiTrack(name="lead")
        notes = [(0, 480, 0, 60, 100), (480, 480, 0, 64, 100),
                 (960, 960, 0, 67, 100), (1920, 480, 0, 60, 0)]  # last is note_off-ish
        tr.events = notes_to_events(notes[:3])
        tr.add(MidiEvent(0, "tempo", 0, 0, 0, 0x51, "120.0"))
        tr.add(MidiEvent(0, "time_sig", 0, 4, 4, 0x58, ""))
        tr.add(MidiEvent(2880, "eot"))
        tr.sort()
        smf.tracks.append(tr)
        return smf

    def test_roundtrip_notes_exact(self):
        smf = self._build()
        raw = write_smf_bytes(smf)
        smf2 = parse_smf_bytes(raw)
        assert smf2.format == 1
        assert smf2.division == PPQ
        assert len(smf2.tracks) == 1
        tr = smf2.tracks[0]
        notes = events_to_notes([e for e in tr.events if e.kind in ("note_on", "note_off")])
        assert len(notes) == 3
        assert notes[0] == (0, 480, 0, 60, 100)
        assert notes[2] == (960, 960, 0, 67, 100)

    def test_track_name_survives(self):
        smf = self._build()
        raw = write_smf_bytes(smf)
        smf2 = parse_smf_bytes(raw)
        assert smf2.tracks[0].name == "lead"

    def test_tempo_survives(self):
        smf = self._build()
        raw = write_smf_bytes(smf)
        smf2 = parse_smf_bytes(raw)
        tempos = [e for e in smf2.tracks[0].events if e.kind == "tempo"]
        assert len(tempos) == 1
        assert abs(float(tempos[0].text) - 120.0) < 0.01

    def test_cc_sustain_pitchbend_roundtrip(self):
        tr = MidiTrack(name="rt")
        tr.events = notes_to_events([(0, 480, 0, 60, 100)])
        tr.add(MidiEvent(0, "cc", 0, 64, 127))
        tr.add(MidiEvent(240, "pitch", 0, 0, 64))
        tr.add(MidiEvent(480, "eot"))
        tr.sort()
        smf = StandardMidiFile(1, PPQ, [tr])
        raw = write_smf_bytes(smf)
        smf2 = parse_smf_bytes(raw)
        evs = smf2.tracks[0].events
        assert any(e.kind == "cc" and e.data1 == 64 and e.data2 == 127 for e in evs)
        assert any(e.kind == "pitch" for e in evs)


class TestQuantize:
    def test_full_strength(self):
        assert quantize_tick(13, 16, 1.0) == 16
        assert quantize_tick(7, 16, 1.0) == 0

    def test_partial(self):
        q = quantize_tick(13, 16, 0.5)
        assert 6 <= q <= 14


class TestVLQ:
    def test_encode_decode(self):
        for v in [0, 1, 127, 128, 16383, 1000000, (1 << 28) - 1]:
            enc = encode_vlq(v)
            dec, off = decode_vlq(enc, 0)
            assert dec == v
            assert off == len(enc)

    def test_overflow_rejected(self):
        with pytest.raises(ValueError):
            encode_vlq(1 << 28)


class TestScheduler:
    def test_sample_accurate(self):
        tempo = TempoMap(PPQ, [TempoEvent(0, 120.0, TimeSignature(4, 4))])
        sched = MidiScheduler(48000, tempo)
        # at 120 bpm, 1 quarter = 0.5s, so tick 480 (half quarter) -> 0.25s -> 12000 samples
        evs = [MidiEvent(480, "note_on", 0, 60, 100)]
        sched.schedule(evs)
        assert sched.length_samples == 12000

    def test_events_in_range(self):
        tempo = TempoMap(PPQ, [TempoEvent(0, 120.0)])
        sched = MidiScheduler(48000, tempo)
        sched.schedule([
            MidiEvent(0, "note_on", 0, 60, 100),
            MidiEvent(480, "note_off", 0, 60, 0),   # sample 12000
            MidiEvent(960, "note_on", 0, 64, 100),  # sample 24000
        ])
        # range [0, 20000) -> first two events (samples 0 and 12000)
        rng = sched.events_in_range(0, 20000)
        assert len(rng) == 2


class TestParserBounds:
    def test_truncated_rejected(self):
        with pytest.raises(MidiParseError):
            parse_smf_bytes(b"MThd\x00\x00\x00\x06")  # truncated header

    def test_bad_magic_rejected(self):
        with pytest.raises(MidiParseError):
            parse_smf_bytes(b"XXXX" + b"\x00" * 20)

    def test_empty_rejected(self):
        with pytest.raises(MidiParseError):
            parse_smf_bytes(b"")
