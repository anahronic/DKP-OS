# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MIDI export (DKP-DEV-011-R1, stages E/G; AT-24, AS8R-05): the arrangement's MIDI as a Standard MIDI File,
format 1, at the project PPQ.

What is exported is what plays: the events come from the same function the engine graph is compiled with
(``session_compiler._midi_events``: muted clips skipped, clip transposition, events cut at the clip end with the
note-offs kept, sample-timebase clips placed by their sample position), converted back to ticks through the
project tempo map. Track 0 carries the tempo map and time signatures; one track per exported DKP track (its name,
the events of all its MIDI clips). The file is written to a temporary name and replaced atomically."""
from __future__ import annotations

import os
import tempfile
from typing import Any, Dict, Iterable, List, Optional

from ..domain.model import Session
from ..midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
from .session_compiler import _midi_events

_KIND_NAMES = {0: "note_off", 1: "note_on", 2: "cc", 3: "pitch", 4: "pc", 5: "pressure", 6: "poly"}


class MidiExportError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def midi_tracks(session: Session, track_ids: Optional[Iterable[str]] = None) -> List[str]:
    """Tracks that have MIDI clips (or the requested ones, which must exist)."""
    if track_ids is not None:
        ids = list(track_ids)
        known = {t.id for t in session.tracks}
        unknown = [t for t in ids if t not in known]
        if unknown:
            raise MidiExportError("not_found", f"no track {unknown[0]}")
        return ids
    return [t.id for t in session.tracks
            if any(c.midi_asset_id is not None for c in session.clips_of(t.id))]


def build_smf(session: Session, loader, track_ids: Optional[Iterable[str]] = None) -> StandardMidiFile:
    tm, sr = session.tempo_map, float(session.sample_rate)
    ppq = int(tm.ppq)
    conductor: List[MidiEvent] = [MidiEvent(0, "track_name", 0, 0, 0, 0x03, session.name or "DKP Audio Studio")]
    for ev in tm.events:
        conductor.append(MidiEvent(int(ev.tick), "tempo", 0, int(round(ev.bpm * 1000)), 0, 0x51, f"{ev.bpm:.6f}"))
        conductor.append(MidiEvent(int(ev.tick), "time_sig", 0, int(ev.signature.numerator),
                                   int(ev.signature.denominator), 0x58))
    tracks = [MidiTrack(name="", events=conductor)]
    for tid in midi_tracks(session, track_ids):
        tr = session.track(tid)
        samples, kinds, chans, d1, d2 = _midi_events(session, session.clips_of(tid), loader)
        evs = []
        for s, k, ch, a, b in zip(samples, kinds, chans, d1, d2):
            tick = max(0, int(round(tm.seconds_to_tick(s / sr))))
            kind = _KIND_NAMES[k]
            evs.append(MidiEvent(tick, kind, ch, a, 0 if kind in ("pc", "pressure") else b))
        # same tick: note-offs before note-ons (a repeated note is not cut by its own previous note-off)
        order = {"note_off": 0, "cc": 1, "pc": 1, "pitch": 1, "pressure": 1, "poly": 1, "note_on": 2}
        evs.sort(key=lambda e: (e.tick, order.get(e.kind, 1)))
        tracks.append(MidiTrack(name=(tr.name or tid)[:200], events=evs))
    return StandardMidiFile(format=1, division=ppq, tracks=tracks)


def export_midi(session: Session, loader, path: str, track_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    if not any(c.midi_asset_id is not None for c in session.clips) and track_ids is None:
        raise MidiExportError("empty", "the project has no MIDI clips")
    smf = build_smf(session, loader, track_ids)
    data = write_smf_bytes(smf)
    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".midi-", suffix=".part", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    notes = sum(1 for t in smf.tracks[1:] for e in t.events if e.kind == "note_on")
    return {"path": path, "bytes": len(data), "tracks": [t.name for t in smf.tracks[1:]], "notes": notes,
            "ppq": smf.division}


__all__ = ["MidiExportError", "build_smf", "export_midi", "midi_tracks"]
