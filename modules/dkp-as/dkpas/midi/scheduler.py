# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sample-accurate MIDI scheduler.

Converts :class:`StandardMidiFile` events into a sorted schedule of
(sample_position, midi_event) pairs using the project TempoMap. The engine
pulls from this schedule at each block; no GUI timer drives MIDI (AS-MIDI).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

import numpy as np

from ..domain.model import TempoMap
from ..util import require_positive
from .smf import (
    CC_ALL_NOTES_OFF, CC_ALL_SOUND_OFF, CC_SUSTAIN, MidiEvent, StandardMidiFile,
    all_notes_off_events,
)


@dataclass
class ScheduledEvent:
    sample: int         # absolute sample position
    event: MidiEvent

    def __post_init__(self) -> None:
        if self.sample < 0:
            raise ValueError("negative sample")


class MidiScheduler:
    """Build a sample-accurate schedule from events + tempo map.

    The schedule is immutable once built; transport seeks by binary search.
    Held notes on seek/stop are handled by :meth:`panic_at` which inserts
    all-notes-off events at the seek/stop sample.
    """

    def __init__(self, sr: float, tempo: TempoMap) -> None:
        self.sr = float(require_positive(sr, "sr"))
        self.tempo = tempo
        self._schedule: List[ScheduledEvent] = []

    def schedule(self, events: Iterable[MidiEvent]) -> None:
        out: List[ScheduledEvent] = []
        for ev in events:
            if ev.kind == "eot":
                continue
            sec = self.tempo.tick_to_seconds(ev.tick)
            sample = int(round(sec * self.sr))
            out.append(ScheduledEvent(sample, ev))
        out.sort(key=lambda s: s.sample)
        self._schedule = out

    def schedule_smf(self, smf: StandardMidiFile, track_index: Optional[int] = None) -> None:
        evs: List[MidiEvent] = []
        if track_index is not None:
            evs = list(smf.tracks[track_index].events)
        else:
            for tr in smf.tracks:
                evs.extend(tr.events)
        self.schedule(evs)

    @property
    def length_samples(self) -> int:
        return self._schedule[-1].sample if self._schedule else 0

    def events_in_range(self, start_sample: int, end_sample: int) -> List[ScheduledEvent]:
        """Return events with start_sample <= sample < end_sample."""
        import bisect
        keys = [s.sample for s in self._schedule]
        lo = bisect.bisect_left(keys, start_sample)
        hi = bisect.bisect_left(keys, end_sample)
        return self._schedule[lo:hi]

    def panic_events(self, at_sample: int, channel: int = -1) -> List[ScheduledEvent]:
        return [ScheduledEvent(at_sample, ev) for ev in all_notes_off_events(0, channel)]

    def notes_off_for_held(self, held: Iterable[Tuple[int, int]], at_sample: int) -> List[ScheduledEvent]:
        """For each (channel, note) currently held, schedule an explicit note-off."""
        out: List[ScheduledEvent] = []
        for ch, note in held:
            out.append(ScheduledEvent(at_sample, MidiEvent(0, "note_off", ch, note, 0)))
        return out

    def held_notes_before(self, at_sample: int) -> List[Tuple[int, int]]:
        """Return (channel, note) pairs that are on but not yet off at sample."""
        held: dict = {}
        for se in self._schedule:
            if se.sample > at_sample:
                break
            ev = se.event
            key = (ev.channel, ev.data1)
            if ev.is_note_on():
                held[key] = True
            elif ev.is_note_off():
                held.pop(key, None)
        return [(c, n) for (c, n), v in held.items() if v]


__all__ = ["ScheduledEvent", "MidiScheduler"]
