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
from typing import List, Optional, Tuple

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


def is_available() -> bool:
    return _LIB is not None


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
    def prepare(self):
        return _check("graph_prepare", _LIB.dkpas_graph_prepare(self._h()))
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

class CompileError(ValueError):
    """The session cannot be rendered faithfully (D7): ``code`` — invalid, missing_take, missing_asset,
    unsupported. Never "continue": a project with a missing part must not render plausible but wrong audio."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def validate_for_compile(session) -> None:
    """All references and every active feature the native compiler must lower, checked BEFORE compiling.
    Features it does not lower yet (routes/sends/groups/aux, master inserts) are refused with a typed error until
    the user removes or bypasses them — they are not silently dropped."""
    from .domain.model import TRACK_AUDIO, TRACK_AUX, TRACK_GROUP, TRACK_MASTER
    from .dsp.effects import EFFECT_REGISTRY
    import math
    lowered = {"FX-01", "TST-GAIN", "FX-07", "TST-DELAY"}
    for t in session.tracks:
        for d in t.devices:
            if d.enabled and d.device_type.startswith("native:"):
                fx = d.device_type.split(":", 1)[1]
                if fx not in EFFECT_REGISTRY:
                    raise CompileError("unsupported", f"unsupported active FX '{fx}' on track {t.id} device {d.id}; "
                                                      f"bypass it (enabled=False) or remove it before render")
                if fx not in lowered and t.kind != TRACK_MASTER:
                    raise CompileError("unsupported", f"FX '{fx}' registered but no native graph lowering yet; "
                                                      f"bypass it")
    tracks = {t.id: t for t in session.tracks}
    if len(tracks) != len(session.tracks):
        raise CompileError("invalid", "duplicate track id")
    takes = {t.id: t for t in session.takes}
    assets = {a.id: a for a in session.assets}
    for t in session.tracks:
        if not (math.isfinite(t.gain_db) and math.isfinite(t.pan)) or not -1.0 <= t.pan <= 1.0:
            raise CompileError("invalid", f"track {t.id}: gain/pan out of range")
    for c in session.clips:
        if c.track_id not in tracks:
            raise CompileError("invalid", f"clip {c.id} refers to a missing track {c.track_id}")
        tr = tracks[c.track_id]
        if tr.kind == TRACK_AUDIO:
            if not c.take_id or c.take_id not in takes:
                raise CompileError("missing_take", f"audio clip {c.id} has no take ({c.take_id!r})")
            if takes[c.take_id].asset_id not in assets:
                raise CompileError("missing_asset", f"take {c.take_id} refers to a missing asset "
                                                    f"{takes[c.take_id].asset_id}")
        if c.midi_asset_id is not None and c.midi_asset_id not in assets:
            raise CompileError("missing_asset", f"clip {c.id} refers to a missing MIDI asset {c.midi_asset_id}")
    active_routes = [r for r in getattr(session, "routes", []) if not r.muted]
    if active_routes:
        raise CompileError("unsupported", f"{len(active_routes)} route(s)/send(s) — routing is not lowered by the "
                                          f"native compiler yet; mute or remove them to render")
    for t in session.tracks:
        if t.kind in (TRACK_GROUP, TRACK_AUX) and any(c.track_id == t.id for c in session.clips):
            raise CompileError("unsupported", f"{t.kind} track {t.id} with clips is not lowered yet")
        if t.kind == TRACK_MASTER and any(d.enabled for d in t.devices):
            raise CompileError("unsupported", "inserts on the master track are not lowered by the native compiler "
                                              "yet; bypass them to render")


def compile_session_to_native_graph(session, loader, block_size=256) -> NativeGraph:
    """Convert a dkpas Session into a native NativeGraph snapshot.

    AS7-07 (7E): master gain is now applied (folded into each track's gain node
    — for a linear master gain this is exactly master_gain * mix, equivalent to a
    post-sum master fader). Mute/solo routing is honoured: a muted track, or a
    non-soloed track when another track is soloed, contributes NOTHING (its
    source + gain nodes are not added, so zero signal reaches master). Unknown
    FX IDs are a STRUCTURED error (raise), not a silent skip — DEV-007 §5:
    "unknown ID or unsupported active feature -> structured error, not continue".
    A user who wants to bypass an unsupported plugin must do so explicitly
    (DeviceState.enabled=False), which IS honoured here."""
    from .domain.model import TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER, TRACK_MIDI
    from .dsp.effects import EFFECT_REGISTRY
    from .instruments.native import INSTRUMENT_REGISTRY
    from .application.render_plan import clip_frame_span
    validate_for_compile(session)          # D7: typed errors before any node is built
    g = NativeGraph(session.sample_rate, getattr(session.render_spec, "channels", 2))
    tracks = [t for t in session.tracks if t.kind != TRACK_MASTER]
    master = session.master()
    master_gain_db = master.gain_db if master else 0.0
    # AS7-07: solo routing. If any non-master track is soloed, only soloed
    # tracks (and solo_safe tracks) contribute; the rest are suppressed.
    mix = mix_params(session)            # D4: mute/solo/gain/pan/master -> parameters of the tgain nodes
    g.mix_nodes = {}
    bus_counter = [0]
    def bus_for(track_id):
        bus_counter[0] += 1
        return f"bus_{track_id}"
    # each track: source -> inserts -> track bus -> master
    for tr in tracks:
        # D4: a muted / solo-suppressed track keeps its nodes (topology independent of the mix); its tgain is
        # 0 — exact silence — so un-muting is a parameter change, not a graph swap that resets voices and delays
        tbus = f"tbus_{tr.id}"
        prev_bus = None
        # clips -> source
        clips = session.clips_of(tr.id)
        if tr.kind == TRACK_AUDIO:
            for c in clips:
                take = next((t for t in session.takes if t.id == c.take_id), None)
                asset = next((a for a in session.assets if a.id == take.asset_id), None)
                ad = loader(asset)
                if ad is None:          # D7: an unreadable asset is an error, never a silent gap
                    raise CompileError("missing_asset", f"clip {c.id}: asset {asset.id} could not be decoded")
                # clip start/length in samples
                # D7: the clip's timebase decides (sample clips are positioned in frames). The supplier converted
                # every start through the tempo map, so a sample-timebase clip at 12 s landed at 300 s (silence).
                start_s, end_s = clip_frame_span(c, session)
                len_s = end_s - start_s
                cid = f"clip_{c.id}"
                g.add_audio_clip(cid, ad.samples, ad.channels, ad.frames, start_s, max(1, len_s), tbus)
            prev_bus = tbus
        elif tr.kind in (TRACK_INSTRUMENT, TRACK_MIDI):
            iid = f"inst_{tr.id}"
            g.add_midi_instrument(iid, tbus)
            # gather MIDI events from clips
            samples, kinds, chans, d1, d2 = [], [], [], [], []
            for c in clips:
                if c.midi_asset_id is None: continue     # an empty instrument clip (no notes yet)
                asset = next((a for a in session.assets if a.id == c.midi_asset_id), None)
                smf = loader(asset)
                if smf is None:
                    raise CompileError("missing_asset", f"clip {c.id}: MIDI asset {asset.id} could not be read")
                clip_start_s, _clip_end_s = clip_frame_span(c, session)
                tm, sr_ = session.tempo_map, session.sample_rate
                for mtrack in smf.tracks:
                    for ev in mtrack.events:
                        if c.timebase == "sample":
                            # events in ticks from the clip start, at the tempo of the clip position
                            t0 = tm.seconds_to_tick(clip_start_s / sr_) if hasattr(tm, "seconds_to_tick") else 0
                            ev_s = clip_start_s + int(round((tm.tick_to_seconds(t0 + ev.tick)
                                                             - tm.tick_to_seconds(t0)) * sr_))
                        else:
                            # beat clip: the event's song tick is clip start + event tick (tempo changes inside)
                            ev_s = int(round(tm.tick_to_seconds(c.start_tick + ev.tick) * sr_))
                        if ev.is_note_on():
                            samples.append(ev_s); kinds.append(0); chans.append(ev.channel)
                            d1.append(ev.data1); d2.append(ev.data2)
                        elif ev.is_note_off():
                            samples.append(ev_s); kinds.append(1); chans.append(ev.channel)
                            d1.append(ev.data1); d2.append(0)
            if samples:
                g.add_midi(iid, samples, kinds, chans, d1, d2)
            prev_bus = tbus
        # inserts chain on the track bus
        cur_bus = prev_bus
        next_bus = tbus
        for i, dev in enumerate(tr.devices):
            if not dev.enabled: continue
            if dev.device_type.startswith("native:"):
                fx_id = dev.device_type.split(":", 1)[1]
                # AS7-08 (7E): strict lowering. An unknown/unsupported FX that is
                # still enabled is a STRUCTURED error (DEV-007 §5: "not continue").
                # The user must bypass it (DeviceState.enabled=False) explicitly;
                # a silent skip would let a project render with missing processing
                # and call itself correct.
                if fx_id not in EFFECT_REGISTRY:
                    raise ValueError(
                        f"unsupported active FX '{fx_id}' on track {tr.id} device {dev.id}; "
                        f"bypass it (enabled=False) or remove it before render")
                fx = EFFECT_REGISTRY[fx_id](session.sample_rate, tr.input_channels)
                fx.set_params(dev.params)
                # native graph maps the registered FX to its graph node kind.
                if fx_id in ("FX-01", "TST-GAIN"):
                    nid = f"fx_{tr.id}_{i}"
                    out_bus = tbus if i == len(tr.devices)-1 else f"fx_{tr.id}_{i}_out"
                    g.add_gain(nid, dev.params.get("gain_db", 0.0), dev.params.get("pan", 0.0), out_bus)
                    if cur_bus: g.set_in_bus(nid, cur_bus)
                    cur_bus = out_bus
                elif fx_id in ("FX-07", "TST-DELAY"):
                    nid = f"fx_{tr.id}_{i}"
                    out_bus = tbus
                    g.add_delay(nid, int(dev.params.get("delay_samples", 256)), out_bus)
                    if cur_bus: g.set_in_bus(nid, cur_bus)
                    cur_bus = out_bus
                else:
                    # registered but not yet mapped to a native graph node kind:
                    # raise (do not silently drop the effect).
                    raise ValueError(
                        f"FX '{fx_id}' registered but no native graph lowering yet; bypass it")
        # track bus -> master. AS7-07: fold the master gain into each track's
        # gain node. For a linear master fader this is exactly master_gain * mix
        # (equivalent to a post-sum master gain), so the master track's gain_db
        # is now heard instead of dropped (v0.6.0 excluded the master track and
        # never applied its gain).
        gid = f"tgain_{tr.id}"
        if cur_bus or tr.kind in (TRACK_INSTRUMENT, TRACK_MIDI):
            lin, pan = mix[gid]
            g.add_gain(gid, 0.0, 0.0, "master")
            g.set_in_bus(gid, cur_bus if cur_bus else tbus)
            g.set_param(gid, PARAM_PAN_LAW_ALWAYS, 1.0)   # FIX-08 track fader law (as the reference engine)
            g.set_param(gid, PARAM_GAIN_LINEAR, lin)
            g.set_param(gid, PARAM_PAN, pan)
            g.mix_nodes[gid] = tr.id
    if not g.prepare() == 0:
        raise RuntimeError("native graph prepare failed")
    return g


PARAM_GAIN_LINEAR, PARAM_PAN, PARAM_PAN_LAW_ALWAYS = 0, 1, 2
MAX_GAIN_LINEAR = 16.0


def mix_params(session) -> dict:
    """{tgain node id: (linear gain, pan)} for every non-master track — the single source of truth for the mix
    (compiler and live updates). Muted or solo-suppressed -> 0.0 (exact silence); the master gain is folded into
    each track gain (linear: master * sum). D4 (AS8R-04)."""
    from .domain.model import TRACK_MASTER
    tracks = [t for t in session.tracks if t.kind != TRACK_MASTER]
    master = session.master()
    master_db = master.gain_db if master else 0.0
    any_solo = any(t.solo for t in tracks)
    out = {}
    for tr in tracks:
        suppressed = tr.muted or (any_solo and not tr.solo and not tr.solo_safe)
        lin = 0.0 if suppressed else min(MAX_GAIN_LINEAR, 10.0 ** ((tr.gain_db + master_db) / 20.0))
        out[f"tgain_{tr.id}"] = (float(lin), float(max(-1.0, min(1.0, tr.pan))))
    return out


def topology_key(session) -> str:
    """Hash of everything that defines the graph EXCEPT the mix parameters (gain, pan, mute, solo, master gain,
    revision). Equal keys -> a live parameter update suffices; different -> compile and swap a new graph."""
    import hashlib
    import json
    d = session.to_dict()
    d.pop("revision", None)
    for t in d.get("tracks", []):
        for k in ("gain_db", "pan", "muted", "solo", "solo_safe", "record_armed"):
            t.pop(k, None)
    # in-memory MIDI (piano-roll edits) is content of the graph too
    d["_in_memory"] = {a.id: hashlib.sha256(bytes(a._smf_bytes)).hexdigest()
                       for a in session.assets if getattr(a, "_smf_bytes", None) is not None}
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()


__all__ = ["is_available", "api_version", "NativeGraph", "NativeEngine",
           "compile_session_to_native_graph", "mix_params", "topology_key", "PARAM_GAIN_LINEAR", "PARAM_PAN",
           "CompileError", "validate_for_compile"]
