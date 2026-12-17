# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Undo/redo command stack (FIX-11).

A real transactional command layer over the Session. Each command mutates the
Session via apply/undo pairs and pushes onto a bounded stack. The canonical
state is restored exactly after undo; the source asset hash is never changed
(commands only touch project state, not asset files).

100-op undo/redo is verified by tests/test_fix_v02.py::TestUndoRedo100.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from ..domain.model import Session


@dataclass
class Command:
    name: str
    apply: Callable[[Session], None]
    undo: Callable[[Session], None]
    description: str = ""


class UndoStack:
    """Bounded undo/redo stack over a Session. Snapshots are deep copies so
    undo restores canonical state exactly regardless of command correctness."""

    def __init__(self, session: Session, limit: int = 200) -> None:
        self.session = session
        self.limit = int(limit)
        self._undo: List[Session] = []
        self._redo: List[Session] = []

    def begin(self) -> Session:
        """Snapshot current state before a mutation."""
        snap = copy.deepcopy(self.session)
        self._undo.append(snap)
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        self._redo.clear()
        return self.session

    def execute(self, cmd: Command) -> None:
        self.begin()
        cmd.apply(self.session)

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(copy.deepcopy(self.session))
        prev = self._undo.pop()
        # restore by in-place copy of fields (keep Session identity)
        self._restore(prev)
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(copy.deepcopy(self.session))
        nxt = self._redo.pop()
        self._restore(nxt)
        return True

    def _restore(self, src: Session) -> None:
        self.session.id = src.id
        self.session.name = src.name
        self.session.schema_version = src.schema_version
        # DKP OS (D4): the revision is NOT restored — it stays monotonic, so an undo is a new revision (the
        # controller publishes +1) and "applied revision N" / "saved at revision N" can never mean two states
        self.session.sample_rate = src.sample_rate
        self.session.ppq = src.ppq
        self.session.tempo_map = copy.deepcopy(src.tempo_map)
        self.session.tracks = copy.deepcopy(src.tracks)
        self.session.clips = copy.deepcopy(src.clips)
        self.session.takes = copy.deepcopy(src.takes)
        self.session.assets = copy.deepcopy(src.assets)
        self.session.routes = copy.deepcopy(src.routes)
        self.session.markers = copy.deepcopy(src.markers)
        self.session.scenes = copy.deepcopy(src.scenes)
        self.session.slots = copy.deepcopy(getattr(src, "slots", []))          # R1-E
        self.session.launch_quantization = getattr(src, "launch_quantization", "1 bar")
        self.session.live_mappings = copy.deepcopy(getattr(src, "live_mappings", []))
        self.session.render_spec = copy.deepcopy(src.render_spec)
        self.session.metadata = copy.deepcopy(src.metadata)
        self.session.ui_layout = copy.deepcopy(src.ui_layout)

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def depth(self) -> int:
        return len(self._undo)


# ---- common commands -----------------------------------------------------

def cmd_add_track(track: Track) -> Command:  # type: ignore[name-defined]
    from ..domain.model import Track
    def apply(s: Session) -> None: s.tracks.append(copy.deepcopy(track))
    def undo(s: Session) -> None:
        # remove last track with this id
        s.tracks = [t for t in s.tracks if t.id != track.id]
    return Command(name="add_track", apply=apply, undo=undo)


def cmd_set_gain(track_id: str, new_db: float, old_db: float) -> Command:
    def apply(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.gain_db = new_db
    def undo(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.gain_db = old_db
    return Command(name="set_gain", apply=apply, undo=undo)


def cmd_add_clip(clip) -> Command:
    def apply(s: Session) -> None: s.clips.append(copy.deepcopy(clip))
    def undo(s: Session) -> None:
        s.clips = [c for c in s.clips if c.id != clip.id]
    return Command(name="add_clip", apply=apply, undo=undo)


def cmd_move_clip(clip_id: str, delta_ticks: int) -> Command:
    def apply(s: Session) -> None:
        for c in s.clips:
            if c.id == clip_id:
                c.start_tick = max(0, c.start_tick + delta_ticks)
    def undo(s: Session) -> None:
        for c in s.clips:
            if c.id == clip_id:
                c.start_tick = max(0, c.start_tick - delta_ticks)
    return Command(name="move_clip", apply=apply, undo=undo)


# AS7-04 (7B/7D): mixer edits (mute/pan/solo/record_armed) and asset addition
# now go through the SAME UndoStack as gain/clip edits, so the GUI mixer and the
# record→asset flow are transactional and undoable. Previously _on_mute edited
# the field directly and the piano-roll/record paths appended assets outside the
# undo stack (DEV-007 §4/§9).

def cmd_set_mute(track_id: str, new_muted: bool, old_muted: bool) -> Command:
    def apply(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.muted = new_muted
    def undo(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.muted = old_muted
    return Command(name="set_mute", apply=apply, undo=undo)


def cmd_set_solo(track_id: str, new_solo: bool, old_solo: bool) -> Command:
    def apply(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.solo = new_solo
    def undo(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.solo = old_solo
    return Command(name="set_solo", apply=apply, undo=undo)


def cmd_set_pan(track_id: str, new_pan: float, old_pan: float) -> Command:
    def apply(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.pan = new_pan
    def undo(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.pan = old_pan
    return Command(name="set_pan", apply=apply, undo=undo)


def cmd_set_record_armed(track_id: str, new_armed: bool, old_armed: bool) -> Command:
    def apply(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.record_armed = new_armed
    def undo(s: Session) -> None:
        for t in s.tracks:
            if t.id == track_id:
                t.record_armed = old_armed
    return Command(name="set_record_armed", apply=apply, undo=undo)


def cmd_add_asset(asset) -> Command:
    """Append an Asset (and optionally a Take) as one undoable command.
    DEV-007 §6: capture success must create Asset+Take+Clip via a single
    undoable commit, not a direct list append."""
    def apply(s: Session) -> None:
        s.assets.append(copy.deepcopy(asset))
    def undo(s: Session) -> None:
        s.assets = [a for a in s.assets if a.id != asset.id]
    return Command(name="add_asset", apply=apply, undo=undo)


def cmd_composite(name: str, commands: List[Command]) -> Command:
    """Apply several commands as one undo step (e.g. record: add_asset +
    add_take + add_clip). The UndoStack already snapshots before apply, so a
    composite only needs an apply that runs each sub-command's apply; undo is
    handled by the stack's snapshot restore. The sub-undo fns are kept for
    explicitness but are not called by the stack."""
    def apply(s: Session) -> None:
        for c in commands:
            c.apply(s)
    def undo(s: Session) -> None:
        # reverse order
        for c in reversed(commands):
            c.undo(s)
    return Command(name=name, apply=apply, undo=undo)


__all__ = ["Command", "UndoStack", "cmd_add_track", "cmd_set_gain",
           "cmd_add_clip", "cmd_move_clip", "cmd_set_mute", "cmd_set_solo",
           "cmd_set_pan", "cmd_set_record_armed", "cmd_add_asset",
           "cmd_composite"]
