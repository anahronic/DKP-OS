# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Native bridge: Python ctypes wrapper over libdkpas_engine.so (AS-QA-003-01).

The GUI transport drives the NATIVE C++ runtime via this bridge, NOT the
Python RenderEngine. The Python offline engine remains a reference/oracle and
for offline-only spectral/mastering work.

compile_session_to_native_graph converts a dkpas Session into a native graph
snapshot (SessionCompiler). The transport loop runs the native callback on a
QThread and reads position + meters back to the GUI at 20-60 Hz.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# locate the shared lib (DKP OS, AS8R-09): an explicit path only — DKPAS_ENGINE_LIB, or the module's own build
# directories. No bare-name search through PATH/LD_LIBRARY_PATH/current directory (DLL search injection).
_HERE = os.path.dirname(os.path.abspath(__file__))
_MODULE_ROOT = os.path.dirname(_HERE)
_NAMES = {"win32": ("dkpas_engine.dll", "libdkpas_engine.dll"), "darwin": ("libdkpas_engine.dylib",)}.get(
    __import__("sys").platform, ("libdkpas_engine.so", "libdkpas_engine.so.0"))


def _find_library():
    explicit = os.environ.get("DKPAS_ENGINE_LIB")
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    for sub in ("build", os.path.join("build", "Release"), os.path.join("build", "RelWithDebInfo")):
        for name in _NAMES:
            cand = os.path.join(_MODULE_ROOT, "native", sub, name)
            if os.path.isfile(cand):
                return cand
    return None


LIB_PATH = _find_library()
_LIB = None
LOAD_ERROR = None
if LIB_PATH is not None:
    try:
        _LIB = ctypes.CDLL(os.path.abspath(LIB_PATH))
    except OSError as _e:
        LOAD_ERROR = f"{type(_e).__name__}: {_e}"
        _LIB = None

DKPAS_OK, DKPAS_ERR_BUSY = 0, -6
_RC_NAMES = {-1: "invalid", -2: "nomem", -3: "unsupported", -4: "device", -5: "cancelled", -6: "busy",
             -7: "state", -8: "overflow"}


class NativeError(RuntimeError):
    """Отказ нативного ABI с кодом (``invalid``, ``busy``, ``state``…)."""

    def __init__(self, op: str, rc: int):
        super().__init__(f"{op}: rc={rc} ({_RC_NAMES.get(rc, 'unknown')})")
        self.op, self.rc, self.code = op, rc, _RC_NAMES.get(rc, "unknown")


def _check(op: str, rc) -> int:
    rc = int(rc if rc is not None else 0)
    if rc != DKPAS_OK:
        raise NativeError(op, rc)
    return rc


# set up signatures if loaded
if _LIB is not None:
    _LIB.dkpas_api_version.restype = ctypes.c_uint64
    _LIB.dkpas_engine_create.restype = ctypes.c_void_p
    _LIB.dkpas_engine_create.argtypes = [ctypes.c_uint32, ctypes.c_uint16, ctypes.c_uint16]
    _LIB.dkpas_engine_open.argtypes = [ctypes.c_void_p]; _LIB.dkpas_engine_open.restype = ctypes.c_int
    _LIB.dkpas_engine_start.argtypes = [ctypes.c_void_p]; _LIB.dkpas_engine_start.restype = ctypes.c_int
    _LIB.dkpas_engine_stop.argtypes = [ctypes.c_void_p]; _LIB.dkpas_engine_stop.restype = ctypes.c_int
    _LIB.dkpas_engine_seek.argtypes = [ctypes.c_void_p, ctypes.c_int64]; _LIB.dkpas_engine_seek.restype = ctypes.c_int
    _LIB.dkpas_engine_process.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    _LIB.dkpas_engine_process.restype = ctypes.c_int
    # AS6R-02/6B: offline render entry (works in STOPPED; not the device callback)
    _LIB.dkpas_engine_process_offline.argtypes = _LIB.dkpas_engine_process.argtypes
    _LIB.dkpas_engine_process_offline.restype = ctypes.c_int
    _LIB.dkpas_engine_get_format.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint16), ctypes.POINTER(ctypes.c_uint16)]
    _LIB.dkpas_engine_get_format.restype = ctypes.c_int
    _LIB.dkpas_engine_get_meter.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_int64)]
    _LIB.dkpas_engine_get_meter.restype = ctypes.c_int
    _LIB.dkpas_engine_start_capture.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    _LIB.dkpas_engine_start_capture.restype = ctypes.c_int
    _LIB.dkpas_engine_stop_capture.argtypes = [ctypes.c_void_p]
    _LIB.dkpas_engine_stop_capture.restype = ctypes.c_int
    _LIB.dkpas_engine_get_capture_status.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64)]
    _LIB.dkpas_engine_get_capture_status.restype = ctypes.c_int
    _LIB.dkpas_engine_reset.argtypes = [ctypes.c_void_p]; _LIB.dkpas_engine_reset.restype = ctypes.c_int
    _LIB.dkpas_engine_shutdown.argtypes = [ctypes.c_void_p]
    _LIB.dkpas_engine_set_graph.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; _LIB.dkpas_engine_set_graph.restype = ctypes.c_int
    _LIB.dkpas_engine_set_synth_input.argtypes = [ctypes.c_void_p, ctypes.c_int]; _LIB.dkpas_engine_set_synth_input.restype = ctypes.c_int
    _LIB.dkpas_graph_create.restype = ctypes.c_void_p
    _LIB.dkpas_graph_create.argtypes = [ctypes.c_uint32, ctypes.c_uint16]
    _LIB.dkpas_graph_add_oscillator.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_int, ctypes.c_char_p]
    for _fn in ("dkpas_graph_add_oscillator", "dkpas_graph_add_gain", "dkpas_graph_add_delay",
                "dkpas_graph_add_latency_node", "dkpas_graph_add_midi_instrument", "dkpas_graph_add_audio_clip",
                "dkpas_graph_add_midi", "dkpas_graph_set_in_bus"):
        getattr(_LIB, _fn).restype = ctypes.c_int
    _LIB.dkpas_graph_add_input.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    _LIB.dkpas_graph_add_input.restype = ctypes.c_int
    _LIB.dkpas_graph_add_gain.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_float, ctypes.c_float, ctypes.c_char_p]
    _LIB.dkpas_graph_add_delay.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p]
    _LIB.dkpas_graph_add_latency_node.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p]
    _LIB.dkpas_graph_add_midi_instrument.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    _LIB.dkpas_graph_add_audio_clip.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_float),
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p]
    _LIB.dkpas_graph_add_midi.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint8),
        ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32]
    _LIB.dkpas_graph_set_in_bus.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    _LIB.dkpas_graph_prepare.argtypes = [ctypes.c_void_p]; _LIB.dkpas_graph_prepare.restype = ctypes.c_int
    _LIB.dkpas_graph_destroy.argtypes = [ctypes.c_void_p]
    _LIB.dkpas_graph_destroy.restype = None
    _LIB.dkpas_engine_shutdown.restype = None
    if hasattr(_LIB, "dkpas_graph_test_is_live"):
        _LIB.dkpas_graph_test_is_live.argtypes = [ctypes.c_void_p]
        _LIB.dkpas_graph_test_is_live.restype = ctypes.c_int
    _LIB.dkpas_test_graphs_live.restype = ctypes.c_uint64
    # D6 (AS8R-06): capture facts
    _LIB.dkpas_engine_get_capture_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64),
                                                   ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64),
                                                   ctypes.POINTER(ctypes.c_uint16)]
    _LIB.dkpas_engine_get_capture_info.restype = ctypes.c_int
    # D4 (AS8R-04): live parameters
    _LIB.dkpas_engine_set_param.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_float,
                                            ctypes.POINTER(ctypes.c_uint64)]
    _LIB.dkpas_engine_set_param.restype = ctypes.c_int
    _LIB.dkpas_engine_get_param_ack.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64),
                                                ctypes.POINTER(ctypes.c_uint64)]
    _LIB.dkpas_engine_get_param_ack.restype = ctypes.c_int
    _LIB.dkpas_graph_set_param.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_float]
    _LIB.dkpas_graph_set_param.restype = ctypes.c_int
    _LIB.dkpas_render_wav.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32]
    _LIB.dkpas_render_wav.restype = ctypes.c_int
    _LIB.dkpas_null_backend_run.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]
    _LIB.dkpas_null_backend_run.restype = ctypes.c_int
    class _Metrics(ctypes.Structure):
        _fields_ = [("blocks", ctypes.c_uint64), ("alloc_count", ctypes.c_uint64),
            ("free_count", ctypes.c_uint64), ("lock_count", ctypes.c_uint64),
            ("violation_detected", ctypes.c_int), ("p50_us", ctypes.c_double),
            ("p95_us", ctypes.c_double), ("p99_us", ctypes.c_double), ("max_us", ctypes.c_double),
            ("deadline_misses", ctypes.c_uint64), ("frames_in", ctypes.c_uint64),
            ("frames_out", ctypes.c_uint64), ("callbacks", ctypes.c_uint64), ("generation", ctypes.c_uint64)]
    _LIB.dkpas_engine_get_rt_metrics.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Metrics)]
    _LIB.dkpas_engine_get_rt_metrics.restype = ctypes.c_int

    class _MidiEvent(ctypes.Structure):   # dkpas_midi_event_t
        _fields_ = [("sample_offset", ctypes.c_uint64), ("kind", ctypes.c_uint8), ("channel", ctypes.c_uint8),
                    ("data1", ctypes.c_uint8), ("data2", ctypes.c_uint8)]

    class _Loudness(ctypes.Structure):    # dkpas_loudness_t
        _fields_ = [("momentary", ctypes.c_double), ("short_term", ctypes.c_double), ("integrated", ctypes.c_double),
                    ("lra", ctypes.c_double), ("max_momentary", ctypes.c_double), ("max_short_term", ctypes.c_double),
                    ("true_peak_dbtp", ctypes.c_double), ("sample_peak_dbfs", ctypes.c_double),
                    ("seconds", ctypes.c_double), ("gating_blocks", ctypes.c_uint64), ("running", ctypes.c_int32)]

    class _LiveEvent(ctypes.Structure):   # dkpas_live_event_t
        _fields_ = [("kind", ctypes.c_uint32), ("slot", ctypes.c_int32), ("sample", ctypes.c_int64),
                    ("beat", ctypes.c_double), ("track", ctypes.c_uint64), ("seq", ctypes.c_uint64),
                    ("fade", ctypes.c_uint32), ("midi", ctypes.c_uint8 * 4)]

    def _sig(name, args, ret=ctypes.c_int):
        fn = getattr(_LIB, name)
        fn.argtypes = args
        fn.restype = ret

    _P, _S, _U8, _U32, _U64, _I64, _F = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint8, ctypes.c_uint32,
                                         ctypes.c_uint64, ctypes.c_int64, ctypes.c_float)
    _PU8, _PU32, _PU64, _PI64, _PF = (ctypes.POINTER(_U8), ctypes.POINTER(_U32), ctypes.POINTER(_U64),
                                      ctypes.POINTER(_I64), ctypes.POINTER(_F))
    # R1-ENG (graph v3): assets, generic nodes, clips, samples, automation, tempo, latency
    _sig("dkpas_asset_create", [_PF, _U32, _U64, _U32, _PU64])
    _sig("dkpas_asset_release", [_U64])
    _sig("dkpas_asset_info", [_U64, _PU32, _PU64, _PU32])
    _sig("dkpas_test_assets_alive", [], _U64)
    _sig("dkpas_graph_add_node", [_P, _S, _S, _S, _S])
    _sig("dkpas_graph_set_sidechain", [_P, _S, _S])
    _sig("dkpas_graph_add_aux_out", [_P, _S, _S])
    _sig("dkpas_graph_node_param", [_P, _S, _U32, _F])
    _sig("dkpas_graph_add_clip", [_P, _S, _U64, _I64, _U64, _U64, _F, _F, _U64, _U64, ctypes.c_int])
    _sig("dkpas_graph_set_sample", [_P, _S, _U32, _U64, _U8, _U8, _U8, _U8, _U8])
    _sig("dkpas_graph_add_automation", [_P, _S, _U32, _U32, _PI64, _PF, _PU8])
    _sig("dkpas_graph_set_tempo", [_P, _U32, _PI64, ctypes.POINTER(ctypes.c_double), _PU8, _PU8])
    _sig("dkpas_graph_add_midi64", [_P, _S, _PI64, _PU8, _PU8, _PU8, _PU8, _U32])
    _sig("dkpas_graph_get_latency", [_P, _PU32])
    _sig("dkpas_graph_node_info", [_P, _S, _PU32, _PU32, _PU32, _PU32])
    _sig("dkpas_graph_error", [_P], ctypes.c_char_p)
    _sig("dkpas_engine_set_node_param", [_P, _S, _U32, _F, _PU64])
    _sig("dkpas_engine_touch", [_P, _S, _U32, ctypes.c_int, _PU64])
    _sig("dkpas_engine_set_loop", [_P, _I64, _I64, ctypes.c_int])
    _sig("dkpas_engine_get_loop_wraps", [_P, _PU64])
    _sig("dkpas_engine_set_playing", [_P, ctypes.c_int])
    _sig("dkpas_engine_set_midi_target", [_P, _S])
    _sig("dkpas_engine_send_midi", [_P, _S, ctypes.POINTER(_MidiEvent), _U32])
    _sig("dkpas_engine_get_midi_dropped", [_P, _PU64])
    _sig("dkpas_engine_get_node_meter", [_P, _S, _PF])
    _sig("dkpas_engine_get_latency", [_P, _PU32])
    _sig("dkpas_engine_read_scope", [_P, _S, _PF, _U32, _PU32])
    # R1-D: out-of-process plugins
    _sig("dkpas_graph_plugin_attach", [_P, _S, _S])
    _sig("dkpas_graph_plugin_map_param", [_P, _S, _U32, _U32, ctypes.c_double, ctypes.c_double])
    _sig("dkpas_engine_get_plugin_stats", [_P, _S, _PU64, _PU64])
    # R1-E: Live session
    _D, _PD = ctypes.c_double, ctypes.POINTER(ctypes.c_double)
    _sig("dkpas_graph_live_track", [_P, _S, _S, _S, _S])
    _sig("dkpas_graph_live_audio_slot", [_P, _S, _U32, _U64, _U64, _U64, _U64, _U64, _U64, ctypes.c_int, _F, _F,
                                         _U64, _U64, ctypes.c_int])
    _sig("dkpas_graph_live_midi_slot", [_P, _S, _U32, _U32, _PD, _PU8, _PU8, _PU8, _PU8, _D, _D, _D, _D,
                                        ctypes.c_int])
    _sig("dkpas_graph_live_follow", [_P, _S, _U32, _D, _U32])
    _sig("dkpas_graph_live_scene", [_P, _U32, _D])
    _sig("dkpas_graph_set_ppq", [_P, _U32])
    _sig("dkpas_engine_get_loudness", [_P, _S, ctypes.POINTER(_Loudness)])
    _sig("dkpas_engine_loudness_control", [_P, _S, ctypes.c_int])
    _sig("dkpas_engine_live_command", [_P, _U32, _S, ctypes.c_int32, _D, _U32, _D, _PU64])
    _sig("dkpas_engine_live_events", [_P, ctypes.POINTER(_LiveEvent), _U32, _PU32])
    _sig("dkpas_engine_live_reset", [_P])
    _sig("dkpas_engine_live_capture_midi", [_P, ctypes.c_int])
    _sig("dkpas_engine_live_stats", [_P, _PU64, _PU64])

# MIDI kinds of the C ABI (dkpas/engine.h, dkpas/midi.h)
MIDI_NOTE_OFF, MIDI_NOTE_ON, MIDI_CC, MIDI_PITCH_BEND, MIDI_PROGRAM, MIDI_CHANNEL_PRESSURE, MIDI_POLY_PRESSURE = range(7)


class AssetCache:
    """Native audio assets keyed by the caller (asset id + content hash): a graph rebuild references the same
    immutable native buffer instead of copying audio again. Graphs keep their own references, so releasing the
    cache never frees audio that a running graph still plays."""

    def __init__(self):
        if _LIB is None:
            raise RuntimeError("native lib not loaded")
        self._handles: Dict[str, int] = {}

    def get(self, key: str, samples: np.ndarray, sample_rate: int) -> int:
        h = self._handles.get(key)
        if h is not None:
            return h
        buf = np.ascontiguousarray(samples, dtype=np.float32)
        if buf.ndim == 1:
            buf = buf[None, :]
        ch, frames = int(buf.shape[0]), int(buf.shape[1])
        out = ctypes.c_uint64(0)
        _check("asset_create", _LIB.dkpas_asset_create(buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), ch,
                                                       frames, int(sample_rate), ctypes.byref(out)))
        self._handles[key] = int(out.value)
        return int(out.value)

    def keys(self):
        return set(self._handles)

    def release(self, key: str) -> None:
        h = self._handles.pop(key, None)
        if h is not None:
            _LIB.dkpas_asset_release(h)

    def clear(self) -> None:
        for k in list(self._handles):
            self.release(k)

    def __del__(self):
        try:
            if _LIB is not None:
                self.clear()
        except Exception:
            pass


def assets_alive() -> int:
    return int(_LIB.dkpas_test_assets_alive()) if _LIB is not None else 0


def is_available() -> bool:
    return _LIB is not None


def node_key(node_id: str) -> int:
    """FNV-1a 64 of an id, as the engine keys nodes and Live tracks (dkpas::node_key)."""
    h = 1469598103934665603
    for ch in node_id.encode("utf-8"):
        h ^= ch
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def api_version() -> int:
    if _LIB is None: return 0
    return _LIB.dkpas_api_version()


def _init_device_lib():
    """Bind the native device ABI (dkpas/device.h) from the SAME shared library.
    Returns a small namespace object with the device functions, or None if the
    device symbols are not present (core-only build). AS6R-05/06."""
    if _LIB is None: return None
    class _Dev:
        pass
    d = _Dev()
    try:
        for name, args, ret in [
            ("dkpas_device_open", [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int], ctypes.c_void_p),
            ("dkpas_device_start", [ctypes.c_void_p], ctypes.c_int),
            ("dkpas_device_stop", [ctypes.c_void_p], ctypes.c_int),
            ("dkpas_device_close", [ctypes.c_void_p], None),
            ("dkpas_device_get_backend", [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_int),
            ("dkpas_device_get_xruns", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64)], ctypes.c_int),
            ("dkpas_device_get_state", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)], ctypes.c_int),
            ("dkpas_device_enumerate", [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int),
            ("dkpas_device_info_size", [], ctypes.c_uint32),
        ]:
            f = getattr(_LIB, name, None)
            if f is None: return None
            f.argtypes = args; f.restype = ret
            setattr(d, name, f)
        if d.dkpas_device_info_size() != ctypes.sizeof(_DeviceInfo):
            return None                       # ABI mismatch: refuse rather than misread the struct
        return d
    except Exception:
        return None


class _DeviceInfo(ctypes.Structure):
    """Mirror of dkpas_device_info_t (device.h, D3 layout; size checked against the library)."""
    _fields_ = [("id", ctypes.c_char * 128), ("name", ctypes.c_char * 256), ("is_input", ctypes.c_int),
                ("is_output", ctypes.c_int), ("min_channels", ctypes.c_uint32), ("max_channels", ctypes.c_uint32),
                ("min_sr", ctypes.c_uint32), ("max_sr", ctypes.c_uint32), ("is_default", ctypes.c_int),
                ("backend", ctypes.c_char * 32)]


def list_devices(cap: int = 64) -> List[dict]:
    """Physical audio devices (D3). Raises NativeError when the device layer is unavailable (core-only build or
    ABI mismatch) — an empty list means "no device on this machine", never "unknown"."""
    dev = _init_device_lib()
    if dev is None:
        raise NativeError("device_enumerate (device layer unavailable)", -3)
    arr = (_DeviceInfo * cap)()
    n = ctypes.c_uint32(0)
    rc = int(dev.dkpas_device_enumerate(ctypes.cast(arr, ctypes.c_void_p), cap, ctypes.byref(n)))
    if rc != DKPAS_OK:
        raise NativeError("device_enumerate", rc)
    out = []
    for i in range(n.value):
        x = arr[i]
        out.append({"id": x.id.decode("utf-8", "replace"), "name": x.name.decode("utf-8", "replace"),
                    "input": bool(x.is_input), "output": bool(x.is_output), "default": bool(x.is_default),
                    "backend": x.backend.decode("ascii", "replace")})
    return out


class NativeGraph:
    """Builder over the native CompiledGraphV2.

    Ownership (AS8R-01, DKP OS): the wrapper owns the C handle until ``NativeEngine.set_graph`` returns OK —
    then ``_transfer()`` drops the handle and the engine alone frees the graph (reclaimer or shutdown). After
    that the wrapper never calls destroy/prepare/render on it. A graph that was not transferred (export,
    rejected, BUSY) is destroyed exactly once by ``destroy()`` or when the wrapper is garbage-collected."""

    def __init__(self, sample_rate: int = 48000, channels: int = 2):
        if _LIB is None: raise RuntimeError("native lib not loaded")
        self._g = _LIB.dkpas_graph_create(sample_rate, channels)
        if not self._g: raise NativeError("graph_create", -1)
        self.sr = sample_rate; self.ch = channels
        self.transferred = False

    def _h(self):
        if self._g is None:
            raise NativeError("graph (transferred or destroyed)", -7)
        return self._g

    def add_oscillator(self, node_id, freq, wave=0, out_bus="master"):
        _check("add_oscillator", _LIB.dkpas_graph_add_oscillator(self._h(), node_id.encode(), float(freq), int(wave),
                                                                 out_bus.encode()))
    def add_input(self, node_id, out_bus="master"):
        _check("add_input", _LIB.dkpas_graph_add_input(self._h(), node_id.encode(), out_bus.encode()))
    def add_gain(self, node_id, gain_db=0.0, pan=0.0, out_bus="master"):
        _check("add_gain", _LIB.dkpas_graph_add_gain(self._h(), node_id.encode(), float(gain_db), float(pan),
                                                     out_bus.encode()))
    def add_delay(self, node_id, delay_samples, out_bus="master"):
        _check("add_delay", _LIB.dkpas_graph_add_delay(self._h(), node_id.encode(), int(delay_samples),
                                                       out_bus.encode()))
    def add_latency_node(self, node_id, latency, out_bus="master"):
        _check("add_latency_node", _LIB.dkpas_graph_add_latency_node(self._h(), node_id.encode(), int(latency),
                                                                     out_bus.encode()))
    def add_midi_instrument(self, node_id, out_bus="master"):
        _check("add_midi_instrument", _LIB.dkpas_graph_add_midi_instrument(self._h(), node_id.encode(),
                                                                           out_bus.encode()))
    def set_in_bus(self, node_id, in_bus):
        _check("set_in_bus", _LIB.dkpas_graph_set_in_bus(self._h(), node_id.encode(), (in_bus or "").encode()))
    def add_audio_clip(self, node_id, data: np.ndarray, channels, frames, start, length, out_bus="master"):
        # the engine copies the samples into the graph's own pool (dkpas_graph_add_audio_clip): no Python
        # buffer has to outlive the call
        buf = np.ascontiguousarray(data, dtype=np.float32)
        _check("add_audio_clip", _LIB.dkpas_graph_add_audio_clip(
            self._h(), node_id.encode(), buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            int(channels), int(frames), int(start), int(length), out_bus.encode()))
    def add_midi(self, node_id, samples, kinds, chans, d1, d2):
        n = len(samples)
        sa = (ctypes.c_uint32 * n)(*samples)
        ka = (ctypes.c_uint8 * n)(*kinds)
        ca = (ctypes.c_uint8 * n)(*chans)
        d1a = (ctypes.c_uint8 * n)(*d1)
        d2a = (ctypes.c_uint8 * n)(*d2)
        _check("add_midi", _LIB.dkpas_graph_add_midi(self._h(), node_id.encode(), sa, ka, ca, d1a, d2a, n))
    def set_param(self, node_id, param, value):
        """Build-time parameter (before the graph is handed to the engine). D4."""
        _check("graph_set_param", _LIB.dkpas_graph_set_param(self._h(), node_id.encode(), int(param),
                                                              float(value)))
    # ---- graph v3 (R1-ENG) ----
    def _err(self, op, rc):
        if rc != DKPAS_OK:
            detail = ""
            try:
                detail = (_LIB.dkpas_graph_error(self._g) or b"").decode("utf-8", "replace") if self._g else ""
            except Exception:
                pass
            e = NativeError(op + (f" [{detail}]" if detail else ""), rc)
            raise e
    def add_node(self, node_id: str, node_type: str, in_bus: str = "", out_bus: str = "master"):
        self._err(f"add_node({node_id}, {node_type})", int(_LIB.dkpas_graph_add_node(
            self._h(), node_id.encode(), node_type.encode(), (in_bus or "").encode(), (out_bus or "master").encode())))
    def set_sidechain(self, node_id: str, sc_bus: str):
        self._err(f"set_sidechain({node_id})", int(_LIB.dkpas_graph_set_sidechain(self._h(), node_id.encode(),
                                                                                  (sc_bus or "").encode())))
    def add_aux_out(self, node_id: str, bus: str):
        self._err(f"add_aux_out({node_id})", int(_LIB.dkpas_graph_add_aux_out(self._h(), node_id.encode(), bus.encode())))
    def node_param(self, node_id: str, param: int, value: float):
        self._err(f"node_param({node_id}, {param}={value})", int(_LIB.dkpas_graph_node_param(
            self._h(), node_id.encode(), int(param), float(value))))
    def add_clip(self, node_id: str, asset: int, position: int, src_offset: int, length: int, gain: float = 1.0,
                 pan: float = 0.0, fade_in: int = 0, fade_out: int = 0, reverse: bool = False):
        self._err(f"add_clip({node_id})", int(_LIB.dkpas_graph_add_clip(
            self._h(), node_id.encode(), int(asset), int(position), int(src_offset), int(length), float(gain),
            float(pan), int(fade_in), int(fade_out), 1 if reverse else 0)))
    def set_sample(self, node_id: str, slot: int, asset: int, root: int = 60, lo_key: int = 0, hi_key: int = 127,
                   lo_vel: int = 0, hi_vel: int = 127):
        self._err(f"set_sample({node_id}, {slot})", int(_LIB.dkpas_graph_set_sample(
            self._h(), node_id.encode(), int(slot), int(asset), int(root), int(lo_key), int(hi_key), int(lo_vel),
            int(hi_vel))))
    def add_automation(self, node_id: str, param: int, positions, values, shapes=None):
        n = len(positions)
        pa = (ctypes.c_int64 * n)(*[int(p) for p in positions])
        va = (ctypes.c_float * n)(*[float(v) for v in values])
        sa = (ctypes.c_uint8 * n)(*[int(s) for s in shapes]) if shapes is not None else None
        self._err(f"add_automation({node_id}, {param})", int(_LIB.dkpas_graph_add_automation(
            self._h(), node_id.encode(), int(param), n, pa, va, sa)))
    def set_tempo(self, samples, bpm, num, den):
        n = len(samples)
        self._err("set_tempo", int(_LIB.dkpas_graph_set_tempo(
            self._h(), n, (ctypes.c_int64 * n)(*[int(s) for s in samples]),
            (ctypes.c_double * n)(*[float(b) for b in bpm]), (ctypes.c_uint8 * n)(*[int(x) for x in num]),
            (ctypes.c_uint8 * n)(*[int(x) for x in den]))))
    def add_midi64(self, node_id, samples, kinds, chans, d1, d2):
        n = len(samples)
        if n == 0:
            return
        arr = lambda t, xs: (t * n)(*[int(x) for x in xs])  # noqa: E731
        self._err(f"add_midi({node_id})", int(_LIB.dkpas_graph_add_midi64(
            self._h(), node_id.encode(), arr(ctypes.c_int64, samples), arr(ctypes.c_uint8, kinds),
            arr(ctypes.c_uint8, chans), arr(ctypes.c_uint8, d1), arr(ctypes.c_uint8, d2), n)))
    # ---- R1-E: Live session slots ----
    def live_track(self, track_id: str, audio_node: str = "", midi_node: str = "", gate_node: str = ""):
        self._err(f"live_track({track_id})", int(_LIB.dkpas_graph_live_track(
            self._h(), track_id.encode(), audio_node.encode(), midi_node.encode(), gate_node.encode())))
    def live_audio_slot(self, track_id: str, slot: int, asset: int, src: int, length: int, start: int = 0,
                        loop_start: int = 0, loop_end: int = 0, loop: bool = True, gain: float = 1.0,
                        pan: float = 0.0, fade_in: int = 0, fade_out: int = 0, reverse: bool = False):
        self._err(f"live_audio_slot({track_id}, {slot})", int(_LIB.dkpas_graph_live_audio_slot(
            self._h(), track_id.encode(), int(slot), int(asset), int(src), int(length), int(start), int(loop_start),
            int(loop_end), 1 if loop else 0, float(gain), float(pan), int(fade_in), int(fade_out),
            1 if reverse else 0)))
    def live_midi_slot(self, track_id: str, slot: int, beats, kinds, chans, d1, d2, length_beats: float,
                       start_beat: float = 0.0, loop_start: float = 0.0, loop_end: float = 0.0, loop: bool = True):
        n = len(beats)
        arr = lambda t, xs: (t * max(1, n))(*[int(x) for x in xs])  # noqa: E731
        self._err(f"live_midi_slot({track_id}, {slot})", int(_LIB.dkpas_graph_live_midi_slot(
            self._h(), track_id.encode(), int(slot), n, (ctypes.c_double * max(1, n))(*[float(b) for b in beats]),
            arr(ctypes.c_uint8, kinds), arr(ctypes.c_uint8, chans), arr(ctypes.c_uint8, d1), arr(ctypes.c_uint8, d2),
            float(length_beats), float(start_beat), float(loop_start), float(loop_end if loop else length_beats),
            1 if loop else 0)))
    def live_follow(self, track_id: str, slot: int, after_beats: float, action: int):
        self._err(f"live_follow({track_id}, {slot})", int(_LIB.dkpas_graph_live_follow(
            self._h(), track_id.encode(), int(slot), float(after_beats), int(action))))
    def set_ppq(self, ppq: int):
        self._err("set_ppq", int(_LIB.dkpas_graph_set_ppq(self._h(), int(ppq))))
    def live_scene(self, scene: int, bpm: float):
        self._err(f"live_scene({scene})", int(_LIB.dkpas_graph_live_scene(self._h(), int(scene), float(bpm))))
    def plugin_attach(self, node_id: str, shm_path: str):
        self._err(f"plugin_attach({node_id})", int(_LIB.dkpas_graph_plugin_attach(self._h(), node_id.encode(),
                                                                                  shm_path.encode())))
    def plugin_map_param(self, node_id: str, slot: int, plugin_param: int, lo: float, hi: float):
        self._err(f"plugin_map_param({node_id}, {slot})", int(_LIB.dkpas_graph_plugin_map_param(
            self._h(), node_id.encode(), int(slot), int(plugin_param), float(lo), float(hi))))
    def latency(self) -> int:
        """Total latency at the master bus (after prepare)."""
        v = ctypes.c_uint32(0)
        _check("graph_get_latency", _LIB.dkpas_graph_get_latency(self._h(), ctypes.byref(v)))
        return int(v.value)
    def node_info(self, node_id: str) -> Dict[str, int]:
        lat, pdc, inl, tail = ctypes.c_uint32(0), ctypes.c_uint32(0), ctypes.c_uint32(0), ctypes.c_uint32(0)
        _check("graph_node_info", _LIB.dkpas_graph_node_info(self._h(), node_id.encode(), ctypes.byref(lat),
                                                             ctypes.byref(pdc), ctypes.byref(inl), ctypes.byref(tail)))
        return {"latency": int(lat.value), "pdc": int(pdc.value), "in_latency": int(inl.value), "tail": int(tail.value)}
    def prepare(self):
        rc = int(_LIB.dkpas_graph_prepare(self._h()))
        self._err("graph_prepare", rc)
        return rc
    def render_wav(self, path, total_frames, block_size=256):
        return int(_LIB.dkpas_render_wav(self._h(), path.encode(), int(total_frames), int(block_size)))
    def _transfer(self):
        """The engine accepted the graph (set_graph == OK): the handle is no longer ours."""
        self._g = None
        self.transferred = True
    def destroy(self):
        """Free a graph that the engine did not take. No-op after transfer or a previous destroy."""
        if self._g is not None:
            _LIB.dkpas_graph_destroy(self._g)
            self._g = None
    def __del__(self):
        try:
            if _LIB is not None and getattr(self, "_g", None) is not None:
                _LIB.dkpas_graph_destroy(self._g)
                self._g = None
        except Exception:
            pass
    @property
    def handle(self): return self._h()


class NativeEngine:
    """The production native runtime. Transport Play/Stop drive this."""
    def __init__(self, sample_rate=48000, channels=2, block_size=256):
        if _LIB is None: raise RuntimeError("native lib not loaded")
        self.sr = sample_rate; self.ch = channels; self.bs = block_size
        self._e = _LIB.dkpas_engine_create(sample_rate, channels, block_size)
        if not self._e: raise RuntimeError("engine create failed")
        self._open = False; self._playing = False
        self._device = None  # C++ device handle (null driver) — drives the callback
        self.position = 0
        self.meter_l = -60.0; self.meter_r = -60.0
        self._out_buf = np.zeros(channels * block_size, dtype=np.float32)
        self._in_buf = np.zeros(channels * block_size, dtype=np.float32)
        self._captured = None
        self._dev_lib = _init_device_lib()  # device ABI (may be None if not linked)
        self._device_config = None  # AS7-02: the confirmed DeviceConfig (set by controller)

    def open(self):
        if not self._open: _LIB.dkpas_engine_open(self._e); self._open = True
    def set_graph(self, graph: NativeGraph):
        """Hand the graph to the engine. OK -> ownership transferred (graph._transfer()); BUSY -> returned,
        the caller still owns the graph and must destroy it; anything else -> NativeError (caller owns it)."""
        rc = int(_LIB.dkpas_engine_set_graph(self._live(), graph.handle))
        if rc == DKPAS_OK:
            graph._transfer()
            return rc
        if rc == DKPAS_ERR_BUSY:
            return rc
        raise NativeError("engine_set_graph", rc)
    def _live(self):
        if self._e is None:
            raise NativeError("engine (shut down)", -7)
        return self._e
    def start(self):
        # AS6R-06/6B: Play drives the engine from the C++ device callback (null
        # driver by default), NOT a Python transport loop. The sample clock,
        # meters, position and xruns all come from C++.
        self.open()
        if not self._playing:
            _check("engine_start", _LIB.dkpas_engine_start(self._live()))
            self._playing = True
            # DKP OS (AS8R-03): no hidden device here — the controller opens the device the user selected
            # (a test driver only by explicit choice). Without a device the engine is driven offline.
    def _open_device(self, device_id: str):
        """Explicit test driver (null/fakeA/fakeB) for low-level tests. DKP OS (D3): no Python paced loop when
        the device layer is missing — a typed error instead of a silent substitute transport."""
        if self._device is not None: return
        if self._dev_lib is None:
            raise NativeError("device_open (device layer unavailable)", -3)
        dev = self._dev_lib.dkpas_device_open(self._e, device_id.encode() if device_id else None, 0)
        if not dev: raise NativeError(f"device_open({device_id})", -4)
        rc = int(self._dev_lib.dkpas_device_start(dev))
        if rc != DKPAS_OK:
            self._dev_lib.dkpas_device_close(dev)
            raise NativeError(f"device_start({device_id})", rc)
        self._device = dev
    def stop(self):
        if self._playing:
            self._playing = False
            if self._device is not None and self._dev_lib is not None:
                self._dev_lib.dkpas_device_stop(self._device)
                self._dev_lib.dkpas_device_close(self._device); self._device = None
            else:
                _LIB.dkpas_engine_stop(self._e)
                if getattr(self, "_transport_stop", None): self._transport_stop.set()
                if getattr(self, "_transport_thread", None): self._transport_thread.join(timeout=2.0)
                self._transport_thread = None
            _LIB.dkpas_engine_stop(self._e)  # ensure state=STOPPED + quiescence barrier
    def set_param(self, node_id: str, param: int, value: float) -> Optional[int]:
        """Live parameter through the bounded RT queue (D4). Returns the sequence number, or None when the queue
        is full (BUSY — the caller keeps the value and retries); other failures raise NativeError."""
        seq = ctypes.c_uint64(0)
        rc = int(_LIB.dkpas_engine_set_param(self._live(), node_id.encode(), int(param), float(value),
                                             ctypes.byref(seq)))
        if rc == DKPAS_ERR_BUSY:
            return None
        _check("engine_set_param", rc)
        return int(seq.value)
    # ---- graph v3 live control (R1-ENG) ----
    def set_node_param(self, node_id: str, param: int, value: float) -> Optional[int]:
        """Live parameter of any node of the active graph (validated against its processor). Returns the sequence
        number, None when the queue is full (BUSY: retry); an unknown node/parameter or a structural parameter
        (needs a rebuild) raises NativeError."""
        seq = ctypes.c_uint64(0)
        rc = int(_LIB.dkpas_engine_set_node_param(self._live(), node_id.encode(), int(param), float(value),
                                                  ctypes.byref(seq)))
        if rc == DKPAS_ERR_BUSY:
            return None
        _check(f"engine_set_node_param({node_id}, {param})", rc)
        return int(seq.value)
    def touch(self, node_id: str, param: int, hold: bool) -> Optional[int]:
        """Automation touch/latch: hold=True — the manual value overrides the lane; False — back to the lane."""
        seq = ctypes.c_uint64(0)
        rc = int(_LIB.dkpas_engine_touch(self._live(), node_id.encode(), int(param), 1 if hold else 0,
                                         ctypes.byref(seq)))
        if rc == DKPAS_ERR_BUSY:
            return None
        _check("engine_touch", rc)
        return int(seq.value)
    def set_loop(self, start: int, end: int, enabled: bool = True):
        _check("engine_set_loop", _LIB.dkpas_engine_set_loop(self._live(), int(start), int(end), 1 if enabled else 0))
    def loop_wraps(self) -> int:
        v = ctypes.c_uint64(0)
        _check("engine_get_loop_wraps", _LIB.dkpas_engine_get_loop_wraps(self._live(), ctypes.byref(v)))
        return int(v.value)
    def set_playing(self, playing: bool):
        _check("engine_set_playing", _LIB.dkpas_engine_set_playing(self._live(), 1 if playing else 0))
    def set_midi_target(self, node_id: Optional[str]):
        _check("engine_set_midi_target", _LIB.dkpas_engine_set_midi_target(self._live(), (node_id or "").encode()))
    def send_midi(self, events, node_id: Optional[str] = None) -> bool:
        """Live MIDI [(kind, channel, data1, data2), ...] applied at the next block start. False if the queue is
        full (BUSY)."""
        n = len(events)
        if n == 0:
            return True
        arr = (_MidiEvent * n)()
        for i, (k, c, a, b) in enumerate(events):
            arr[i].sample_offset, arr[i].kind, arr[i].channel, arr[i].data1, arr[i].data2 = 0, k, c, a, b
        rc = int(_LIB.dkpas_engine_send_midi(self._live(), (node_id or "").encode(), arr, n))
        if rc == DKPAS_ERR_BUSY:
            return False
        _check("engine_send_midi", rc)
        return True
    def midi_dropped(self) -> int:
        v = ctypes.c_uint64(0)
        _LIB.dkpas_engine_get_midi_dropped(self._live(), ctypes.byref(v))
        return int(v.value)
    def node_meter(self, node_id: str) -> Optional[Tuple[float, float, float, float]]:
        """(peak L, peak R, rms L, rms R) of the node's last block, linear; None if the node has no meter."""
        out = (ctypes.c_float * 4)()
        rc = int(_LIB.dkpas_engine_get_node_meter(self._live(), node_id.encode(), out))
        if rc != DKPAS_OK:
            return None
        return float(out[0]), float(out[1]), float(out[2]), float(out[3])
    def latency(self) -> int:
        v = ctypes.c_uint32(0)
        rc = int(_LIB.dkpas_engine_get_latency(self._live(), ctypes.byref(v)))
        return int(v.value) if rc == DKPAS_OK else 0
    # ---- R1-E: Live session ----
    LIVE_OPS = {"launch": 1, "stop": 2, "scene": 3, "stop_all": 4, "back": 5, "panic": 6, "tempo": 7,
                "tempo_commit": 8, "cancel": 9, "reset": 10}
    LIVE_EVENTS = {1: "queued", 2: "started", 3: "stopped", 4: "back", 5: "tempo", 6: "cancelled", 7: "midi_in",
                   8: "failed", 9: "ended"}
    def live_command(self, op: str, track_id: Optional[str] = None, slot: int = -1, quant: float = 0.0,
                     legato: bool = False, bpm: float = 0.0) -> Optional[int]:
        """Queue a Live command (applied at the next block start, transition at the quantised sample). Returns the
        command sequence number, None if the queue is full (BUSY)."""
        seq = ctypes.c_uint64(0)
        rc = int(_LIB.dkpas_engine_live_command(self._live(), int(self.LIVE_OPS[op]), (track_id or "").encode(),
                                                int(slot), float(quant), 1 if legato else 0, float(bpm),
                                                ctypes.byref(seq)))
        if rc == DKPAS_ERR_BUSY:
            return None
        _check(f"engine_live_command({op})", rc)
        return int(seq.value)
    def live_events(self, max_events: int = 1024) -> List[Dict[str, Any]]:
        """Drain the Live event log: [{kind, track_key, slot, sample, beat, seq, fade, midi}] in order."""
        buf = (_LiveEvent * int(max_events))()
        got = ctypes.c_uint32(0)
        _check("engine_live_events", _LIB.dkpas_engine_live_events(self._live(), buf, int(max_events),
                                                                   ctypes.byref(got)))
        out = []
        for i in range(int(got.value)):
            e = buf[i]
            out.append({"kind": self.LIVE_EVENTS.get(int(e.kind), str(int(e.kind))), "track_key": int(e.track),
                        "slot": int(e.slot), "sample": int(e.sample), "beat": float(e.beat), "seq": int(e.seq),
                        "fade": int(e.fade), "midi": tuple(int(x) for x in e.midi)})
        return out
    def loudness(self, node_id: str = "m:loudness") -> Optional[Dict[str, Any]]:
        """Live EBU Mode meter of an fx.loudness node: LUFS / LU / dBTP; None (not -200) where there is no value yet."""
        v = _Loudness()
        rc = int(_LIB.dkpas_engine_get_loudness(self._live(), node_id.encode(), ctypes.byref(v)))
        if rc != DKPAS_OK:
            return None
        f = lambda x: None if x <= -199.0 else round(float(x), 3)  # noqa: E731
        return {"momentary": f(v.momentary), "short_term": f(v.short_term), "integrated": f(v.integrated),
                "lra": round(float(v.lra), 3), "max_momentary": f(v.max_momentary),
                "max_short_term": f(v.max_short_term), "true_peak_dbtp": f(v.true_peak_dbtp),
                "sample_peak_dbfs": f(v.sample_peak_dbfs), "seconds": round(float(v.seconds), 3),
                "gating_blocks": int(v.gating_blocks), "running": bool(v.running),
                "lra_stable": float(v.seconds) >= 60.0}
    def loudness_control(self, op: str, node_id: str = "m:loudness"):
        _check("engine_loudness_control", _LIB.dkpas_engine_loudness_control(
            self._live(), node_id.encode(), {"reset": 0, "pause": 1, "run": 2}[op]))
    def live_reset(self):
        _check("engine_live_reset", _LIB.dkpas_engine_live_reset(self._live()))
    def live_capture_midi(self, on: bool):
        _check("engine_live_capture_midi", _LIB.dkpas_engine_live_capture_midi(self._live(), 1 if on else 0))
    def live_stats(self) -> Tuple[int, int]:
        a, b = ctypes.c_uint64(0), ctypes.c_uint64(0)
        _check("engine_live_stats", _LIB.dkpas_engine_live_stats(self._live(), ctypes.byref(a), ctypes.byref(b)))
        return int(a.value), int(b.value)
    def plugin_stats(self, node_id: str) -> Optional[Tuple[int, int]]:
        """(chunks missed or dropped, chunks submitted) of a plugin node of the active graph."""
        miss, chunks = ctypes.c_uint64(0), ctypes.c_uint64(0)
        rc = int(_LIB.dkpas_engine_get_plugin_stats(self._live(), node_id.encode(), ctypes.byref(miss),
                                                    ctypes.byref(chunks)))
        return (int(miss.value), int(chunks.value)) if rc == DKPAS_OK else None
    def read_scope(self, node_id: str, n: int = 4096) -> np.ndarray:
        buf = np.zeros(int(n), dtype=np.float32)
        got = ctypes.c_uint32(0)
        rc = int(_LIB.dkpas_engine_read_scope(self._live(), node_id.encode(),
                                              buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), int(n),
                                              ctypes.byref(got)))
        if rc != DKPAS_OK:
            return np.zeros(0, dtype=np.float32)
        return buf[:int(got.value)].copy()
    def capture_info(self) -> Tuple[int, int, int, int]:
        """(start frame or -1, complete frames written, frames dropped on overflow, channels). D6."""
        sf, fw, fd, ch = ctypes.c_int64(-1), ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint16(0)
        _check("engine_get_capture_info", _LIB.dkpas_engine_get_capture_info(
            self._live(), ctypes.byref(sf), ctypes.byref(fw), ctypes.byref(fd), ctypes.byref(ch)))
        return int(sf.value), int(fw.value), int(fd.value), int(ch.value)
    def param_ack(self) -> Tuple[int, int]:
        """(last processed sequence number, messages that named no gain node of the active graph)."""
        applied, dropped = ctypes.c_uint64(0), ctypes.c_uint64(0)
        _LIB.dkpas_engine_get_param_ack(self._live(), ctypes.byref(applied), ctypes.byref(dropped))
        return int(applied.value), int(dropped.value)
    def seek(self, sample):
        rc = _LIB.dkpas_engine_seek(self._e, int(sample))
        if rc != 0 and rc != -6:  # BUSY is acceptable (deferred)
            raise RuntimeError(f"seek rc={rc}")
        self.position = int(sample)
    def set_synth_input(self, mode):
        _LIB.dkpas_engine_set_synth_input(self._e, int(mode))
    def process_block(self, n=None) -> np.ndarray:
        # AS6R-06: validate capacity + check rc. Only ONE producer: raise if a
        # device-driven transport is active (the C++ callback owns process then).
        n = n or self.bs
        if n <= 0 or n > self.bs:
            raise ValueError(f"process_block n={n} out of range [1,{self.bs}]")
        if self._playing and self._device is not None:
            raise RuntimeError("process_block while device transport is active (single producer)")
        rc = _LIB.dkpas_engine_process_offline(self._e,
            self._in_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            self._out_buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            int(n), 0, None)
        if rc != 0:
            raise RuntimeError(f"engine_process rc={rc}")
        self.position += n
        l = self._out_buf[0::self.ch]; r = self._out_buf[1::self.ch] if self.ch >= 2 else l
        rms_l = float(np.sqrt(np.mean(l.astype(np.float64)**2))) if len(l) else 0
        rms_r = float(np.sqrt(np.mean(r.astype(np.float64)**2))) if len(r) else 0
        self.meter_l = 20*np.log10(rms_l+1e-12); self.meter_r = 20*np.log10(rms_r+1e-12)
        self._captured = self._out_buf[:n*self.ch].copy()
        return self._captured
    def poll_meter(self):
        # AS6R-06/6B: C++-side meter + position for GUI polling during device Play.
        rms_l = ctypes.c_float(0.0); rms_r = ctypes.c_float(0.0); pos = ctypes.c_int64(0)
        _LIB.dkpas_engine_get_meter(self._e, ctypes.byref(rms_l), ctypes.byref(rms_r), ctypes.byref(pos))
        self.position = pos.value
        self.meter_l = 20*np.log10(float(rms_l.value)+1e-12)
        self.meter_r = 20*np.log10(float(rms_r.value)+1e-12)
        return self.meter_l, self.meter_r, self.position
    def _transport_loop(self):
        # Degraded fallback ONLY when the device ABI is not linked. Production
        # builds use the C++ device callback (start() -> _open_device).
        per_block = self.bs / self.sr
        next_t = time.perf_counter()
        while not getattr(self, "_transport_stop", None) or not self._transport_stop.is_set():
            if not self._playing: break
            try: self.process_block(self.bs)
            except RuntimeError: break
            next_t += per_block
            dt = next_t - time.perf_counter()
            if dt > 0: time.sleep(dt)
    def get_metrics(self):
        m = _Metrics()
        _LIB.dkpas_engine_get_rt_metrics(self._e, ctypes.byref(m))
        return {"blocks": m.blocks, "alloc_count": m.alloc_count, "free_count": m.free_count,
                "lock_count": m.lock_count, "violation_detected": m.violation_detected,
                "p50_us": m.p50_us, "p95_us": m.p95_us, "p99_us": m.p99_us, "max_us": m.max_us,
                "deadline_misses": m.deadline_misses, "frames_in": m.frames_in,
                "frames_out": m.frames_out, "callbacks": m.callbacks, "generation": m.generation}
    def capture_audio(self, n_blocks) -> np.ndarray:
        """Capture n_blocks of output (offline; not while device transport active)."""
        if self._playing and self._device is not None:
            raise RuntimeError("capture_audio while device transport active (single producer)")
        out = []
        for _ in range(n_blocks):
            out.append(self.process_block(self.bs).copy())
        return np.concatenate(out)
    def record_input(self, path: str, n_blocks: int, synth_mode: int = 1) -> int:
        """Record n_blocks of synthetic input to a WAV. synth_mode=1 generates a
        440Hz sine into the input buffer (the engine copies in->input_buf)."""
        import numpy as _np
        from .formats import write_audio, AudioData
        buf = _np.zeros((self.ch, n_blocks * self.bs), dtype=_np.float32)
        phase = 0.0
        for b in range(n_blocks):
            if synth_mode == 1:  # fill input with 440Hz sine
                for i in range(self.bs):
                    v = 0.5 * _np.sin(2 * _np.pi * 440.0 * phase / self.sr)
                    for c in range(self.ch):
                        self._in_buf[i * self.ch + c] = v
                    phase += 1.0
            self.process_block(self.bs)
            for c in range(self.ch):
                buf[c, b*self.bs:(b+1)*self.bs] = self._in_buf[c::self.ch][:self.bs]
        ad = AudioData(buf, self.sr, self.ch, buf.shape[1], format="WAV")
        write_audio(path, ad, bit_depth=24, format="WAV", overwrite=True)
        return buf.shape[1]
    # AS7-09/10 (7F): the PRODUCT capture path. Bridges the C++ streaming
    # capture (engine_start_capture -> SPSC ring -> writer -> atomic WAV) so the
    # GUI/host record flow uses the REAL C++ writer, not the Python synth loop
    # above (record_input is a low-level test/synth helper, kept for back-compat).
    # stop_capture_bridge returns the C++ rc (which now reflects I/O errors:
    # truncated/short writes make rc != 0, no atomic rename, old file kept).
    def start_capture_bridge(self, path: str) -> int:
        if _LIB is None: raise RuntimeError("native lib not loaded")
        return int(_LIB.dkpas_engine_start_capture(self._e, path.encode()))
    def stop_capture_bridge(self) -> Tuple[int, int, int]:
        if _LIB is None: raise RuntimeError("native lib not loaded")
        rc = int(_LIB.dkpas_engine_stop_capture(self._e))
        cap = ctypes.c_uint64(0); drop = ctypes.c_uint64(0)
        _LIB.dkpas_engine_get_capture_status(self._e, ctypes.byref(cap), ctypes.byref(drop))
        return rc, int(cap.value), int(drop.value)
    def get_capture_status(self) -> Tuple[int, int]:
        if _LIB is None: return 0, 0
        cap = ctypes.c_uint64(0); drop = ctypes.c_uint64(0)
        _LIB.dkpas_engine_get_capture_status(self._e, ctypes.byref(cap), ctypes.byref(drop))
        return int(cap.value), int(drop.value)
    def shutdown(self):
        """Idempotent: stop transport and device, then dkpas_engine_shutdown (which stops and detaches any
        device still bound, finalizes capture and frees every engine-owned graph exactly once)."""
        if self._e is None:
            return
        try:
            self.stop()
        finally:
            e, self._e = self._e, None
            _LIB.dkpas_engine_shutdown(e)


# --------------------------------------------------------------------------
# SessionCompiler: dkpas Session -> native graph snapshot
# --------------------------------------------------------------------------

from .application.session_compiler import CompileError  # noqa: E402  (single definition, re-exported)


def validate_for_compile(session) -> None:
    """Typed errors before compiling (D7; R1: routing, devices, automation are lowered — see session_compiler)."""
    from .application.session_compiler import validate
    validate(session)


def compile_session_to_native_graph(session, loader, block_size=256, assets=None, include_metronome=False,
                                    monitor_inputs=None, plugins=None, missing_plugins="error", stem_of=None,
                                    master_chain=True, loudness_meter=False) -> NativeGraph:
    """Session -> prepared native graph (R1-ENG, graph v3): tracks, clips, instruments, inserts, sends, returns,
    groups, sidechain, master chain, PDC, automation. See dkpas.application.session_compiler."""
    from .application.session_compiler import compile_session
    return compile_session(session, loader, assets=assets, block_size=block_size,
                           include_metronome=include_metronome, monitor_inputs=monitor_inputs, plugins=plugins,
                           missing_plugins=missing_plugins, stem_of=stem_of, master_chain=master_chain,
                           loudness_meter=loudness_meter)


PARAM_GAIN_LINEAR, PARAM_PAN, PARAM_PAN_LAW_ALWAYS = 0, 1, 2
MAX_GAIN_LINEAR = 16.0


def mix_params(session) -> dict:
    """{node id: {param id: value}} of every live parameter (R1). See session_compiler.mix_params."""
    from .application.session_compiler import mix_params as _mp
    return _mp(session)


def topology_key(session) -> str:
    """Hash of the graph structure without live parameters (R1). See session_compiler.topology_key."""
    from .application.session_compiler import topology_key as _tk
    return _tk(session)


__all__ = ["is_available", "api_version", "node_key", "NativeGraph", "NativeEngine", "AssetCache", "assets_alive",
           "compile_session_to_native_graph", "mix_params", "topology_key", "PARAM_GAIN_LINEAR", "PARAM_PAN",
           "CompileError", "validate_for_compile"]
