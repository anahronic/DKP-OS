# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Физические испытания звука DKP OS (DKP-DEV-011-R1, этап B): длительная запись на настоящем звуковом устройстве
полным путём продукта — Audio Studio в песочнице isolated → служба audio.* DKP OS → брокер устройств → устройство.

Запуск только по запросу владельца/исполнителя (иначе тест пропускается как PLATFORM):
    DKP_PHYSICAL_AUDIO_MINUTES=30 DKP_PHYSICAL_AUDIO_PLAY=<id вывода> DKP_PHYSICAL_AUDIO_REC=<id входа или
    loopback:<id вывода>> pytest tests/test_audio_physical.py -s
``DKP_PHYSICAL_AUDIO_BLOCK`` — блок движка и период устройства (по умолчанию 256; 128 — опорное измерение AT-06:
процентили времени обратного вызова после прогрева 60 с, блоки дольше срока, недоборы брокера — в ``at06``).
Режимы входа:
* ``loopback:<вывод>`` — запись того, что играет выход устройства (WASAPI loopback, такт самого устройства): в
  проекте зациклен сигнал MLS длиной 65 535 кадров (L = s, R = −s), поэтому каждый период проверяется
  корреляцией — потерянный или повторённый кадр сдвигает фазу; синхронность каналов — R = −L;
* аналоговый вход (микрофон/линия) — содержимое неизвестно: проверяются число кадров против времени по часам,
  отсутствие сброшенных блоков и переполнений; записанный звук удаляется сразу после подсчёта (не хранится).
Результат — только метрики (JSON в docs/acceptance/evidence/physical_audio_*.json), без звука."""
import hashlib
import json
import os
import struct
import sys
import time
import wave

import numpy as np
import pytest

from tests.test_audio_studio import MID, _need_isolated

MINUTES = float(os.environ.get("DKP_PHYSICAL_AUDIO_MINUTES", "0") or 0)
PLAY = os.environ.get("DKP_PHYSICAL_AUDIO_PLAY", "")
REC = os.environ.get("DKP_PHYSICAL_AUDIO_REC", "")
BLOCK = int(os.environ.get("DKP_PHYSICAL_AUDIO_BLOCK", "256") or 256)    # AT-06 reference: 128 frames at 48 kHz
WARMUP_S = 60.0        # AT-06: metrics after warm-up
SR, PERIOD = 48000, 65535
LEVEL = 0.001          # -60 dBFS: barely audible should anything be connected to the output under test
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def mls(n_bits=16):
    """Maximal-length sequence (x^16 + x^14 + x^13 + x^11 + 1), values +-1, period 2^16 - 1."""
    reg = 0xACE1
    out = np.empty((1 << n_bits) - 1, np.float32)
    for i in range(len(out)):
        bit = ((reg >> 0) ^ (reg >> 2) ^ (reg >> 3) ^ (reg >> 5)) & 1
        reg = (reg >> 1) | (bit << 15)
        out[i] = 1.0 if reg & 1 else -1.0
    return out


def _project(dest, level=LEVEL):
    sys.path.insert(0, os.path.join(ROOT, "modules", "dkp-as"))
    from dkpas.domain.model import (Asset, Clip, RenderSpec, Session, Take, TempoEvent, TempoMap, TimeSignature,
                                    Track, TRACK_AUDIO, TRACK_MASTER)
    from dkpas.formats import AudioData, save_session, write_audio
    os.makedirs(os.path.join(dest, "assets", "t"), exist_ok=True)
    s = mls() * level
    sig = np.vstack([s, -s])
    wav = os.path.join(dest, "assets", "t", "mls.wav")
    write_audio(wav, AudioData(sig, SR, 2, sig.shape[1], format="WAV"), bit_depth=32, overwrite=True)
    raw = open(wav, "rb").read()
    sess = Session(id="phys", name="Physical", sample_rate=SR,
                   tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]),
                   render_spec=RenderSpec(sample_rate=SR, channels=2, tail_seconds=0.0))
    master = Track(id="master", name="M", kind=TRACK_MASTER)
    play = Track(id="play", name="MLS", kind=TRACK_AUDIO, gain_db=3.0103)          # +3 dB undoes the -3 dB pan law
    rec = Track(id="rec", name="Rec", kind=TRACK_AUDIO, record_armed=True, monitor_mode="off")
    sess.tracks = [master, play, rec]
    sess.assets = [Asset(id="mls", kind="audio", name="mls.wav", rel_path="assets/t/mls.wav",
                         sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw), sample_rate=SR, channels=2,
                         frames=PERIOD, bit_depth=32)]
    sess.takes = [Take(id="k", asset_id="mls", start_frame=0, length_frames=PERIOD)]
    sess.clips = [Clip(id="c", track_id="play", start_tick=0, length_ticks=PERIOD, timebase="sample", kind="audio",
                       take_id="k")]
    save_session(dest, sess, overwrite=True)
    return s


def _commit():
    import subprocess
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=20).stdout.strip()
    except Exception:
        return None


HDR = struct.Struct("<8s8I9Q2I")       # dkp_audio::Header up to state/stop


def _broker_counters(ring):
    with open(ring, "rb") as f:
        raw = f.read(HDR.size)
    v = HDR.unpack(raw)
    names = ("pb_write", "pb_read", "cap_write", "cap_read", "underruns", "overruns", "dropped_frames", "callbacks",
             "engine_beat")
    return dict(zip(names, v[9:18]), state=v[18])


def _read_pcm24(path, start=0, count=None):
    with wave.open(path, "rb") as w:
        n, ch, sw = w.getnframes(), w.getnchannels(), w.getsampwidth()
        w.setpos(start)
        raw = w.readframes(n - start if count is None else count)
    b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
    v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
    v = np.where(v >= 1 << 23, v - (1 << 24), v) / float(1 << 23)
    return n, v.reshape(-1, ch)


@pytest.mark.skipif(MINUTES <= 0 or not PLAY or not REC, reason="PLATFORM: physical audio test runs on request "
                                                                 "(DKP_PHYSICAL_AUDIO_MINUTES/PLAY/REC)")
def test_long_recording_on_a_real_device(main_window):
    import psutil
    from dkpreadeditor.core.commands import REGISTRY
    w = main_window
    _need_isolated(w)
    w.modules.discover()
    w.modules.enable(MID, ["audio.playback", "audio.record"])
    info = w.modules.activate(MID)
    assert info["state"] == "active", info
    handle = w.modules._handles[MID][1]
    loopback = REC.startswith("loopback:")
    report = {"level_dbfs": round(20 * np.log10(LEVEL), 1), "minutes": MINUTES, "playback": PLAY, "record": REC, "mode": "loopback" if loopback else "input",
              "sample_rate": SR, "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "commit": _commit()}
    try:
        dest = os.path.join(handle.state_dir, "phys.dkpas")
        ref = _project(dest)
        REGISTRY.execute("as.project.open", {"path": "phys.dkpas"})
        REGISTRY.execute("as.transport.loop", {"start": 0, "end": PERIOD, "enabled": True})
        sel = REGISTRY.execute("as.audio.select", {"device_id": f"{PLAY}+{REC}", "mode": 3, "name": "physical test",
                                                   "block": BLOCK})
        assert sel["block"] == BLOCK, sel
        report["block"] = BLOCK
        devs = {d["id"]: d["name"] for d in REGISTRY.execute("as.audio.devices")["physical"]}
        report["device_names"] = {"playback": devs.get(PLAY), "record": devs.get(REC.split("loopback:")[-1])}
        me = psutil.Process(os.getpid())
        module = next((c for c in me.children(recursive=True)
                       if any("module_boot" in a for a in (c.cmdline() or []))), None)
        procs = {"dkp_os": me, "module": module}
        report["module_process_found"] = module is not None
        t0 = time.perf_counter()
        rec = REGISTRY.execute("as.record.start")
        assert rec["state"] == "recording", rec
        stream = next(iter(handle.audio._streams.values()))
        broker, ring = stream[0], stream[1]
        procs["broker"] = psutil.Process(broker.pid)
        samples = []
        while time.perf_counter() - t0 < MINUTES * 60:
            time.sleep(10)
            row = {"t": round(time.perf_counter() - t0, 1)}
            for k, p in procs.items():
                if p is not None:
                    try:
                        row[k + "_rss_mb"] = round(p.memory_info().rss / 2 ** 20, 1)
                    except psutil.Error:
                        row[k + "_rss_mb"] = None
            row.update(_broker_counters(ring))
            m = REGISTRY.execute("as.engine.metrics")
            row.update({"eng_" + k: m.get(k) for k in ("p50_us", "p95_us", "p99_us", "max_us", "deadline_misses",
                                                        "callbacks", "alloc_count", "lock_count")})
            samples.append(row)
            assert broker.poll() is None, "the broker stopped during the recording"
        res = REGISTRY.execute("as.record.stop")
        elapsed = time.perf_counter() - t0
        last, first = samples[-1], samples[0]
        # device clock against the wall clock, measured on the broker counter between the first and the last
        # sample (device opening at start is not part of the recording)
        clock_ratio = (last["cap_write"] - first["cap_write"]) / (SR * (last["t"] - first["t"]))
        take = res["path"]
        n, _ = _read_pcm24(take, 0, 1)
        report.update({"elapsed_s": round(elapsed, 3), "frames": res["frames"], "file_frames": n,
                       "dropped_frames_engine": res["dropped"], "broker": {k: last[k] for k in
                       ("underruns", "overruns", "dropped_frames", "callbacks", "cap_write", "cap_read")},
                       "device_clock_ratio": round(clock_ratio, 6),
                       "frames_per_wall_second": round(res["frames"] / elapsed, 2)})
        # memory: growth between the first and the last 10 % of the run (bounded caches excluded: none here)
        k = max(1, len(samples) // 10)
        for key in ("dkp_os_rss_mb", "module_rss_mb", "broker_rss_mb"):
            vals = [s[key] for s in samples if s.get(key) is not None]
            if vals:
                report[key.replace("_rss_mb", "_rss_growth_pct")] = round(
                    100.0 * (np.mean(vals[-k:]) - np.mean(vals[:k])) / max(1e-9, np.mean(vals[:k])), 2)
                report[key.replace("_rss_mb", "_rss_max_mb")] = max(vals)
        if loopback:
            # continuity: every MLS period must sit at the same circular offset (a lost or duplicated frame
            # shifts every following period); channels: R = -L
            spec_ref = np.conj(np.fft.rfft(ref))
            offsets, bad_channel, silent = [], 0, 0
            # dropouts: the Windows mix path is not amplitude-transparent (resampling/effects of the endpoint), so a
            # gap is found as a collapse of the correlation with the aligned reference in 512-frame windows
            W = 512
            gaps, gap_at, coef_min = 0, [], 1.0
            pos = PERIOD                                            # skip the first period (start-up)
            while pos + PERIOD <= n:
                _, x = _read_pcm24(take, pos, PERIOD)
                if np.max(np.abs(x[:, 0])) < 0.1 * LEVEL:
                    silent += 1
                    offsets.append(None)
                else:
                    # circular cross-correlation of one period with the reference sequence
                    full = np.fft.irfft(np.fft.rfft(x[:, 0]) * spec_ref, PERIOD)
                    off = int(np.argmax(full))
                    offsets.append(off)
                    if np.max(np.abs(x[:, 0] + x[:, 1])) > 0.01 * LEVEL:      # R = -L within 1 % of the level
                        bad_channel += 1
                    k = (PERIOD // W) * W
                    a = x[:k, 0].reshape(-1, W)
                    r = np.roll(ref, off)[:k].reshape(-1, W)
                    coef = np.sum(a * r, axis=1) / np.sqrt(np.sum(a * a, axis=1) * np.sum(r * r, axis=1) + 1e-30)
                    base = float(np.median(coef))
                    bad = np.flatnonzero(coef < 0.5 * base)
                    coef_min = min(coef_min, float(np.min(coef)) / max(base, 1e-9))
                    if len(bad):
                        gaps += int(len(bad))
                        if len(gap_at) < 20:
                            gap_at.append({"t_s": round((pos + int(bad[0]) * W) / SR, 3), "windows": int(len(bad))})
                pos += PERIOD
            valid = [o for o in offsets if o is not None]
            jump_list = [{"t_s": round((k + 2) * PERIOD / SR, 1), "frames": int((b - a + PERIOD // 2) % PERIOD
                                                                                 - PERIOD // 2)}
                         for k, (a, b) in enumerate(zip(offsets, offsets[1:]))
                         if a is not None and b is not None and a != b]
            jumps = len(jump_list)
            report.update({"periods_checked": len(offsets), "periods_silent": silent, "phase_jumps": jumps,
                           "phase_jump_list": jump_list[:50], "dropout_windows": gaps, "dropouts": gap_at,
                           "window_coef_min_rel": round(coef_min, 4),
                           "distinct_offsets": len(set(valid)), "channel_mismatch_periods": bad_channel})
        else:
            _, x = _read_pcm24(take, 0, min(n, SR * 10))
            report["input_level_dbfs"] = round(20 * np.log10(max(1e-12, float(np.sqrt(np.mean(x ** 2))))), 1)
        # AT-06: callback time of the engine on this device after the warm-up — p50/p95/p99 of each 10 s window
        # (the engine keeps the recent callbacks), the overall maximum, blocks over their deadline after the warm-up
        warm = [r for r in samples if r["t"] >= WARMUP_S and r.get("eng_p99_us") is not None]
        if warm:
            deadline = 1e6 * BLOCK / SR
            base = warm[0]
            at06 = {"block": BLOCK, "deadline_us": round(deadline, 1), "limit_p99_us": round(0.7 * deadline, 1),
                    "windows": len(warm), "p50_us_max": max(r["eng_p50_us"] for r in warm),
                    "p95_us_max": max(r["eng_p95_us"] for r in warm), "p99_us_max": max(r["eng_p99_us"] for r in warm),
                    "max_us": max(r["eng_max_us"] for r in warm),
                    "deadline_misses_after_warmup": warm[-1]["eng_deadline_misses"] - base["eng_deadline_misses"],
                    "callbacks_after_warmup": warm[-1]["eng_callbacks"] - base["eng_callbacks"],
                    "rt_allocations": warm[-1]["eng_alloc_count"], "rt_locks": warm[-1]["eng_lock_count"],
                    "broker_underruns_after_warmup": last["underruns"] - next(
                        r for r in samples if r["t"] >= WARMUP_S)["underruns"]}
            at06["pass"] = bool(at06["p99_us_max"] <= at06["limit_p99_us"] and at06["deadline_misses_after_warmup"] == 0
                                and at06["broker_underruns_after_warmup"] == 0)
            report["at06"] = at06
        report["samples"] = samples[:: max(1, len(samples) // 60)]          # at most ~60 rows in the report
    finally:
        try:
            REGISTRY.execute("as.transport.stop")
        except Exception:
            pass
        if MID in w.modules._handles:
            w.modules.deactivate(MID)
        w.modules.disable(MID)
        rec_dir = os.path.join(handle.state_dir, "phys.dkpas", "assets", "rec")
        if os.path.isdir(rec_dir):
            for f in os.listdir(rec_dir):
                os.remove(os.path.join(rec_dir, f))                     # no recorded audio is kept
    out = os.path.join(ROOT, "docs", "acceptance", "evidence",
                       f"physical_audio_{report['mode']}_{int(MINUTES)}min"
                       f"{'' if BLOCK == 256 else f'_block{BLOCK}'}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False, indent=1))
    assert report["dropped_frames_engine"] == 0 and report["broker"]["dropped_frames"] == 0
    assert report["broker"]["overruns"] == 0
    assert abs(report["device_clock_ratio"] - 1.0) < 0.002              # device clock vs wall clock (+-0.2 %)
    assert report["frames"] <= elapsed * SR                              # never more frames than time allows
    assert report["file_frames"] == report["frames"]
    if loopback:
        assert report["phase_jumps"] == 0 and report["channel_mismatch_periods"] == 0 and report["periods_silent"] == 0
        assert report["dropout_windows"] == 0
