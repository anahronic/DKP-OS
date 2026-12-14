# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Render plan — the single source of truth for "how many frames to render"
(DEV-007 §3 / AS7-04).

Before this module, three callers each hardcoded a duration:
  - gui/app.py::_export        -> int(sample_rate * 4)        (4 s)
  - gui/app.py::render_to      -> int(sample_rate * 4)        (4 s)
  - host_adapter/worker.py     -> 48000 * 2                   (2 s)
while the CLI used the Python oracle's graph.total_samples(tail). So a 15 s
project with a 2 s tail exported as 4 s from the GUI/host and ~17 s from the
CLI — the same project, three different results.

make_render_plan computes the frame span FROM THE SESSION (clips + RenderSpec),
honouring both timebases, the explicit end_tick, the tail, and the start
offset. Every caller (GUI, CLI, host, native + Python oracle) now goes through
one plan, so a mutation that replaces the plan with a constant makes the test
FAIL (negative control).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from ..domain.model import Asset, Clip, RenderSpec, Session


class EmptyProjectError(ValueError):
    """No clips and no explicit end_tick: nothing to render."""


class RenderRangeError(ValueError):
    """end < start, or a bad explicit range."""


def tick_to_frame(tick: int, session: Session) -> int:
    """Convert a musical tick to an absolute sample frame at the session rate."""
    return int(round(session.tempo_map.tick_to_seconds(int(tick)) * session.sample_rate))


def clip_frame_span(clip: Clip, session: Session) -> Tuple[int, int]:
    """Absolute [start_frame, end_frame) of a clip, honouring its timebase.

    timebase='sample' -> start_tick/length_ticks ARE frames (absolute, sample
    clock). timebase='beat' -> convert each endpoint via the tempo map so tempo
    changes within the clip are respected (FIX-01 of the Python oracle).
    Mixing ticks and frames across clips was the original bug: the compiler took
    max(end_tick) over clips with different timebases. Here each clip contributes
    its own frame span, and the project end is the max of frame spans.
    """
    if clip.timebase == "sample":
        start = int(clip.start_tick)
        end = int(clip.start_tick + clip.length_ticks)
    else:
        start = tick_to_frame(clip.start_tick, session)
        end = tick_to_frame(clip.start_tick + clip.length_ticks, session)
    if end < start:
        end = start
    return start, end


@dataclass(frozen=True)
class RenderPlan:
    sample_rate: int
    channels: int
    start_frame: int
    end_frame: int          # exclusive
    tail_frames: int
    total_frames: int       # end_frame - start_frame + tail_frames
    source: str             # "clips" | "explicit_range" | "empty"

    @property
    def body_frames(self) -> int:
        return self.end_frame - self.start_frame


def _project_end_from_clips(session: Session) -> int:
    end = 0
    for c in session.clips:
        _, e = clip_frame_span(c, session)
        if e > end:
            end = e
    return end


def _automatic_tail_frames(session: Session, rate: int) -> int:
    """Tail from FX/insert tails (max across tracks + master), matching the
    Python oracle's total_samples so native and oracle agree. Falls back to 0
    when devices report no tail (the common case)."""
    tail = 0
    for tr in session.tracks:
        for dev in tr.devices:
            if not dev.enabled:
                continue
            if dev.tail_samples > tail:
                tail = dev.tail_samples
    return tail


def make_render_plan(session: Session, spec: Optional[RenderSpec] = None,
                     loader: Optional[Callable[[Asset], object]] = None) -> RenderPlan:
    """Build the canonical render plan for a session revision.

    Resolution order for the body span [start_frame, end_frame):
      - start_frame: spec.start_tick (tick -> frame). Defaults to 0.
      - end_frame:   if spec.end_tick is not None -> explicit (tick -> frame).
                     else -> max clip end_frame (by clip_frame_span, NOT max
                     tick across mixed timebases).
    tail_frames: ceil(spec.tail_seconds * rate) if include_automatic_tail,
                 PLUS the max device tail (so a reverb tail drains even when
                 tail_seconds is small). This matches the Python oracle.
    total_frames: (end_frame - start_frame) + tail_frames.

    Raises EmptyProjectError if there are no clips and no explicit end_tick.
    Raises RenderRangeError if end < start.
    """
    s = spec or session.render_spec
    rate = int(session.sample_rate)
    chans = int(getattr(s, "channels", 2))

    start_frame = tick_to_frame(int(getattr(s, "start_tick", 0) or 0), session)

    explicit_end = getattr(s, "end_tick", None)
    if explicit_end is not None:
        end_frame = tick_to_frame(int(explicit_end), session)
        source = "explicit_range"
    else:
        end_frame = _project_end_from_clips(session)
        source = "clips"
        if end_frame == 0:
            raise EmptyProjectError(
                "no clips and no explicit end_tick: cannot determine render span")

    if end_frame < start_frame:
        raise RenderRangeError(
            f"render end_frame {end_frame} < start_frame {start_frame}")

    tail_seconds = float(getattr(s, "tail_seconds", 0.0) or 0.0)
    include_tail = bool(getattr(s, "include_automatic_tail", True))
    tail_frames = 0
    if include_tail:
        tail_frames = int(math.ceil(tail_seconds * rate))
        tail_frames = max(tail_frames, _automatic_tail_frames(session, rate))

    total = (end_frame - start_frame) + tail_frames
    if total <= 0:
        total = 1  # render at least one frame; never a zero-length file

    return RenderPlan(
        sample_rate=rate, channels=chans,
        start_frame=start_frame, end_frame=end_frame,
        tail_frames=tail_frames, total_frames=int(total),
        source=source if end_frame > 0 or explicit_end is not None else "empty",
    )


__all__ = ["RenderPlan", "make_render_plan", "clip_frame_span", "tick_to_frame",
           "EmptyProjectError", "RenderRangeError"]
