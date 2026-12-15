# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpas.application.render_service — the one export path for GUI, CLI and host (DKP OS, D5 / AS8R-05).

* The plan comes from ``make_render_plan`` of an immutable snapshot (revision + assets bound to the snapshot's
  project folder).
* Production engine: the native engine driven offline, block by block, into a streaming writer — no whole-song
  buffer. The render starts at the plan's start frame: the engine seeks to ``start - preroll`` and the preroll
  output is discarded, so delay lines and notes that began shortly before the range sound as in playback.
* The Python reference engine runs only when explicitly requested (``engine="oracle"``) and the result says
  which engine produced the file; an unavailable native engine is a typed error, never a silent switch.
* Output: WAV/AIFF/FLAC (16/24-bit PCM, 32-bit float for WAV/AIFF), the session sample rate and the graph's
  channel count. Anything else — another rate, an unsupported format or bit depth — is a typed ``unsupported``
  error before anything is written (no resampling or format is silently ignored).
* Temporary file next to the destination; the destination is replaced only after a complete, verified write.
  Cancel or failure removes the temporary file and keeps the previous output.
"""
from __future__ import annotations

import hashlib
import os
import threading
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from ..util import ensure_dir
from ..domain.model import RenderSpec, Session
from .render_plan import RenderPlan, make_render_plan

PREROLL_SECONDS = 2.0
_SUBTYPES = {("WAV", 16): "PCM_16", ("WAV", 24): "PCM_24", ("WAV", 32): "FLOAT",
             ("AIFF", 16): "PCM_16", ("AIFF", 24): "PCM_24", ("AIFF", 32): "FLOAT",
             ("FLAC", 16): "PCM_16", ("FLAC", 24): "PCM_24"}
ENGINES = ("native", "oracle")


class RenderError(Exception):
    """``code``: unsupported, unavailable, cancelled, failed, io, invalid."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class RenderResult:
    path: str
    frames: int
    sample_rate: int
    channels: int
    revision: int
    plan: RenderPlan
    engine: str
    format: str
    bit_depth: int
    bytes: int = 0
    sha256: str = ""


def check_spec(session: Session, spec: RenderSpec) -> tuple:
    """(format, subtype) or RenderError('unsupported') — before any work is done."""
    fmt = str(getattr(spec, "format", "WAV") or "WAV").upper()
    if fmt == "AIF":
        fmt = "AIFF"
    bits = int(getattr(spec, "bit_depth", 24))
    if bits == 0:                                   # RenderSpec: 0 = 32-bit float
        bits = 32
    if (fmt, bits) not in _SUBTYPES:
        raise RenderError("unsupported", f"export format {fmt} {bits}-bit is not supported "
                                         f"(WAV/AIFF 16/24/32f, FLAC 16/24)")
    rate = int(getattr(spec, "sample_rate", 0) or session.sample_rate)
    if rate != int(session.sample_rate):
        raise RenderError("unsupported", f"export at {rate} Hz from a {session.sample_rate} Hz project: "
                                         f"sample-rate conversion is not available — export at the project rate")
    if int(getattr(spec, "channels", 2)) not in (1, 2):
        raise RenderError("unsupported", "only mono and stereo export are supported")
    for flag, what in (("normalize_to_lufs", "loudness normalisation"), ("stems", "stem export")):
        if getattr(spec, flag, None):
            raise RenderError("unsupported", f"{what} is not available in this export path")
    return fmt, _SUBTYPES[(fmt, bits)]


def render(session: Session, loader: Callable, destination: str, spec: Optional[RenderSpec] = None, *,
           engine: str = "native", block_size: int = 256, cancel: Optional[threading.Event] = None,
           progress: Optional[Callable[[float], None]] = None, plugins=None) -> RenderResult:
    """Render ``session`` (an immutable snapshot) to ``destination``. See the module docstring."""
    import soundfile as sf
    if engine not in ENGINES:
        raise RenderError("invalid", f"unknown render engine {engine!r}")
    spec = spec or session.render_spec
    fmt, subtype = check_spec(session, spec)
    plan = make_render_plan(session, spec, loader)
    dest = os.path.abspath(destination)
    parent = os.path.dirname(dest) or "."
    ensure_dir(parent)
    tmp = os.path.join(parent, f".{os.path.basename(dest)}.{uuid.uuid4().hex[:8]}.part")
    channels = int(spec.channels)
    produce = _native_blocks if engine == "native" else _oracle_blocks
    if engine == "native":
        from functools import partial
        produce = partial(_native_blocks, plugins=plugins)
    written = 0
    try:
        with sf.SoundFile(tmp, "w", samplerate=plan.sample_rate, channels=channels, subtype=subtype,
                          format=fmt) as out:
            for block in produce(session, loader, spec, plan, block_size):
                if cancel is not None and cancel.is_set():
                    raise RenderError("cancelled", "export cancelled — the previous file is unchanged")
                out.write(block)
                written += block.shape[0]
                if progress:
                    progress(min(1.0, written / plan.total_frames))
        if written != plan.total_frames:
            raise RenderError("failed", f"rendered {written} frames, plan {plan.total_frames}")
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dest)
    except RenderError:
        _remove(tmp)
        raise
    except OSError as e:
        _remove(tmp)
        raise RenderError("io", f"export not written (previous file unchanged): {e}") from e
    except Exception as e:                  # noqa: BLE001 — engine/compiler failure: typed, file untouched
        _remove(tmp)
        code = getattr(e, "code", None)     # typed errors of the loader/compiler keep their code
        raise RenderError(code if isinstance(code, str) else "failed",
                          f"export failed (previous file unchanged): {e}") from e
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return RenderResult(dest, written, plan.sample_rate, channels, int(session.revision), plan, engine, fmt,
                        int(spec.bit_depth), os.path.getsize(dest), h.hexdigest())


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _native_blocks(session: Session, loader, spec: RenderSpec, plan: RenderPlan, block_size: int, plugins=None):
    """Interleaved float32 blocks (frames, channels) of exactly plan.total_frames frames."""
    import copy
    from ..native_bridge import NativeEngine, compile_session_to_native_graph, is_available
    if not is_available():
        raise RenderError("unavailable", "the native engine is not built (modules/dkp-as/tools/build_native.py); "
                                         "the reference engine runs only when requested explicitly")
    snap = copy.deepcopy(session)
    snap.render_spec = copy.deepcopy(spec)
    ch = int(spec.channels)
    clones = None
    if any(d.device_type in ("clap", "vst3") and d.enabled and not d.bypass for t in snap.tracks for d in t.devices):
        from .plugin_service import ClonePlugins
        clones = plugins if plugins is not None else ClonePlugins(None)
    try:
        ng = compile_session_to_native_graph(snap, loader, block_size=block_size, plugins=clones,
                                             missing_plugins="error")
    except Exception:
        if clones is not None and hasattr(clones, "close"):
            clones.close()
        raise
    latency = int(getattr(ng, "latency_frames", 0))      # R1: total PDC of the graph (output is delayed by it)
    eng = NativeEngine(snap.sample_rate, ch, block_size)
    try:
        eng.open()
        if eng.set_graph(ng) != 0:
            raise RenderError("failed", "engine did not accept the graph")
        eng.start()
        preroll = min(plan.start_frame, int(PREROLL_SECONDS * snap.sample_rate))
        eng.seek(plan.start_frame - preroll)
        skip = preroll + latency                        # the export starts exactly at plan.start_frame
        remaining = plan.total_frames
        while remaining > 0:
            out = eng.process_block(block_size).reshape(-1, ch)
            if skip:
                k = min(skip, out.shape[0])
                skip -= k
                out = out[k:]
                if not out.shape[0]:
                    continue
            if out.shape[0] > remaining:
                out = out[:remaining]
            remaining -= out.shape[0]
            yield np.ascontiguousarray(out)
    finally:
        if not ng.transferred:
            ng.destroy()
        eng.shutdown()
        if clones is not None and hasattr(clones, "close"):
            clones.close()                               # export instances never outlive the export


def _oracle_blocks(session: Session, loader, spec: RenderSpec, plan: RenderPlan, block_size: int):
    """The Python reference engine (explicit request only), cut to the same plan."""
    from ..engine.render import CompiledGraph, RenderEngine
    g = CompiledGraph(session, loader, block_size=max(1024, block_size))
    out = RenderEngine(g, spec, block_size=max(1024, block_size)).render()
    data = np.ascontiguousarray(out.samples.T, dtype=np.float32)
    data = data[plan.start_frame:plan.start_frame + plan.total_frames]
    if data.shape[0] < plan.total_frames:
        data = np.vstack([data, np.zeros((plan.total_frames - data.shape[0], data.shape[1]), np.float32)])
    step = 65536
    for i in range(0, data.shape[0], step):
        yield data[i:i + step, :int(spec.channels)]


__all__ = ["ENGINES", "RenderError", "RenderResult", "check_spec", "render"]
