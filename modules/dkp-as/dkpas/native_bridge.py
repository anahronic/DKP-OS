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
from typing import Optional, Tuple

import numpy as np

# locate the shared lib
_HERE = os.path.dirname(os.path.abspath(__file__))
_CANDIDATES = [
    os.path.join(_HERE, "..", "..", "native", "build", "libdkpas_engine.so.0.3.0"),
    os.path.join(_HERE, "..", "..", "native", "build", "libdkpas_engine.so"),
]
_LIB = None
for _p in _CANDIDATES:
    _p = os.path.abspath(_p)
    if os.path.exists(_p):
        _LIB = ctypes.CDLL(_p)
        break
if _LIB is None:
    # fall back to system LD_LIBRARY_PATH
    try:
        _LIB = ctypes.CDLL("libdkpas_engine.so")
    except OSError:
        _LIB = None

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
        ]:
            f = getattr(_LIB, name, None)
            if f is None: return None
            f.argtypes = args; f.restype = ret
            setattr(d, name, f)
        return d
    except Exception:
        return None


class NativeGraph:
    """Builder over the native CompiledGraphV2."""
    def __init__(self, sample_rate: int = 48000, channels: int = 2):
        if _LIB is None: raise RuntimeError("native lib not loaded")
        self._g = _LIB.dkpas_graph_create(sample_rate, channels)
        if not self._g: raise RuntimeError("graph create failed")
        self.sr = sample_rate; self.ch = channels
        self._clip_bufs = []  # keep refs to numpy clip data

    def add_oscillator(self, node_id, freq, wave=0, out_bus="master"):
        _LIB.dkpas_graph_add_oscillator(self._g, node_id.encode(), float(freq), int(wave), out_bus.encode())
    def add_input(self, node_id, out_bus="master"):
        _LIB.dkpas_graph_add_input(self._g, node_id.encode(), out_bus.encode())
    def add_gain(self, node_id, gain_db=0.0, pan=0.0, out_bus="master"):
        _LIB.dkpas_graph_add_gain(self._g, node_id.encode(), float(gain_db), float(pan), out_bus.encode())
    def add_delay(self, node_id, delay_samples, out_bus="master"):
        _LIB.dkpas_graph_add_delay(self._g, node_id.encode(), int(delay_samples), out_bus.encode())
    def add_latency_node(self, node_id, latency, out_bus="master"):
        _LIB.dkpas_graph_add_latency_node(self._g, node_id.encode(), int(latency), out_bus.encode())
    def add_midi_instrument(self, node_id, out_bus="master"):
        _LIB.dkpas_graph_add_midi_instrument(self._g, node_id.encode(), out_bus.encode())
    def set_in_bus(self, node_id, in_bus):
        _LIB.dkpas_graph_set_in_bus(self._g, node_id.encode(), (in_bus or "").encode())
    def add_audio_clip(self, node_id, data: np.ndarray, channels, frames, start, length, out_bus="master"):
        buf = np.ascontiguousarray(data, dtype=np.float32)
        self._clip_bufs.append(buf)
        _LIB.dkpas_graph_add_audio_clip(self._g, node_id.encode(),
            buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            int(channels), int(frames), int(start), int(length), out_bus.encode())
    def add_midi(self, node_id, samples, kinds, chans, d1, d2):
        n = len(samples)
        sa = (ctypes.c_uint32 * n)(*samples)
        ka = (ctypes.c_uint8 * n)(*kinds)
        ca = (ctypes.c_uint8 * n)(*chans)
        d1a = (ctypes.c_uint8 * n)(*d1)
        d2a = (ctypes.c_uint8 * n)(*d2)
        _LIB.dkpas_graph_add_midi(self._g, node_id.encode(), sa, ka, ca, d1a, d2a, n)
    def prepare(self):
        return _LIB.dkpas_graph_prepare(self._g)
    def render_wav(self, path, total_frames, block_size=256):
        return _LIB.dkpas_render_wav(self._g, path.encode(), int(total_frames), int(block_size))
    def destroy(self):
        # AS7-02: explicit ownership release. The engine does NOT take ownership
        # of a graph until set_graph returns DKPAS_OK; a graph built for offline
        # export or rejected by set_graph MUST be destroyed by the caller so
        # graph buffers (with guaranteed lifetime) are freed. DEV-007 §2.
        if self._g is not None:
            _LIB.dkpas_graph_destroy(self._g)
            self._g = None
    @property
    def handle(self): return self._g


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
        rc = _LIB.dkpas_engine_set_graph(self._e, graph.handle)
        if rc != 0:
            raise RuntimeError(f"set_graph failed rc={rc} (rate/ch mismatch or busy)")
        return rc
    def start(self):
        # AS6R-06/6B: Play drives the engine from the C++ device callback (null
        # driver by default), NOT a Python transport loop. The sample clock,
        # meters, position and xruns all come from C++.
        self.open()
        if not self._playing:
            rc = _LIB.dkpas_engine_start(self._e)
            if rc != 0: raise RuntimeError(f"engine_start rc={rc}")
            self._playing = True
            self._open_device("null")  # explicit null driver; selectable later
    def _open_device(self, device_id: str):
        if self._device is not None: return
        if self._dev_lib is None:  # no device ABI linked — fall back to a Python
            # paced loop ONLY as an explicit degraded mode (logged). Production
            # builds link the device ABI so this branch is not taken.
            self._transport_stop = threading.Event()
            self._transport_thread = threading.Thread(target=self._transport_loop, daemon=True)
            self._transport_thread.start(); return
        dev = self._dev_lib.dkpas_device_open(self._e, device_id.encode() if device_id else None, 0)
        if not dev: raise RuntimeError(f"device_open({device_id}) failed")
        self._dev_lib.dkpas_device_start(dev)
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
        self.stop()
        _LIB.dkpas_engine_shutdown(self._e)
        self._e = None


# --------------------------------------------------------------------------
# SessionCompiler: dkpas Session -> native graph snapshot
# --------------------------------------------------------------------------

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
    g = NativeGraph(session.sample_rate, getattr(session.render_spec, "channels", 2))
    tracks = [t for t in session.tracks if t.kind != TRACK_MASTER]
    master = session.master()
    master_gain_db = master.gain_db if master else 0.0
    # AS7-07: solo routing. If any non-master track is soloed, only soloed
    # tracks (and solo_safe tracks) contribute; the rest are suppressed.
    any_solo = any(t.solo for t in tracks)
    def _suppressed(tr):
        if tr.muted:
            return True
        if any_solo and not tr.solo and not tr.solo_safe:
            return True
        return False
    bus_counter = [0]
    def bus_for(track_id):
        bus_counter[0] += 1
        return f"bus_{track_id}"
    # each track: source -> inserts -> track bus -> master
    for tr in tracks:
        if _suppressed(tr):
            continue  # muted/solo-suppressed -> zero contribution (no nodes added)
        tbus = f"tbus_{tr.id}"
        prev_bus = None
        # clips -> source
        clips = session.clips_of(tr.id)
        if tr.kind == TRACK_AUDIO:
            for c in clips:
                take = next((t for t in session.takes if t.id == c.take_id), None)
                if not take: continue
                asset = next((a for a in session.assets if a.id == take.asset_id), None)
                if not asset: continue
                ad = loader(asset)
                if ad is None: continue
                # clip start/length in samples
                start_s = int(session.tempo_map.tick_to_seconds(c.start_tick) * session.sample_rate)
                len_s = int(session.tempo_map.tick_to_seconds(c.start_tick + c.length_ticks) * session.sample_rate) - start_s
                cid = f"clip_{c.id}"
                g.add_audio_clip(cid, ad.samples, ad.channels, ad.frames, start_s, max(1, len_s), tbus)
            prev_bus = tbus
        elif tr.kind in (TRACK_INSTRUMENT, TRACK_MIDI):
            iid = f"inst_{tr.id}"
            g.add_midi_instrument(iid, tbus)
            # gather MIDI events from clips
            samples, kinds, chans, d1, d2 = [], [], [], [], []
            for c in clips:
                if c.midi_asset_id is None: continue
                asset = next((a for a in session.assets if a.id == c.midi_asset_id), None)
                if not asset: continue
                smf = loader(asset)
                if smf is None: continue
                clip_start_s = int(session.tempo_map.tick_to_seconds(c.start_tick) * session.sample_rate)
                for mtrack in smf.tracks:
                    for ev in mtrack.events:
                        ev_s = clip_start_s + int(session.tempo_map.tick_to_seconds(ev.tick) * session.sample_rate)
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
        eff_gain = tr.gain_db + master_gain_db
        if cur_bus:
            gid = f"tgain_{tr.id}"
            g.add_gain(gid, eff_gain, tr.pan, "master")
            g.set_in_bus(gid, cur_bus)
        elif tr.kind in (TRACK_INSTRUMENT, TRACK_MIDI):
            # instrument directly to master via track gain
            gid = f"tgain_{tr.id}"
            g.add_gain(gid, eff_gain, tr.pan, "master")
            g.set_in_bus(gid, tbus)
    if not g.prepare() == 0:
        raise RuntimeError("native graph prepare failed")
    return g


__all__ = ["is_available", "api_version", "NativeGraph", "NativeEngine",
           "compile_session_to_native_graph"]
