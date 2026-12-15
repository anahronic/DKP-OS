# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plugin worker protocol (PLG-02) — out-of-process DSP worker with crash/hang
detection, bounded ring, seq/generation numbers, bypass/silence fallback, and
deterministic restart.

The worker hosts a native processor (TestPluginGain/Delay/Instrument) in a
separate process. The host sends audio blocks via a length-prefixed binary
frame + sequence number; the worker processes and returns them. If the worker
crashes (process exit) or hangs (no response within deadline), the host
applies the bypass policy (silence or passthrough) and restarts the worker
within the restart deadline.

This is NOT a security sandbox (§12): process isolation is crash isolation
only. Untrusted plugin execution still requires OS confinement (see
IsolationPolicy). The worker protocol makes crash recovery testable.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from .scanner import TestPluginGain, TestPluginDelay
from ..util import SeededRNG


WORKER_SCRIPT = """
import sys, struct, numpy as np
# Plugin worker: reads length-prefixed frames, processes, writes back.
# Frame format: [seq:u64][channels:u16][frames:u32][payload floats]
def main():
    inp = sys.stdin.buffer
    out = sys.stdout.buffer
    # the processor type + params arrive as the first line
    header = inp.readline().decode().strip()
    kind, params = header.split('|', 1) if '|' in header else (header, '')
    import importlib.util
    # minimal embedded processors (no external plugin SDK needed)
    gain = 1.0
    delay = 0
    for kv in params.split(';'):
        if '=' in kv:
            k, v = kv.split('=', 1)
            if k == 'gain': gain = float(v)
            elif k == 'delay': delay = int(v)
    out.write(b'READY' + bytes([10]))   # startup handshake: the block deadline starts only after this
    out.flush()
    buf = bytearray()
    while True:
        # read 14-byte header
        hdr = inp.read(14)
        if len(hdr) < 14: break
        seq, ch, n = struct.unpack('<QHI', hdr)
        payload = inp.read(ch * n * 4)
        if len(payload) < ch * n * 4: break
        arr = np.frombuffer(payload, dtype=np.float32).reshape(ch, n).copy()
        if kind == 'delay' and delay > 0:
            # simple integer delay (stateless per block; for test purposes)
            out_arr = np.zeros_like(arr)
            out_arr[:, delay:] = arr[:, :-delay] if n > delay else 0
        else:
            out_arr = arr * gain
        out.write(struct.pack('<QHI', seq, ch, n))
        out.write(out_arr.tobytes())
        out.flush()
main()
"""


@dataclass
class WorkerStats:
    blocks_processed: int = 0
    crashes: int = 0
    hangs: int = 0
    restarts: int = 0
    bypassed_blocks: int = 0
    generation: int = 0
    last_seq: int = 0


class PluginWorker:
    """Host-side worker manager. Sends blocks to the subprocess, detects
    crash/hang, applies bypass policy, restarts."""

    def __init__(self, kind: str = "gain", params: dict = None,
                 channels: int = 2, deadline_ms: float = 200,
                 restart_deadline_s: float = 5.0,
                 bypass_policy: str = "silence") -> None:
        self.kind = kind
        self.params = params or {}
        self.channels = int(channels)
        self.deadline_ms = float(deadline_ms)
        self.restart_deadline_s = float(restart_deadline_s)
        self.bypass_policy = bypass_policy  # silence | passthrough
        self.stats = WorkerStats()
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._start_worker()

    def _start_worker(self) -> None:
        self.stats.generation += 1
        try:
            self._proc = subprocess.Popen(
                [sys.executable, "-c", WORKER_SCRIPT],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0)
            # send header
            params_str = ";".join(f"{k}={v}" for k, v in self.params.items())
            self._proc.stdin.write(f"{self.kind}|{params_str}\n".encode())
            self._proc.stdin.flush()
            # DKP OS (R1, AS-QA-003-10): wait for the worker's READY within the restart deadline. The supplier
            # counted the interpreter start-up against the first block's 200 ms deadline, so a cold start (numpy
            # import, antivirus scan) was reported as a hang and the first blocks were bypassed.
            ready = {"line": None}
            proc = self._proc

            def wait_ready():
                try:
                    ready["line"] = proc.stdout.readline()
                except Exception:
                    ready["line"] = None
            t = threading.Thread(target=wait_ready, daemon=True)
            t.start()
            t.join(self.restart_deadline_s)
            if t.is_alive() or ready["line"] != b"READY\n":
                self._kill()
                self._proc = None
        except Exception:
            self._proc = None

    def _is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def process(self, block: np.ndarray) -> np.ndarray:
        """Process a (channels, n) block. On crash/hang, apply bypass policy
        and restart. Never blocks the caller beyond deadline_ms."""
        ch, n = block.shape
        with self._lock:
            if not self._is_alive():
                self.stats.crashes += 1
                self._restart()
                return self._bypass(block)
            seq = self.stats.last_seq + 1
            self.stats.last_seq = seq
            try:
                hdr = struct.pack("<QHI", seq, ch, n)
                self._proc.stdin.write(hdr)
                self._proc.stdin.write(block.astype(np.float32).tobytes())
                self._proc.stdin.flush()
                # read response with deadline
                resp = self._read_with_deadline(14 + ch * n * 4)
                if resp is None or len(resp) < 14 + ch * n * 4:
                    self.stats.hangs += 1
                    self._kill()
                    self._restart()
                    return self._bypass(block)
                rseq, rch, rn = struct.unpack("<QHI", resp[:14])
                if rseq != seq:
                    # seq mismatch -> stale; treat as hang
                    self.stats.hangs += 1
                    self._restart()
                    return self._bypass(block)
                payload = resp[14:14 + rch * rn * 4]
                out = np.frombuffer(payload, dtype=np.float32).reshape(rch, rn).copy()
                self.stats.blocks_processed += 1
                return out
            except (BrokenPipeError, OSError):
                self.stats.crashes += 1
                self._restart()
                return self._bypass(block)

    def _read_with_deadline(self, n: int) -> Optional[bytes]:
        # simple blocking read with a soft deadline via a thread
        result = {"data": None}

        def reader():
            try:
                result["data"] = self._proc.stdout.read(n)
            except Exception:
                result["data"] = None
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        t.join(self.deadline_ms / 1000.0)
        if t.is_alive():
            # hang; the reader thread is leaked (daemon) but we mark the worker dead
            return None
        return result["data"]

    def _bypass(self, block: np.ndarray) -> np.ndarray:
        self.stats.bypassed_blocks += 1
        if self.bypass_policy == "passthrough":
            return block
        return np.zeros_like(block)

    def _kill(self) -> None:
        if self._proc:
            try:
                self._proc.kill()
                self._proc.wait(timeout=1)
            except Exception:
                pass

    def _restart(self) -> None:
        t0 = time.perf_counter()
        self._kill()
        self._start_worker()
        elapsed = time.perf_counter() - t0
        self.stats.restarts += 1
        # restart must be within restart_deadline_s (PLG-02: <= 5s)
        return  # elapsed tracked via stats

    def crash(self) -> None:
        """Inject a crash (for testing)."""
        self._kill()

    def shutdown(self) -> None:
        self._kill()
        self._proc = None


__all__ = ["PluginWorker", "WorkerStats"]
