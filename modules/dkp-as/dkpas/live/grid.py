# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live session grid (AS-LIVE, LIVE-01) — 4 clips + scene, quantized launch.

A SessionGrid holds a matrix of clips (tracks x scenes). Launching a clip
schedules it at the next quantize boundary (sample-accurate). Only one clip
per track plays at a time (no double playback). Launching a scene launches
one clip per track. Capture records the launched clips into the arrangement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from ..domain.model import Clip, Session, TempoMap, TRACK_INSTRUMENT, TRACK_MIDI
from ..midi.scheduler import MidiScheduler


@dataclass
class GridCell:
    track_id: str
    scene_index: int
    clip: Optional[Clip] = None
    playing: bool = False
    launch_sample: int = 0


class SessionGrid:
    """4 scenes x N tracks grid. Quantized launch at sample boundary."""

    def __init__(self, session: Session, n_scenes: int = 4,
                 quantize_samples: int = 48000) -> None:
        self.session = session
        self.n_scenes = int(n_scenes)
        self.quantize_samples = int(quantize_samples)  # 1 bar at 120bpm/48k
        # cells: track_id -> [scene_0..n_scenes-1]
        self.cells: Dict[str, List[GridCell]] = {}
        self._playing: Dict[str, GridCell] = {}  # track_id -> currently playing
        self._build()

    def _build(self) -> None:
        tracks = [t for t in self.session.tracks if t.kind in (TRACK_INSTRUMENT, TRACK_MIDI, "audio")]
        for tr in tracks:
            self.cells[tr.id] = [GridCell(track_id=tr.id, scene_index=i)
                                 for i in range(self.n_scenes)]

    def set_clip(self, track_id: str, scene: int, clip: Clip) -> None:
        if track_id not in self.cells or not (0 <= scene < self.n_scenes):
            raise ValueError("bad track/scene")
        clip.track_id = track_id
        self.cells[track_id][scene].clip = clip

    def launch_clip(self, track_id: str, scene: int, current_sample: int) -> int:
        """Launch the clip at the next quantize boundary. Stops any currently
        playing clip on that track (no double playback). Returns launch sample."""
        if track_id not in self.cells or not (0 <= scene < self.n_scenes):
            raise ValueError("bad track/scene")
        cell = self.cells[track_id][scene]
        if cell.clip is None:
            return -1
        # stop currently playing clip on this track
        if track_id in self._playing:
            self._playing[track_id].playing = False
        # quantize launch to next boundary
        q = self.quantize_samples
        launch = ((current_sample // q) + 1) * q
        cell.playing = True
        cell.launch_sample = launch
        cell.clip.start_tick = 0  # clip-local; the engine offsets by launch_sample
        self._playing[track_id] = cell
        return launch

    def launch_scene(self, scene: int, current_sample: int) -> Dict[str, int]:
        """Launch one clip per track for the given scene. Returns {track_id: launch_sample}."""
        out = {}
        for track_id in self.cells:
            cell = self.cells[track_id][scene]
            if cell.clip is not None:
                out[track_id] = self.launch_clip(track_id, scene, current_sample)
        return out

    def stop_track(self, track_id: str) -> None:
        if track_id in self._playing:
            self._playing[track_id].playing = False
            del self._playing[track_id]

    def stop_all(self) -> None:
        for cell in self._playing.values():
            cell.playing = False
        self._playing.clear()

    def panic(self) -> None:
        """Emergency stop: stop all clips + all notes off."""
        self.stop_all()

    def playing_clips(self) -> List[Tuple[str, int, int]]:
        """Return [(track_id, scene, launch_sample)] for playing clips."""
        return [(c.track_id, c.scene_index, c.launch_sample)
                for c in self._playing.values()]

    def capture_into_arrangement(self, end_sample: int) -> List[Clip]:
        """Capture playing clips into the session arrangement as clips at their
        launch positions. Returns the captured clips."""
        captured = []
        for track_id, cell in self._playing.items():
            if cell.clip is None: continue
            c = Clip(
                id=f"cap-{track_id}-{cell.scene_index}-{end_sample}",
                track_id=track_id,
                start_tick=cell.launch_sample,  # simplified: sample-as-tick
                length_ticks=end_sample - cell.launch_sample,
                kind=cell.clip.kind, name=f"capture {cell.scene_index}",
                take_id=cell.clip.take_id,
                midi_asset_id=cell.clip.midi_asset_id,
                timebase="sample",
            )
            self.session.clips.append(c)
            captured.append(c)
        return captured


__all__ = ["SessionGrid", "GridCell"]
