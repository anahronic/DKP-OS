# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit DKP-DEV-011-R1, finding 1 (critical): the trusted audio broker runs outside the sandbox and shares a
memory-mapped ring file with the sandboxed engine, which must be able to write it (playback ring, counters). A
module that rewrites the ring header — channels, capacity, every counter — must not make the broker read or write
outside its buffers. Here a script plays the module: it maps the ring file like the engine and keeps writing hostile
values into the header while the broker runs its paced test clock with playback and capture. Required: the broker
stays alive and keeps its clock, the header geometry it uses is its own (the capture still lands inside the ring
it created), and it stops normally when asked."""
import mmap
import os
import struct
import subprocess
import sys
import time

import pytest

from dkpreadeditor.core.audio_broker import broker_path

# dkp_audio_shm.h Header: magic[8], version, header_size, sample_rate, channels, period, capacity, flags, reserved0,
# then u64 pb_write, pb_read, cap_write, cap_read, underruns, overruns, dropped_frames, callbacks, engine_beat,
# u32 state, u32 stop
OFF_CH, OFF_CAP = 20, 28
OFF_PBW, OFF_PBR, OFF_CAPW, OFF_CAPR = 40, 48, 56, 64
OFF_CALLBACKS, OFF_STATE = 96, 112
HEADER_SIZE_OFF = 12


def _u32(m, off):
    return struct.unpack_from("<I", m, off)[0]


def _u64(m, off):
    return struct.unpack_from("<Q", m, off)[0]


@pytest.mark.skipif(broker_path() is None, reason="PLATFORM: dkp_audio_broker not built")
def test_a_module_rewriting_the_ring_header_cannot_corrupt_the_broker(tmp_path):
    ring = str(tmp_path / "t.ring")
    ch, cap, period = 2, 4096, 256
    p = subprocess.Popen([str(broker_path()), "--ring", ring, "--sr", "48000", "--ch", str(ch), "--period",
                          str(period), "--capacity", str(cap), "--play", "null", "--rec", "null", "--test-null"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert b'"ready":true' in p.stdout.readline()
        with open(ring, "r+b") as f:
            m = mmap.mmap(f.fileno(), 0)
            header = _u32(m, HEADER_SIZE_OFF)
            assert (_u32(m, OFF_CH), _u32(m, OFF_CAP), _u32(m, OFF_STATE)) == (ch, cap, 1)
            size = len(m)
            assert size == header + 2 * cap * ch * 4
            c0 = _u64(m, OFF_CALLBACKS)
            hostile = [(OFF_CH, "<I", 0x10000), (OFF_CAP, "<I", 0xFFFFFFFF), (OFF_CH, "<I", 0),
                       (OFF_CAP, "<I", 1), (OFF_PBW, "<Q", 2 ** 63), (OFF_PBR, "<Q", 2 ** 64 - 7),
                       (OFF_CAPW, "<Q", 2 ** 62 + 3), (OFF_CAPR, "<Q", 0)]
            t_end = time.monotonic() + 3.0
            i = 0
            while time.monotonic() < t_end:                  # keep rewriting while the broker's clock runs
                off, fmt, v = hostile[i % len(hostile)]
                struct.pack_into(fmt, m, off, v)
                i += 1
                if i % 50 == 0:
                    time.sleep(0.005)
            assert p.poll() is None, p.stderr.read()[-2000:]   # alive: no access outside its buffers
            c1 = _u64(m, OFF_CALLBACKS)
            assert c1 > c0 + 100                             # its clock kept running (≈ 560 callbacks in 3 s)
            # restore sane counters: the capture keeps landing inside the ring the broker created
            struct.pack_into("<I", m, OFF_CH, ch)
            struct.pack_into("<I", m, OFF_CAP, cap)
            for off in (OFF_PBW, OFF_PBR, OFF_CAPW, OFF_CAPR):
                struct.pack_into("<Q", m, off, 0)
            time.sleep(0.3)
            w = _u64(m, OFF_CAPW)
            assert 0 < w <= cap                              # the capture ring filled, bounded by its own capacity
            m.close()
        p.stdin.write(b"stop\n")
        p.stdin.flush()
        assert p.wait(10) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(10)
