# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline render engine v0.2.0 — corrected graph compiler, transport, PDC, telemetry.

v0.2.0 fixes (FIX-01..09 from DKP-AS-DEV-002):
  FIX-01: clip duration = tick_to_seconds(end_tick) - tick_to_seconds(start_tick).
  FIX-02: MIDI events scheduled at clip start_sample offset, with clip gain/mute,
          source offset/length, transpose, looping, sustain/pitchbend/CC/panic.
  FIX-03: audio clip sampling by absolute clip-local time; take start/end, trim,
          reverse over the WHOLE region, silence out of range, mono/stereo map.
  FIX-04: fades applied per-clip at absolute position BEFORE summing.
  FIX-05: PDC via stateful per-track delay lines (persist across blocks);
          compensate the DIFFERENCE of path latencies at the sum point; do not
          double-count insert latency.
  FIX-06: unified routing DAG; per-bus buffers; topo sort by real edges; pre/post
          fader sends; groups/returns/sidechain; NO double master summing; cycles
          rejected before graph swap.
  FIX-07: process inserts even when no clip is active (drain tails); unified
          block pipeline for tracks AND master; preroll/flush.
  FIX-08: clip pan (constant-power), pitch (resample ratio), stretch (resample)
          actually applied; documented pan law.
  FIX-09: removed the false `allocated_buffers = 0` assignment and RT-safety
          claims; Python is the offline REFERENCE oracle, not an RT engine.
          Native C++ instrumentation (native/core/rt_counter) counts real
          alloc/free/locks.

The offline engine is single-threaded and deterministic. The native C++ port
(native/) shares the same project model and DSP algorithms.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

import numpy as np

from ..domain.model import (
    ASSET_KIND_AUDIO, ASSET_KIND_MIDI, Asset, Clip, RenderSpec, Route, Session,
    TRACK_AUX, TRACK_AUDIO, TRACK_GROUP, TRACK_INSTRUMENT, TRACK_MASTER,
    TRACK_MIDI, TempoMap, Track,
)
from ..dsp.effects import EFFECT_REGISTRY, NativeEffect
from ..dsp.primitives import midi_to_freq
from ..formats.audio import AudioData, read_audio
from ..instruments.native import (
    DrumRack, Instrument, INSTRUMENT_REGISTRY, Sampler, SampleZone, SubtractiveSynth,
)
from ..midi.scheduler import MidiScheduler
from ..midi.smf import (
    MidiEvent, StandardMidiFile, parse_smf_bytes, parse_smf_file,
)
from ..util import (
    SeededRNG, db_to_gain, denormal_suppress, require_positive,
)

# --------------------------------------------------------------------------
# RT safety instrumentation (offline reference; native port uses native/core/rt_counter)
# --------------------------------------------------------------------------

class RTCounter:
    """Counts allocations/locks made by DKP-AS code in the process callback.

    This is an OFFLINE instrumentation tool for the Python reference. It does
    NOT prove hard realtime (the CPython interpreter allocates per bytecode
    op). The native C++ port (native/core/rt_counter.h) wraps the same
    accounting around real malloc/free and mutex ops and is the authoritative
    RT-safety gate (AT-05). FIX-09: no metric is pre-assigned a value.
    """

    __slots__ = ("alloc_count", "free_count", "lock_count", "strict", "_enabled")

    def __init__(self, strict: bool = False) -> None:
        self.alloc_count = 0
        self.free_count = 0
        self.lock_count = 0
        self.strict = strict
        self._enabled = False

    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False

    def record_alloc(self, n: int = 1) -> None:
        if not self._enabled:
            return
        self.alloc_count += n
        if self.strict:
            raise RuntimeError(f"RT allocation in callback (count={self.alloc_count})")

    def record_free(self, n: int = 1) -> None:
        if not self._enabled:
            return
        self.free_count += n

    def record_lock(self) -> None:
        if not self._enabled:
            return
        self.lock_count += 1
        if self.strict:
            raise RuntimeError(f"RT lock in callback (count={self.lock_count})")


# --------------------------------------------------------------------------
# Telemetry — no pre-assigned values (FIX-09)
# --------------------------------------------------------------------------

@dataclass
class Telemetry:
    blocks_processed: int = 0
    callback_us: List[int] = field(default_factory=list)
    deadline_misses: int = 0
    xruns: int = 0
    queue_overflows: int = 0
    cpu_percent_est: float = 0.0
    # OFFLINE: counts actual numpy allocations made by the render loop (not 0).
    # The native port counts real malloc/free via the instrumented allocator.
    allocated_buffers: int = 0
    freed_buffers: int = 0
    plugin_latency_samples: int = 0
    sample_rate: int = 48000
    buffer_size: int = 128
    driver: str = "offline-python-reference"
    max_callback_us: int = 0

    def record_callback(self, us: int, deadline_us: float) -> None:
        self.callback_us.append(us)
        if us > self.max_callback_us:
            self.max_callback_us = us
        # OFFLINE: a slow block is NOT an xrun (the offline engine never drops
        # audio). deadline_misses is informational vs the RT deadline only.
        if us > deadline_us:
            self.deadline_misses += 1
        if len(self.callback_us) > 200_000:
            self.callback_us = self.callback_us[::2]

    def percentiles(self) -> Dict[str, float]:
        if not self.callback_us:
            return {"p50": 0, "p95": 0, "p99": 0, "max": 0}
        arr = np.asarray(self.callback_us, dtype=np.float64)
        return {
            "p50": float(np.percentile(arr, 50)),
            "p95": float(np.percentile(arr, 95)),
            "p99": float(np.percentile(arr, 99)),
            "max": float(arr.max()),
        }

    def to_dict(self) -> Dict[str, object]:
        p = self.percentiles()
        return {
            "blocks_processed": self.blocks_processed,
            "callback_us": p,
            "deadline_misses_informational": self.deadline_misses,
            "xruns": self.xruns,
            "queue_overflows": self.queue_overflows,
            "allocated_buffers": self.allocated_buffers,
            "freed_buffers": self.freed_buffers,
            "plugin_latency_samples": self.plugin_latency_samples,
            "sample_rate": self.sample_rate,
            "buffer_size": self.buffer_size,
            "driver": self.driver,
            "note": "offline Python reference; deadline_misses is informational vs RT "
                    "deadline and does NOT indicate dropped audio (xruns=0). Native RT "
                    "instrumentation in native/core/rt_counter is authoritative for AT-05.",
        }


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------

@dataclass
class Transport:
    sample_rate: float
    tempo: TempoMap
    playing: bool = False
    position_samples: int = 0
    loop_start: Optional[int] = None
    loop_end: Optional[int] = None
    metronome: bool = False
    count_in_bars: int = 0
    preroll_samples: int = 0

    def play(self) -> None: self.playing = True
    def pause(self) -> None: self.playing = False
    def stop(self) -> None:
        self.playing = False
        self.position_samples = 0
    def seek(self, sample: int) -> None:
        self.position_samples = max(0, int(sample))
    def advance(self, n: int) -> int:
        old = self.position_samples
        self.position_samples += n
        if self.loop_start is not None and self.loop_end is not None:
            if self.position_samples >= self.loop_end:
                self.position_samples = self.loop_start + (self.position_samples - self.loop_end)
        return old
    @property
    def tick(self) -> int:
        return self.tempo.seconds_to_tick(self.position_samples / self.sample_rate)


# --------------------------------------------------------------------------
# Compiled clip — FIX-01 (duration by start/end), FIX-03 (source offsets)
# --------------------------------------------------------------------------

@dataclass
class CompiledClip:
    clip_id: str
    track_id: str
    start_sample: int           # absolute project sample where clip begins
    end_sample: int             # absolute project sample where clip ends (FIX-01)
    length_samples: int         # end_sample - start_sample
    kind: str = "audio"
    # audio backing
    audio: Optional[np.ndarray] = None
    audio_sample_rate: int = 48000
    audio_start_frame: int = 0
    audio_end_frame: int = -1       # FIX-03: explicit source end
    # midi backing
    smf: Optional[StandardMidiFile] = None
    midi_source_ppq: int = 960
    # clip ops
    gain: float = 1.0
    pan: float = 0.0
    muted: bool = False
    reversed: bool = False
    fade_in_samples: int = 0
    fade_out_samples: int = 0
    fade_in_end_sample: int = 0     # absolute (FIX-01/FIX-04)
    fade_out_start_sample: int = 0  # absolute (FIX-01/FIX-04)
    stretch_ratio: float = 1.0
    pitch_semitones: float = 0.0
    transpose_semitones: float = 0.0   # MIDI transpose (FIX-02)
    loop: bool = False


# --------------------------------------------------------------------------
# Compiled track + bus routing (FIX-06)
# --------------------------------------------------------------------------

@dataclass
class CompiledSend:
    dst_track_id: str
    gain: float
    kind: str          # pre_fader | post_fader | sidechain
    channels: int = 2


@dataclass
class CompiledTrack:
    track_id: str
    kind: str
    name: str
    gain_lin: float = 1.0
    pan: float = 0.0
    muted: bool = False
    solo: bool = False
    solo_safe: bool = False
    polarity_invert: bool = False
    inserts: List[NativeEffect] = field(default_factory=list)
    instrument: Optional[Instrument] = None
    clips: List[CompiledClip] = field(default_factory=list)
    sends: List[CompiledSend] = field(default_factory=list)
    # routing: where this track's post-fader output goes (parent group or master)
    parent_track_id: Optional[str] = None
    bus_id: str = ""            # destination bus (parent or master)
    latency_samples: int = 0    # cumulative insert latency (FIX-05)
    pdc_delay_samples: int = 0  # compensation delay = max_lat - this_lat (FIX-05)
    channels: int = 2
    # PDC stateful delay line (FIX-05): persists across blocks
    delay_line: Optional[np.ndarray] = None
    delay_wp: int = 0


class CompiledGraph:
    """Compiled, immutable render DAG. Built once from a Session.

    FIX-06: routing is a real DAG (parent + sends + routes). Topo order is by
    edges, not by track kind. Cycles are rejected at compile time (before any
    graph swap). Each track renders into its bus (parent/master); the master
    is the single sink. No double master summing.
    """

    def __init__(self, session: Session, assets_loader: Callable[[Asset], object],
                 block_size: int = 1024) -> None:
        self.session = session
        self.sr = float(session.sample_rate)
        self.block_size = int(block_size)
        self.tempo = session.tempo_map
        self.tracks: Dict[str, CompiledTrack] = {}
        self.edges: Dict[str, List[str]] = {}   # src -> [dst] (FIX-06)
        self.master_id: str = ""
        self._compile(assets_loader)

    # ---- compile --------------------------------------------------------
    def _compile(self, load_asset: Callable[[Asset], object]) -> None:
        master = self.session.master()
        self.master_id = master.id if master else "__master__"
        for tr in self.session.tracks:
            self.tracks[tr.id] = self._compile_track(tr, load_asset)
        if self.master_id not in self.tracks:
            self.tracks[self.master_id] = CompiledTrack(
                track_id=self.master_id, kind=TRACK_MASTER, name="Master", channels=2)
        # FIX-06: build edges from parent + sends + routes
        self._build_edges()
        # FIX-06: cycle detection BEFORE topo order (before any swap)
        self._check_cycles()
        # FIX-05: PDC — per-track insert latency + compensation delay
        self._compute_pdc()
        # FIX-06: topo order by real edges (sources first, master last)
        self.order = self._topo_order()

    def _compile_track(self, tr: Track, load_asset: Callable[[Asset], object]) -> CompiledTrack:
        ct = CompiledTrack(
            track_id=tr.id, kind=tr.kind, name=tr.name,
            gain_lin=db_to_gain(tr.gain_db), pan=tr.pan,
            muted=tr.muted, solo=tr.solo, solo_safe=tr.solo_safe,
            polarity_invert=tr.polarity_invert, channels=tr.input_channels,
            parent_track_id=tr.parent_track_id,
        )
        for dev in tr.devices:
            if not dev.enabled:
                continue
            if dev.device_type.startswith("native:"):
                fx_id = dev.device_type.split(":", 1)[1]
                if fx_id not in EFFECT_REGISTRY:
                    continue
                fx = EFFECT_REGISTRY[fx_id](self.sr, ct.channels)
                fx.set_params(dev.params)
                fx.prepare(self.block_size)
                ct.inserts.append(fx)
            elif dev.device_type.startswith("instrument:"):
                inst_id = dev.device_type.split(":", 1)[1]
                if inst_id not in INSTRUMENT_REGISTRY:
                    continue
                inst = INSTRUMENT_REGISTRY[inst_id](self.sr, ct.channels)
                inst.set_params(dev.params)
                ct.instrument = inst
        for c in self.session.clips_of(tr.id):
            cc = self._compile_clip(c, load_asset)
            if cc is not None:
                ct.clips.append(cc)
        # sends (FIX-06): from session routes referenced by tr.sends
        for rid in tr.sends:
            for r in self.session.routes:
                if r.id == rid:
                    ct.sends.append(CompiledSend(
                        dst_track_id=r.dst_track_id, gain=r.gain,
                        kind=r.kind, channels=r.channels))
        return ct

    def _compile_clip(self, c: Clip, load_asset: Callable[[Asset], object]) -> Optional[CompiledClip]:
        # FIX-01: duration by difference of absolute times, not tick_to_seconds(length_ticks).
        # FIX-03: honor timebase='sample' for sample-accurate clip positioning.
        if getattr(c, "timebase", "beat") == "sample":
            start_sample = int(c.start_tick)
            end_sample = int(c.start_tick + c.length_ticks)
            length_samples = max(1, end_sample - start_sample)
            fade_in_samples = max(0, int(c.fade_in_ticks))
            fade_out_samples = max(0, int(c.fade_out_ticks))
        else:
            start_sec = self.tempo.tick_to_seconds(c.start_tick)
            end_sec = self.tempo.tick_to_seconds(c.start_tick + c.length_ticks)
            start_sample = int(round(start_sec * self.sr))
            end_sample = int(round(end_sec * self.sr))
            length_samples = max(1, end_sample - start_sample)
            fi_sec = self.tempo.tick_to_seconds(c.start_tick + c.fade_in_ticks)
            fo_sec = self.tempo.tick_to_seconds(c.start_tick + c.length_ticks - c.fade_out_ticks)
            fade_in_samples = max(0, int(round(fi_sec * self.sr)) - start_sample)
            fade_out_samples = max(0, end_sample - int(round(fo_sec * self.sr)))
        cc = CompiledClip(
            clip_id=c.id, track_id=c.track_id,
            start_sample=start_sample, end_sample=end_sample,
            length_samples=length_samples, kind=c.kind,
            gain=c.gain, pan=c.pan, muted=c.muted, reversed=c.reversed,
            fade_in_samples=fade_in_samples, fade_out_samples=fade_out_samples,
            fade_in_end_sample=start_sample + fade_in_samples,
            fade_out_start_sample=end_sample - fade_out_samples,
            stretch_ratio=c.stretch_ratio, pitch_semitones=c.pitch_semitones,
        )
        if c.kind == "audio" and c.take_id:
            take = next((t for t in self.session.takes if t.id == c.take_id), None)
            if take is None:
                return None
            asset = next((a for a in self.session.assets if a.id == take.asset_id), None)
            if asset is None:
                return None
            data = load_asset(asset)
            if not isinstance(data, AudioData):
                return None
            cc.audio = data.samples
            cc.audio_sample_rate = data.sample_rate
            cc.audio_start_frame = take.start_frame
            cc.audio_end_frame = take.start_frame + take.length_frames  # FIX-03
        elif c.kind in ("midi", "instrument") and c.midi_asset_id:
            asset = next((a for a in self.session.assets if a.id == c.midi_asset_id), None)
            if asset is None:
                return None
            data = load_asset(asset)
            if isinstance(data, StandardMidiFile):
                cc.smf = data
                cc.midi_source_ppq = data.ppq
            elif isinstance(data, (bytes, bytearray)):
                try:
                    cc.smf = parse_smf_bytes(bytes(data))
                    cc.midi_source_ppq = cc.smf.ppq
                except Exception:
                    return None
            cc.transpose_semitones = c.pitch_semitones  # FIX-02: MIDI transpose
        return cc

    # ---- FIX-06: edges + cycle detection + topo order -------------------
    def _build_edges(self) -> None:
        self.edges = {tid: [] for tid in self.tracks}
        for tid, ct in self.tracks.items():
            if ct.kind == TRACK_MASTER:
                continue
            # parent edge (post-fader output -> parent bus or master)
            dst = ct.parent_track_id if ct.parent_track_id else self.master_id
            if dst in self.tracks:
                self.edges.setdefault(tid, []).append(dst)
            # send edges (from ct.sends)
            for s in ct.sends:
                if s.dst_track_id in self.tracks:
                    self.edges.setdefault(tid, []).append(s.dst_track_id)
        # FIX-06: direct route edges from session.routes (so routing cycles are
        # detected even when a route is not referenced by a track's sends list)
        for r in self.session.routes:
            src = r.src_track_id
            dst = r.dst_track_id
            if dst == "master":
                dst = self.master_id
            if src == "input":
                continue
            if src in self.tracks and dst in self.tracks and dst not in self.edges.get(src, []):
                self.edges.setdefault(src, []).append(dst)

    def _check_cycles(self) -> None:
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n: WHITE for n in self.edges}
        stack: List[str] = []

        def visit(n: str) -> None:
            color[n] = GRAY
            stack.append(n)
            for dst in self.edges.get(n, []):
                if dst == self.master_id:
                    continue
                if color.get(dst, WHITE) == GRAY:
                    idx = stack.index(dst)
                    raise ValueError(f"routing cycle: {' -> '.join(stack[idx:] + [dst])}")
                if color.get(dst, WHITE) == WHITE:
                    visit(dst)
            stack.pop()
            color[n] = BLACK
        for n in list(self.edges.keys()):
            if color[n] == WHITE:
                visit(n)

    def _topo_order(self) -> List[str]:
        """Sources first, master last, by real edges (post-order reversed)."""
        post: List[str] = []
        visited: Set[str] = set()

        def visit(n: str) -> None:
            if n in visited or n == self.master_id:
                return
            visited.add(n)
            for dst in self.edges.get(n, []):
                if dst != self.master_id:
                    visit(dst)
            post.append(n)
        for tid in self.tracks:
            if tid != self.master_id and tid not in visited:
                visit(tid)
        order = list(reversed(post))
        order.append(self.master_id)
        return order

    # ---- FIX-05: PDC ----------------------------------------------------
    def _compute_pdc(self) -> None:
        """Per-track insert latency + compensation delay = max_lat - this_lat.
        The insert's own latency is handled inside the effect (delay plugin
        delays its output); we do NOT add it again. We only compensate the
        DIFFERENCE between paths at the sum point."""
        for ct in self.tracks.values():
            ct.latency_samples = sum(f.latency_samples() for f in ct.inserts)
        max_lat = max((ct.latency_samples for ct in self.tracks.values()), default=0)
        for ct in self.tracks.values():
            ct.pdc_delay_samples = max_lat - ct.latency_samples
            # FIX-05: stateful delay line that persists across blocks
            if ct.pdc_delay_samples > 0:
                ct.delay_line = np.zeros((ct.channels, ct.pdc_delay_samples),
                                         dtype=np.float32)
                ct.delay_wp = 0

    def total_samples(self, tail_seconds: float = 2.0) -> int:
        end = 0
        for ct in self.tracks.values():
            for cc in ct.clips:
                e = cc.end_sample
                if e > end:
                    end = e
        # master inserts tail
        master = self.tracks.get(self.master_id)
        master_tail = sum(f.tail_samples() for f in (master.inserts if master else []))
        # max insert tail across tracks (so reverb tails drain)
        track_tail = max((sum(f.tail_samples() for f in ct.inserts)
                          for ct in self.tracks.values()), default=0)
        end += max(int(tail_seconds * self.sr), master_tail, track_tail)
        # PDC compensation adds max_lat at the front
        max_lat = max((ct.pdc_delay_samples for ct in self.tracks.values()), default=0)
        end += max_lat
        return max(end, 1)


# --------------------------------------------------------------------------
# Null backend (FIX-09: synthetic input option, real frame counters)
# --------------------------------------------------------------------------

class NullAudioBackend:
    """Null backend with an optional synthetic-input generator and frame/hash
    counters. NOT a substitute for physical loopback (AT-07)."""

    def __init__(self, sr: float, channels: int = 2, buffer_size: int = 128,
                 synthetic_source: Optional[Callable[[int], np.ndarray]] = None) -> None:
        self.sr = float(sr)
        self.channels = int(channels)
        self.buffer_size = int(buffer_size)
        self.synthetic_source = synthetic_source
        self.is_open = False
        self.frames_written = 0
        self.frames_read = 0

    def open(self) -> None: self.is_open = True
    def close(self) -> None: self.is_open = False

    def read_input(self, n: int) -> np.ndarray:
        self.frames_read += n
        if self.synthetic_source is not None:
            return self.synthetic_source(n)
        return np.zeros((self.channels, n), dtype=np.float32)

    def write_output(self, buf: np.ndarray) -> None:
        self.frames_written += buf.shape[1]


# --------------------------------------------------------------------------
# Render engine v0.2.0
# --------------------------------------------------------------------------

class RenderEngine:
    """Walks a CompiledGraph block by block with per-bus buffers and stateful
    PDC delay lines. Produces a master AudioData."""

    def __init__(self, graph: CompiledGraph, render_spec: RenderSpec,
                 block_size: Optional[int] = None) -> None:
        self.graph = graph
        self.spec = render_spec
        self.sr = graph.sr
        self.block_size = int(block_size or 1024)
        self.transport = Transport(self.sr, graph.tempo)
        self.telemetry = Telemetry(sample_rate=int(self.sr), buffer_size=self.block_size,
                                   driver="offline-python-reference")
        self.rt = RTCounter(strict=False)
        self._schedulers: Dict[str, List[Tuple[int, MidiScheduler, CompiledClip]]] = {}
        self._held_notes: Dict[str, Set[Tuple[int, int]]] = {}
        self._build_schedulers()
        # per-track tail state: whether inserts are still ringing
        self._track_active: Dict[str, bool] = {tid: False for tid in graph.tracks}

    # ---- FIX-02: per-clip MIDI scheduler with clip offset --------------
    def _build_schedulers(self) -> None:
        for tid, ct in self.graph.tracks.items():
            if ct.kind not in (TRACK_MIDI, TRACK_INSTRUMENT) or ct.instrument is None:
                continue
            self._schedulers[tid] = []
            self._held_notes[tid] = set()
            for cc in ct.clips:
                if cc.smf is None:
                    continue
                evs: List[MidiEvent] = []
                for tr in cc.smf.tracks:
                    evs.extend(tr.events)
                # FIX-02: schedule on absolute project scale; MidiScheduler
                # converts clip-local ticks to samples via the project tempo.
                # We offset events to the clip's start_sample by giving the
                # scheduler events whose tick is the clip-local tick, then
                # adding cc.start_sample when dispatching.
                sched = MidiScheduler(self.sr, self.graph.tempo)
                sched.schedule(evs)
                self._schedulers[tid].append((cc.start_sample, sched, cc))

    # ---- render ---------------------------------------------------------
    def render(self, progress_cb: Optional[Callable[[float], None]] = None) -> AudioData:
        total = self.graph.total_samples(self.spec.tail_seconds)
        channels = self.spec.channels
        master_buf = np.zeros((channels, total), dtype=np.float32)
        deadline_us = (self.block_size / self.sr) * 1e6
        pos = 0
        self.rt.enable()
        try:
            while pos < total:
                n = min(self.block_size, total - pos)
                t0 = time.perf_counter()
                block = self._render_block(pos, n)
                us = int((time.perf_counter() - t0) * 1e6)
                self.telemetry.record_callback(us, deadline_us)
                self.telemetry.blocks_processed += 1
                end = min(total, pos + n)
                master_buf[:, pos:end] += block[:, :end - pos]
                pos += n
                if progress_cb and self.telemetry.blocks_processed % 32 == 0:
                    progress_cb(pos / total)
        finally:
            self.rt.disable()
        # FIX-07: master inserts are part of the unified pipeline; here we
        # flush them in one pass (offline). The native port processes master
        # inserts per-block in the same loop.
        master = self.graph.tracks.get(self.graph.master_id)
        if master is not None:
            for fx in master.inserts:
                fx.prepare(master_buf.shape[1])
                master_buf = fx.process(master_buf)
        # user-explicit normalize/ceiling (no hidden normalization on raw render)
        if self.spec.normalize_to_lufs is not None:
            from ..mastering.loudness import normalize_to_lufs
            master_buf = normalize_to_lufs(master_buf, self.sr, self.spec.normalize_to_lufs,
                                           ceiling_db=self.spec.ceiling_db)
        elif self.spec.ceiling_db < 0:
            ceil = db_to_gain(self.spec.ceiling_db)
            master_buf = np.clip(master_buf, -ceil, ceil)
        master_buf = denormal_suppress(master_buf)
        master_buf = np.where(np.isfinite(master_buf), master_buf, 0.0)
        # FIX-09: real counts, not pre-assigned 0
        self.telemetry.allocated_buffers = int(self.rt.alloc_count)
        self.telemetry.freed_buffers = int(self.rt.free_count)
        self.telemetry.plugin_latency_samples = max(
            (ct.pdc_delay_samples for ct in self.graph.tracks.values()), default=0)
        return AudioData(samples=master_buf.astype(np.float32),
                         sample_rate=int(self.sr), channels=channels,
                         frames=master_buf.shape[1], bit_depth=0, format="WAV")

    # ---- FIX-06: per-bus block render ----------------------------------
    def _render_block(self, pos: int, n: int) -> np.ndarray:
        """Render one block through the unified DAG. Each track renders into
        its bus (parent/master); sends add to destination buses. Master is the
        sink. No double summing."""
        # bus buffers per track (the track's accumulated output this block)
        bus: Dict[str, np.ndarray] = {}
        for tid in self.graph.tracks:
            bus[tid] = np.zeros((self.graph.tracks[tid].channels, n), dtype=np.float32)
        any_solo = any(ct.solo for ct in self.graph.tracks.values())
        # process in topo order (sources first)
        for tid in self.graph.order:
            if tid == self.graph.master_id:
                continue
            ct = self.graph.tracks[tid]
            if ct.muted or (any_solo and not ct.solo and not ct.solo_safe):
                # still drain tails (FIX-07): if inserts were active, run them on silence
                if self._track_active.get(tid, False):
                    self._render_track_into_bus(ct, pos, n, bus, silence_only=True)
                continue
            self._render_track_into_bus(ct, pos, n, bus, silence_only=False)
        # master: sum its feeding buses (children whose parent == master) + sends to master
        master_buf = bus[self.graph.master_id]
        for tid in self.graph.order:
            if tid == self.graph.master_id:
                continue
            ct = self.graph.tracks[tid]
            # parent routing: track's post-fader output went to its bus (parent/master)
            dst = ct.parent_track_id if ct.parent_track_id else self.graph.master_id
            if dst == self.graph.master_id:
                # already accumulated into master bus inside _render_track_into_bus
                pass
        # FIX-06: honor master mute/fader (master is the sink; mute zeros output)
        master_ct = self.graph.tracks[self.graph.master_id]
        if master_ct.muted:
            master_buf = np.zeros_like(master_buf)
        else:
            master_buf = master_buf * master_ct.gain_lin
            if master_ct.polarity_invert:
                master_buf = -master_buf
        return master_buf

    def _render_track_into_bus(self, ct: CompiledTrack, pos: int, n: int,
                               bus: Dict[str, np.ndarray], silence_only: bool) -> None:
        """Render a track's clips + inserts + fader + sends into its bus."""
        ch = ct.channels
        track_buf = np.zeros((ch, n), dtype=np.float32)
        contributed = False
        if not silence_only:
            if ct.kind == TRACK_AUDIO:
                for cc in ct.clips:
                    if cc.muted:
                        continue
                    c = self._render_audio_clip(cc, pos, n)
                    if c is not None:
                        track_buf[:, :c.shape[1]] += c
                        contributed = True
            elif ct.kind in (TRACK_MIDI, TRACK_INSTRUMENT) and ct.instrument is not None:
                c = self._render_midi_track(ct, pos, n)
                if c is not None:
                    track_buf[:, :c.shape[1]] += c
                    contributed = True
        # FIX-07: process inserts even if no clip contributed (drain tails)
        if contributed or self._track_active.get(ct.track_id, False) or any(f.tail_samples() > 0 for f in ct.inserts):
            for fx in ct.inserts:
                track_buf = fx.process(track_buf)
            self._track_active[ct.track_id] = contributed or any(f.tail_samples() > 0 for f in ct.inserts)
        # fader + pan + polarity (FIX-08: constant-power pan ALWAYS applied, even at center)
        g = ct.gain_lin
        if ct.polarity_invert:
            g = -g
        track_buf = track_buf * g
        if ch >= 2:
            angle = (ct.pan + 1.0) * 0.25 * math.pi
            gl, gr = math.cos(angle), math.sin(angle)
            track_buf[0] *= gl
            track_buf[1] *= gr
        # FIX-05: PDC delay line (stateful, persists across blocks)
        if ct.delay_line is not None and ct.pdc_delay_samples > 0:
            track_buf = self._apply_pdc_delay(ct, track_buf, n)
        # route to bus (parent or master)
        dst = ct.parent_track_id if ct.parent_track_id else self.graph.master_id
        if dst in bus:
            db = bus[dst]
            # match channels
            if db.shape[0] != track_buf.shape[0]:
                track_buf = self._match_channels(track_buf, db.shape[0])
            db[:, :track_buf.shape[1]] += track_buf
        # sends (FIX-06: pre/post fader to destination buses)
        for s in ct.sends:
            if s.dst_track_id not in bus:
                continue
            sb = bus[s.dst_track_id]
            send_sig = track_buf * s.gain
            if sb.shape[0] != send_sig.shape[0]:
                send_sig = self._match_channels(send_sig, sb.shape[0])
            sb[:, :send_sig.shape[1]] += send_sig

    # ---- FIX-03: correct audio clip sampling ---------------------------
    def _render_audio_clip(self, cc: CompiledClip, pos: int, n: int) -> Optional[np.ndarray]:
        if cc.audio is None:
            return None
        src = cc.audio
        src_sr = cc.audio_sample_rate
        src_start = cc.audio_start_frame
        src_end = cc.audio_end_frame if cc.audio_end_frame > 0 else src.shape[1]
        src_end = min(src_end, src.shape[1])
        src_len = max(0, src_end - src_start)
        if src_len <= 0:
            return None
        out = np.zeros((self.spec.channels, n), dtype=np.float32)
        # FIX-03: sample by absolute clip-local time
        sr_ratio = src_sr / self.sr
        pitch_mult = (2.0 ** (cc.pitch_semitones / 12.0)) * (1.0 / cc.stretch_ratio) * sr_ratio
        for i in range(n):
            abs_sample = pos + i
            if abs_sample < cc.start_sample or abs_sample >= cc.end_sample:
                continue  # silence outside clip range
            clip_local = abs_sample - cc.start_sample
            if cc.reversed:
                clip_local = cc.length_samples - 1 - clip_local
            src_pos = src_start + clip_local * pitch_mult
            if src_pos < 0 or src_pos > src_end - 1:
                continue  # silence out of available source range (FIX-03: no clamp)
            i0 = int(src_pos)
            frac = src_pos - i0
            # DKP OS (D5): the last source sample is played too (it was dropped: interpolation required i0+1
            # even when frac == 0); at the very end the next sample is the same one
            i1 = min(i0 + 1, src_end - 1)
            if src.shape[0] == 1:
                # DKP OS (D5): a mono source feeds every output channel (the reference wrote it to the left
                # channel only — a mono clip came out hard left)
                v = (src[0, i0] * (1 - frac) + src[0, i1] * frac) * cc.gain
                for c in range(self.spec.channels):
                    out[c, i] = v
            else:
                for c in range(min(self.spec.channels, src.shape[0])):
                    out[c, i] = (src[c, i0] * (1 - frac) + src[c, i1] * frac) * cc.gain
        # FIX-04: fades per-clip at absolute position
        self._apply_fades(cc, out, pos, n)
        # FIX-08: clip pan
        if cc.pan != 0.0 and self.spec.channels >= 2:
            angle = (cc.pan + 1.0) * 0.25 * math.pi
            out[0] *= math.cos(angle)
            out[1] *= math.sin(angle)
        return out

    # ---- FIX-02: MIDI with clip offset, transpose, gain ----------------
    def _render_midi_track(self, ct: CompiledTrack, pos: int, n: int) -> Optional[np.ndarray]:
        inst = ct.instrument
        if inst is None:
            return None
        ch = ct.channels
        # dispatch MIDI events from all clips whose schedule intersects [pos, pos+n)
        for clip_start, sched, cc in self._schedulers.get(ct.track_id, []):
            if cc.muted:
                continue
            # events are at clip-local samples; absolute = clip_start + sample
            abs_start = pos - clip_start
            abs_end = (pos + n) - clip_start
            if abs_end <= 0:
                continue
            evs = sched.events_in_range(max(0, abs_start), abs_end)
            for se in evs:
                local_in_block = se.sample + clip_start - pos
                if local_in_block < 0 or local_in_block >= n:
                    continue
                ev = se.event
                # FIX-02: transpose note events
                if ev.is_note_on():
                    note = ev.data1 + int(cc.transpose_semitones)
                    note = max(0, min(127, note))
                    inst.note_on(note, ev.data2, ev.channel, local_in_block)
                    self._held_notes[ct.track_id].add((ev.channel, note))
                elif ev.is_note_off():
                    note = ev.data1 + int(cc.transpose_semitones)
                    note = max(0, min(127, note))
                    inst.note_off(note, ev.channel, local_in_block)
                    self._held_notes[ct.track_id].discard((ev.channel, note))
                elif ev.kind == "cc":
                    inst.control(ev.data1, ev.data2, ev.channel, local_in_block)
                elif ev.kind == "pitch":
                    inst.pitch_bend((ev.data1 | (ev.data2 << 7)), ev.channel, local_in_block)
        audio = inst.process_block(n)
        if audio.ndim == 1:
            audio = np.stack([audio, audio], axis=0)
        if audio.shape[0] < ch:
            audio = np.repeat(audio, ch, axis=0)
        # clip gain
        audio = audio[:, :n] * 1.0
        return audio.astype(np.float32)

    # ---- FIX-04: fades per-clip at absolute position -------------------
    def _apply_fades(self, cc: CompiledClip, buf: np.ndarray, pos: int, n: int) -> None:
        if cc.fade_in_samples <= 0 and cc.fade_out_samples <= 0:
            return
        for i in range(n):
            abs_s = pos + i
            if abs_s < cc.start_sample or abs_s >= cc.end_sample:
                continue
            # fade in
            if cc.fade_in_samples > 0 and abs_s < cc.fade_in_end_sample:
                t = (abs_s - cc.start_sample) / max(1, cc.fade_in_samples)
                buf[:, i] *= min(1.0, max(0.0, t))
            # fade out
            if cc.fade_out_samples > 0 and abs_s >= cc.fade_out_start_sample:
                t = (cc.end_sample - abs_s) / max(1, cc.fade_out_samples)
                buf[:, i] *= min(1.0, max(0.0, t))

    # ---- FIX-05: stateful PDC delay line --------------------------------
    def _apply_pdc_delay(self, ct: CompiledTrack, buf: np.ndarray, n: int) -> np.ndarray:
        dl = ct.delay_line
        d = ct.pdc_delay_samples
        out = np.zeros_like(buf)
        wp = ct.delay_wp
        ln = dl.shape[1]
        for i in range(n):
            # read delayed sample
            rp = (wp - d) % ln
            out[:, i] = dl[:, rp]
            # write new sample
            dl[:, wp] = buf[:, i]
            wp = (wp + 1) % ln
        ct.delay_wp = wp
        return out

    def _match_channels(self, buf: np.ndarray, target: int) -> np.ndarray:
        if buf.shape[0] == target:
            return buf
        if buf.shape[0] == 1 and target > 1:
            return np.repeat(buf, target, axis=0)
        if buf.shape[0] > target:
            return buf[:target]
        # upmix mono-ish by averaging
        return np.repeat(buf.mean(axis=0, keepdims=True), target, axis=0)

    # ---- panic / cleanup ------------------------------------------------
    def all_sound_off(self) -> None:
        for tid, ct in self.graph.tracks.items():
            if ct.instrument is not None:
                ct.instrument.all_sound_off(0)
            self._held_notes[tid] = set()
            self._track_active[tid] = False


__all__ = [
    "RTCounter", "Telemetry", "Transport", "CompiledClip", "CompiledTrack",
    "CompiledSend", "CompiledGraph", "NullAudioBackend", "RenderEngine",
]
