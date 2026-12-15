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
* Output (R1-F): WAV/AIFF/W64/RF64 (16/24-bit PCM, 32-bit float), FLAC 16/24, OGG Vorbis, Opus, MP3 (libsndfile
  codecs), any RenderSpec rate (streamed polyphase resampler with a measured passband/stopband, see
  mastering/resample.py), loudness normalisation by explicit choice (two passes; the gain never exceeds what keeps
  the true peak at the ceiling: no clipping, no soft clipper), TPDF dither only for integer formats, once, at the
  end. Every export writes a render log ``<file>.render.json`` (settings, range, loudness, true peak, LRA, DC,
  clipped samples, intersample overs, phase correlation, crest factor, hash). Stems: ``render_stems``. An
  impossible request (codec rate, bit depth, channel layout) is a typed ``unsupported`` error before any work.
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
# R1-F: (format, bit depth) -> (libsndfile format, subtype); bit depth 0/32 = 32-bit float; lossy formats ignore it
_PCM = {16: "PCM_16", 24: "PCM_24", 32: "FLOAT", 0: "FLOAT"}
_CONTAINERS = {"WAV": "WAV", "AIFF": "AIFF", "W64": "W64", "RF64": "RF64", "WAVEX": "WAVEX"}
_LOSSY = {"OGG": ("OGG", "VORBIS"), "OPUS": ("OGG", "OPUS"), "MP3": ("MP3", "MPEG_LAYER_III")}
_LOSSY_RATES = {"OPUS": (48000,), "MP3": (32000, 44100, 48000), "OGG": None}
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
    report: Optional[dict] = None
    report_path: Optional[str] = None


def check_spec(session: Session, spec: RenderSpec) -> tuple:
    """(format, subtype) or RenderError('unsupported') — before any work is done."""
    import soundfile as sf
    fmt = str(getattr(spec, "format", "WAV") or "WAV").upper()
    if fmt == "AIF":
        fmt = "AIFF"
    bits = int(getattr(spec, "bit_depth", 24))
    rate = int(getattr(spec, "sample_rate", 0) or session.sample_rate)
    if fmt in _LOSSY:
        container, subtype = _LOSSY[fmt]
        rates = _LOSSY_RATES[fmt]
        if rates is not None and rate not in rates:
            raise RenderError("unsupported", f"{fmt} export at {rate} Hz is not possible (codec rates: "
                                             f"{', '.join(map(str, rates))})")
        if container not in sf.available_formats() or subtype not in sf.available_subtypes(container):
            raise RenderError("unsupported", f"{fmt} is not available in this libsndfile build")
    elif fmt == "FLAC":
        if bits not in (16, 24):
            raise RenderError("unsupported", "FLAC export is 16 or 24-bit")
        container, subtype = "FLAC", _PCM[bits]
    elif fmt in _CONTAINERS:
        if bits not in _PCM:
            raise RenderError("unsupported", f"{fmt} export is 16/24-bit PCM or 32-bit float")
        container, subtype = _CONTAINERS[fmt], _PCM[bits]
    else:
        raise RenderError("unsupported", f"export format {fmt} is not supported")
    if int(getattr(spec, "channels", 2)) not in (1, 2):
        raise RenderError("unsupported", "only mono and stereo export are supported")
    return container, subtype


def _integer_bits(container: str, subtype: str) -> int:
    return {"PCM_16": 16, "PCM_24": 24}.get(subtype, 0) if container not in ("OGG", "MP3") else 0


def _qc_stats():
    return {"sum": None, "sum_lr": 0.0, "sum_ll": 0.0, "sum_rr": 0.0, "clipped": 0, "n": 0}


def _qc_feed(q, x: np.ndarray) -> None:
    """x: (n, ch) final float signal."""
    s = x.sum(axis=0, dtype=np.float64)
    q["sum"] = s if q["sum"] is None else q["sum"] + s
    q["n"] += x.shape[0]
    q["clipped"] += int(np.count_nonzero(np.abs(x) >= 1.0))
    if x.shape[1] >= 2:
        q["sum_lr"] += float(np.dot(x[:, 0], x[:, 1]))
        q["sum_ll"] += float(np.dot(x[:, 0], x[:, 0]))
        q["sum_rr"] += float(np.dot(x[:, 1], x[:, 1]))


def _qc_result(q, m) -> dict:
    import math
    n = max(1, q["n"])
    dc = [round(float(v) / n, 7) for v in (q["sum"] if q["sum"] is not None else [])]
    corr = None
    if q["sum_ll"] > 0 and q["sum_rr"] > 0:
        corr = round(q["sum_lr"] / math.sqrt(q["sum_ll"] * q["sum_rr"]), 4)
    crest = (round(m.sample_peak_dbfs - m.rms_dbfs, 2)
             if math.isfinite(m.sample_peak_dbfs) and math.isfinite(m.rms_dbfs) else None)
    return {"dc_offset": dc, "clipped_samples": q["clipped"], "intersample_over": bool(m.true_peak_dbtp > 0.0),
            "phase_correlation": corr, "crest_factor_db": crest}


def _write_final(sf, tmp, blocks, container, subtype, rate, channels, spec, gain_db, cancel, progress, total, meter,
                 qc):
    """Write the final file: gain -> dither (integer formats) -> integer codes or float; returns frames written."""
    from ..mastering.loudness import apply_dither, to_int
    bits = _integer_bits(container, subtype)
    gain = 10.0 ** (gain_db / 20.0)
    seed = spec.dither_seed
    rng_seed = seed if seed is not None else int.from_bytes(os.urandom(8), "little")
    dither_mode = spec.dither if bits else "off"
    kw = {}
    if container in ("OGG", "MP3"):
        kw["compression_level"] = float(min(1.0, max(0.0, 1.0 - float(spec.quality))))
        if container == "MP3":
            kw["bitrate_mode"] = "VARIABLE"
    written = 0
    block_no = 0
    with sf.SoundFile(tmp, "w", samplerate=rate, channels=channels, subtype=subtype, format=container, **kw) as out:
        for blk in blocks:
            if cancel is not None and cancel.is_set():
                raise RenderError("cancelled", "export cancelled — the previous file is unchanged")
            x = np.asarray(blk, dtype=np.float64) * gain
            meter.feed(x.T)
            _qc_feed(qc, x)
            if bits:
                if dither_mode != "off":
                    x = apply_dither(x, bits, dither_mode, seed=rng_seed + block_no)
                codes = to_int(x, bits)
                out.write(codes.astype(np.int16) if bits == 16 else (codes.astype(np.int32) << 8))
            else:
                out.write(x.astype(np.float32))
            written += x.shape[0]
            block_no += 1
            if progress and total:
                progress(min(1.0, written / total))
    return written, (dither_mode, seed)


def _resampled(blocks, src: int, dst: int, channels: int):
    """Stream through the export resampler (aligned, no latency)."""
    if src == dst:
        yield from blocks
        return
    from ..mastering.resample import StreamResampler
    rs = StreamResampler(src, dst, channels)
    for b in blocks:
        y = rs.process(b)
        if y.shape[0]:
            yield y
    y = rs.flush()
    if y.shape[0]:
        yield y


def render(session: Session, loader: Callable, destination: str, spec: Optional[RenderSpec] = None, *,
           engine: str = "native", block_size: int = 256, cancel: Optional[threading.Event] = None,
           progress: Optional[Callable[[float], None]] = None, plugins=None, compile_options=None) -> RenderResult:
    """Render ``session`` (an immutable snapshot) to ``destination``. See the module docstring."""
    import soundfile as sf
    from ..mastering.loudness import LoudnessMeter, normalization_gain
    if engine not in ENGINES:
        raise RenderError("invalid", f"unknown render engine {engine!r}")
    spec = spec or session.render_spec
    container, subtype = check_spec(session, spec)
    plan = make_render_plan(session, spec, loader)
    rate = int(getattr(spec, "sample_rate", 0) or session.sample_rate)
    src_rate = int(session.sample_rate)
    out_frames = int(round(plan.total_frames * rate / src_rate))
    dest = os.path.abspath(destination)
    parent = os.path.dirname(dest) or "."
    ensure_dir(parent)
    tag = uuid.uuid4().hex[:8]
    tmp = os.path.join(parent, f".{os.path.basename(dest)}.{tag}.part")
    pass1 = os.path.join(parent, f".{os.path.basename(dest)}.{tag}.pass1.w64")
    channels = int(spec.channels)
    from functools import partial
    produce = partial(_native_blocks, plugins=plugins, compile_options=compile_options) if engine == "native" \
        else _oracle_blocks
    report = {"engine": engine, "revision": int(session.revision), "format": container, "subtype": subtype,
              "sample_rate": rate, "channels": channels,
              "range_frames": [plan.start_frame, plan.start_frame + plan.total_frames], "project_rate": src_rate}
    if rate != src_rate:
        from ..mastering.resample import spec as rs_spec
        report["sample_rate_conversion"] = rs_spec(src_rate, rate)
    try:
        def rendered():
            for block in produce(session, loader, spec, plan, block_size):
                if cancel is not None and cancel.is_set():
                    raise RenderError("cancelled", "export cancelled — the previous file is unchanged")
                yield block
        gain_db = 0.0
        if spec.normalize_to_lufs is not None:
            # pass 1: the converted signal in 32-bit float, measured; pass 2 applies the gain
            m1 = LoudnessMeter(rate, channels)
            n1 = 0
            with sf.SoundFile(pass1, "w", samplerate=rate, channels=channels, subtype="FLOAT", format="W64") as f1:
                for y in _resampled(rendered(), src_rate, rate, channels):
                    f1.write(y.astype(np.float32))
                    m1.feed(y.T)
                    n1 += y.shape[0]
                    if progress and out_frames:
                        progress(min(0.5, 0.5 * n1 / out_frames))
            plan_n = normalization_gain(m1.result(), float(spec.normalize_to_lufs), float(spec.ceiling_db))
            gain_db = plan_n.gain_db
            report["normalization"] = plan_n.to_dict()

            def second():
                with sf.SoundFile(pass1, "r") as f1:
                    while True:
                        b = f1.read(65536, dtype="float64", always_2d=True)
                        if not len(b):
                            break
                        yield b
            source = second()
            prog = (lambda v: progress(0.5 + 0.5 * v)) if progress else None
        else:
            source = _resampled(rendered(), src_rate, rate, channels)
            prog = progress
        meter = LoudnessMeter(rate, channels)
        qc = _qc_stats()
        written, (dmode, dseed) = _write_final(sf, tmp, source, container, subtype, rate, channels, spec, gain_db,
                                               cancel, prog, out_frames, meter, qc)
        if written != out_frames:
            raise RenderError("failed", f"rendered {written} frames, plan {out_frames}")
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
    finally:
        _remove(pass1)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    m = meter.result()
    report.update({"frames": written, "duration_s": round(written / rate, 6), "sha256": h.hexdigest(),
                   "bytes": os.path.getsize(dest), "gain_db": round(gain_db, 4),
                   "dither": {"mode": dmode, "seed": dseed} if dmode != "off" else {"mode": "off"},
                   "loudness": m.to_dict(), "qc": _qc_result(qc, m)})
    rpath = dest + ".render.json"
    try:
        import json
        rtmp = rpath + f".{tag}.part"
        with open(rtmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(rtmp, rpath)
    except OSError:
        rpath = None                                     # the audio is written; the log is best effort
    return RenderResult(dest, written, rate, channels, int(session.revision), plan, engine, container,
                        int(spec.bit_depth), report["bytes"], report["sha256"], report, rpath)


STEM_NOTE = ("Stems are the top-level streams (tracks, groups and returns that feed the master) taken at the master "
             "input, so their sum equals the mix before the master chain. Through the master chain "
             "(stem_master_chain) the sum equals the mix only if the master chain is linear. Sends keep feeding "
             "their returns (the wet signal is in the return's stem) and sidechain keys stay active as in the mix.")


def stem_ids(session: Session):
    from .session_compiler import output_of
    from ..domain.model import TRACK_MASTER
    return [t.id for t in session.tracks if t.kind != TRACK_MASTER and output_of(session, t) == "master"]


def render_stems(session: Session, loader: Callable, directory: str, spec: Optional[RenderSpec] = None, *,
                 block_size: int = 256, cancel: Optional[threading.Event] = None, plugins=None,
                 progress: Optional[Callable[[float], None]] = None):
    """One file per top-level stream (``<directory>/<track id>.<ext>``) and a manifest with the stem policy."""
    import json
    spec = spec or session.render_spec
    ids = stem_ids(session)
    if not ids:
        raise RenderError("invalid", "no tracks to export as stems")
    ext = {"WAV": "wav", "AIFF": "aif", "FLAC": "flac", "OGG": "ogg", "OPUS": "opus", "MP3": "mp3", "W64": "w64",
           "RF64": "wav", "WAVEX": "wav"}.get(str(spec.format).upper(), "wav")
    ensure_dir(directory)
    results = []
    for i, tid in enumerate(ids):
        opts = {"stem_of": {tid}, "master_chain": bool(spec.stem_master_chain)}
        prog = (lambda v, i=i: progress((i + v) / len(ids))) if progress else None
        r = render(session, loader, os.path.join(directory, f"{tid}.{ext}"), spec, block_size=block_size,
                   cancel=cancel, progress=prog, plugins=plugins, compile_options=opts)
        results.append(r)
    manifest = {"policy": "master_chain" if spec.stem_master_chain else "master_input", "note": STEM_NOTE,
                "stems": [{"track_id": tid, "path": os.path.basename(r.path), "frames": r.frames,
                           "sha256": r.sha256} for tid, r in zip(ids, results)]}
    mp = os.path.join(directory, "stems.json")
    with open(mp + ".part", "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(mp + ".part", mp)
    return results, manifest


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _native_blocks(session: Session, loader, spec: RenderSpec, plan: RenderPlan, block_size: int, plugins=None,
                   compile_options=None):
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
                                             missing_plugins="error", **(compile_options or {}))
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


__all__ = ["ENGINES", "RenderError", "RenderResult", "check_spec", "render", "render_stems", "stem_ids", "STEM_NOTE"]
