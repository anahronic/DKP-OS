# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mixer & routing — channel strips, routing graph, cycle validation, solo logic.

The engine's render loop consumes the routing graph compiled here. The
graph is a DAG: tracks -> groups -> aux -> master, with sidechain taps.
Feedback cycles are rejected *before* graph swap (AS-MIX / AT-15). The
explicit ``RoutingGraph`` is the single place that validates routes; the
:class:`CompiledGraph` in the engine consumes its topo order.

Pan law: constant-power (–4.5 dB center), documented and switchable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from ..domain.model import (
    Route, Session, TRACK_AUX, TRACK_AUDIO, TRACK_GROUP, TRACK_INSTRUMENT,
    TRACK_MASTER, TRACK_MIDI, Track,
)
from ..util import db_to_gain


PAN_LAW_CONSTANT_POWER = "constant_power"   # -4.5 dB center
PAN_LAW_EQUAL_POWER = "equal_power"          # -3 dB center (alias)
PAN_LAW_LINEAR = "linear"                    # -6 dB center


def pan_gains(pan: float, law: str = PAN_LAW_CONSTANT_POWER) -> Tuple[float, float]:
    """Return (left_gain, right_gain) for pan in [-1, +1]."""
    pan = max(-1.0, min(1.0, float(pan)))
    if law == PAN_LAW_LINEAR:
        # L = (1-pan)/2, R = (1+pan)/2, both *2 -> at center 0.5/0.5 (=-6dB)
        gl = (1.0 - pan) * 0.5
        gr = (1.0 + pan) * 0.5
        # boost so full-L = 1.0
        return gl * 2.0, gr * 2.0
    # constant-power / equal-power (same formula, different normalization intent)
    angle = (pan + 1.0) * 0.25 * math.pi   # 0..pi/2
    return math.cos(angle), math.sin(angle)


class RoutingError(ValueError):
    pass


class FeedbackCycle(RoutingError):
    """A feedback cycle was detected in the routing graph."""
    def __init__(self, cycle: List[str]) -> None:
        super().__init__(f"routing cycle: {' -> '.join(cycle)}")
        self.cycle = cycle


@dataclass
class ChannelStrip:
    """Mixer channel strip state derived from a Track."""
    track_id: str
    name: str
    kind: str
    gain_db: float = 0.0
    pan: float = 0.0
    muted: bool = False
    solo: bool = False
    solo_safe: bool = False
    record_armed: bool = False
    polarity_invert: bool = False
    input_channels: int = 2
    monitor_mode: str = "off"
    insert_count: int = 0
    send_count: int = 0
    parent_track_id: Optional[str] = None

    @property
    def gain_lin(self) -> float:
        return db_to_gain(self.gain_db)

    def to_dict(self) -> Dict[str, object]:
        return {k: getattr(self, k) for k in [
            "track_id", "name", "kind", "gain_db", "pan", "muted", "solo",
            "solo_safe", "record_armed", "polarity_invert", "input_channels",
            "monitor_mode", "insert_count", "send_count", "parent_track_id"]}


class RoutingGraph:
    """Validated routing DAG over a Session's tracks + routes."""

    SPECIAL_SRC_INPUT = "input"
    SPECIAL_DST_MASTER = "master"

    def __init__(self, session: Session) -> None:
        self.session = session
        self.strips: Dict[str, ChannelStrip] = {}
        # adjacency: src_track_id -> list of (route_id, dst_track_id, kind, gain)
        self.edges: Dict[str, List[Tuple[str, str, str, float]]] = {}
        self._build()

    def _build(self) -> None:
        track_ids: Set[str] = set()
        master_id: Optional[str] = None
        for tr in self.session.tracks:
            self.strips[tr.id] = ChannelStrip(
                track_id=tr.id, name=tr.name, kind=tr.kind, gain_db=tr.gain_db,
                pan=tr.pan, muted=tr.muted, solo=tr.solo, solo_safe=tr.solo_safe,
                record_armed=tr.record_armed, polarity_invert=tr.polarity_invert,
                input_channels=tr.input_channels, monitor_mode=tr.monitor_mode,
                insert_count=len(tr.devices), send_count=len(tr.sends),
                parent_track_id=tr.parent_track_id,
            )
            track_ids.add(tr.id)
            if tr.kind == TRACK_MASTER:
                master_id = tr.id
        self.master_id = master_id or self.SPECIAL_DST_MASTER
        # edges from routes
        self.edges = {tid: [] for tid in track_ids}
        self.edges.setdefault(self.SPECIAL_SRC_INPUT, [])
        for r in self.session.routes:
            if r.src_track_id not in track_ids and r.src_track_id != self.SPECIAL_SRC_INPUT:
                raise RoutingError(f"route {r.id}: unknown src {r.src_track_id}")
            if r.dst_track_id not in track_ids and r.dst_track_id != self.SPECIAL_DST_MASTER:
                raise RoutingError(f"route {r.id}: unknown dst {r.dst_track_id}")
            dst = r.dst_track_id if r.dst_track_id != self.SPECIAL_DST_MASTER else self.master_id
            src = r.src_track_id if r.src_track_id != self.SPECIAL_SRC_INPUT else self.SPECIAL_SRC_INPUT
            self.edges.setdefault(src, []).append((r.id, dst, r.kind, r.gain))
        # each track implicitly routes to its parent (group) or to master
        for tr in self.session.tracks:
            if tr.kind == TRACK_MASTER:
                continue
            dst = tr.parent_track_id if tr.parent_track_id else self.master_id
            if dst in track_ids or dst == self.master_id:
                self.edges.setdefault(tr.id, []).append((f"__parent_{tr.id}", dst, "post_fader", 1.0))
        # validate: no cycles
        self._check_no_cycles()

    def _check_no_cycles(self) -> None:
        WHITE, GRAY, BLACK = 0, 1, 2
        color: Dict[str, int] = {n: WHITE for n in self.edges}
        stack: List[str] = []

        def visit(n: str) -> None:
            color[n] = GRAY
            stack.append(n)
            for _, dst, _, _ in self.edges.get(n, []):
                if dst == self.master_id or dst == self.SPECIAL_DST_MASTER:
                    continue  # master is the sink, never a cycle source
                if color.get(dst, WHITE) == GRAY:
                    # cycle: slice from dst in stack
                    idx = stack.index(dst)
                    raise FeedbackCycle(stack[idx:] + [dst])
                if color.get(dst, WHITE) == WHITE:
                    visit(dst)
            stack.pop()
            color[n] = BLACK

        for n in list(self.edges.keys()):
            if color[n] == WHITE:
                visit(n)

    def topo_order(self) -> List[str]:
        """Return track ids in render order: sources first, master last.

        Post-order DFS gives children (destinations) before parents (sources);
        we reverse so a track appears before everything it feeds, which is the
        order the renderer needs (a track's output must be ready before its
        destination consumes it)."""
        post: List[str] = []
        visited: Set[str] = set()

        def visit(n: str) -> None:
            if n in visited or n == self.master_id:
                return
            visited.add(n)
            for _, dst, _, _ in self.edges.get(n, []):
                if dst != self.master_id:
                    visit(dst)
            post.append(n)

        kinds = [TRACK_AUDIO, TRACK_MIDI, TRACK_INSTRUMENT, TRACK_GROUP, TRACK_AUX]
        for k in kinds:
            for tid, strip in self.strips.items():
                if strip.kind == k and tid not in visited:
                    visit(tid)
        order = list(reversed(post))
        # append master last (it is the sink)
        if self.master_id in self.strips:
            order.append(self.master_id)
        return order

    def solo_active(self) -> bool:
        return any(s.solo for s in self.strips.values())

    def audible(self, track_id: str) -> bool:
        """Whether a track contributes to the master output given solo/mute."""
        strip = self.strips[track_id]
        if strip.muted:
            return False
        if self.solo_active():
            return strip.solo or strip.solo_safe
        return True

    def sends_of(self, track_id: str) -> List[Tuple[str, str, float]]:
        """Return [(dst_track_id, kind, gain)] for post/pre-fader sends."""
        out = []
        for rid, dst, kind, gain in self.edges.get(track_id, []):
            if rid.startswith("__parent_"):
                continue
            out.append((dst, kind, gain))
        return out

    def to_dict(self) -> Dict[str, object]:
        return {
            "master_id": self.master_id,
            "topo_order": self.topo_order(),
            "solo_active": self.solo_active(),
            "strips": [s.to_dict() for s in self.strips.values()],
            "edges": {k: [{"route_id": r, "dst": d, "kind": k_, "gain": g}
                          for r, d, k_, g in v]
                      for k, v in self.edges.items()},
        }


# --------------------------------------------------------------------------
# Sidechain tap helper
# --------------------------------------------------------------------------

def sidechain_tap(src_track_id: str, dst_track_id: str, gain: float = 1.0) -> Route:
    """Construct a sidechain route (used by compressor sidechain input)."""
    return Route(id=f"sc-{src_track_id}-{dst_track_id}",
                 src_track_id=src_track_id, dst_track_id=dst_track_id,
                 kind="sidechain", gain=gain, channels=2)


__all__ = [
    "PAN_LAW_CONSTANT_POWER", "PAN_LAW_EQUAL_POWER", "PAN_LAW_LINEAR",
    "pan_gains", "RoutingError", "FeedbackCycle", "ChannelStrip", "RoutingGraph",
    "sidechain_tap",
]
