# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tests/test_host_contract_module_boot.py — Gate 6F / AS6-10.
#
# Validates the DKP-AS module handler against the DKP-OS dkp-module-rpc/1
# loader. Inside the DKP-OS repository the test uses the live loader
# dkpreadeditor/core/module_boot.py (DKP-DEV-011: no stale copy that could
# drift); the bundled fixture copy is only a fallback for a standalone checkout.
# The test spawns module_boot.py with the AS worker (entry=worker:entry) and
# exercises: hello handshake, transport play->status reflection, real render
# file creation, AI denial, shutdown.
#
# The SandboxManager-driven run is covered by the DKP-OS integration tests
# (tests/test_audio_studio.py); this test runs the loader's protocol loop
# directly, which is the same code path SandboxManager drives.
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
_REPO_BOOT = ROOT.parent.parent / "dkpreadeditor" / "core" / "module_boot.py"
MODULE_BOOT = _REPO_BOOT if _REPO_BOOT.is_file() else HERE / "fixtures" / "module_boot.py"
HOST_ADAPTER = ROOT / "host_adapter"


def _spawn_module_boot(tmp_path):
    env = dict(os.environ)
    env["DKP_MODULE_ID"] = "dkp-as"
    env["DKP_MODULE_STATE"] = str(tmp_path)
    env["LD_LIBRARY_PATH"] = os.pathsep.join(
        [str(ROOT / "native" / "build"), env.get("LD_LIBRARY_PATH", "")])
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), env.get("PYTHONPATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    err = open(tmp_path / "module_boot.stderr.txt", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(MODULE_BOOT), str(HOST_ADAPTER), "worker:entry"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
        text=True, encoding="utf-8", env=env,
    )
    err.close()
    # A reader thread instead of select(): select() on pipes is POSIX-only
    # (WinError 10038 on Windows).
    proc._lines = queue.Queue()

    def pump():
        for line in proc.stdout:
            proc._lines.put(line)
        proc._lines.put("")

    threading.Thread(target=pump, daemon=True).start()
    return proc


def _send(proc, obj):
    proc.stdin.write(json.dumps(obj) + "\n"); proc.stdin.flush()


def _recv(proc, timeout=10):
    try:
        line = proc._lines.get(timeout=timeout)
    except queue.Empty:
        raise AssertionError("no response from module_boot (timeout)") from None
    assert line, "module_boot closed stdout"
    return json.loads(line)


def test_module_boot_hello_handshake(tmp_path):
    p = _spawn_module_boot(tmp_path)
    try:
        _send(p, {"id": 1, "method": "dkp.hello", "params": {"granted": ["read", "write"]}})
        r = _recv(p)
        assert r["id"] == 1
        assert "result" in r and "error" not in r
        assert r["result"]["protocol"] == "dkp-module-rpc/1"
        assert r["result"]["module"] == "dkp-as"
        cmds = {c["id"] for c in r["result"]["commands"]}
        assert "as.status" in cmds and "as.transport.play" in cmds
    finally:
        _send(p, {"id": 99, "method": "dkp.shutdown"}); _recv(p, timeout=5)
        p.wait(timeout=5)


def test_module_boot_play_reflected_in_status(tmp_path):
    p = _spawn_module_boot(tmp_path)
    try:
        _send(p, {"id": 1, "method": "dkp.hello", "params": {"granted": ["read", "write"]}}); _recv(p)
        _send(p, {"id": 2, "method": "as.transport.play", "params": {}})
        r2 = _recv(p); assert r2["result"]["state"] == "playing"
        _send(p, {"id": 3, "method": "as.status", "params": {}})
        r3 = _recv(p); assert r3["result"]["state"] == "playing"  # reflects play
    finally:
        _send(p, {"id": 99, "method": "dkp.shutdown"}); _recv(p, timeout=5)
        p.wait(timeout=5)


def _make_minimal_project(tmp_path):
    """Build a real .dkpas project (audio track + sine asset + take + clip) so
    as.render has content to render from. AS7-16 (7H): render is of a LOADED
    project, not a 440 Hz demo."""
    import sys as _sys
    _sys.path.insert(0, str(ROOT))
    from dkpas.domain.model import (Session, Track, Clip, Take, Asset,
                                    TRACK_AUDIO, TRACK_MASTER, TempoMap,
                                    TempoEvent, TimeSignature, RenderSpec)
    from dkpas.formats import save_session, write_audio, AudioData
    import numpy as np, hashlib
    bundle = tmp_path / "proj.dkpas"
    bundle.mkdir()
    sr = 48000
    # 0.5 s sine at 440 Hz
    t = np.arange(sr // 2) / sr
    sig = 0.5 * np.sin(2 * np.pi * 440 * t)
    ad = AudioData(sig.reshape(1, -1), sr, 1, len(sig), format="WAV")
    asset_rel = "assets/sine/sine.wav"
    (bundle / "assets" / "sine").mkdir(parents=True)
    write_audio(str(bundle / asset_rel), ad, bit_depth=24, overwrite=True)
    raw = (bundle / asset_rel).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    sess = Session(id="host-proj", name="HostProj", sample_rate=sr,
                   tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]),
                   render_spec=RenderSpec(sample_rate=sr, channels=2, tail_seconds=1.0))
    sess.tracks = [Track(id="master", name="Master", kind=TRACK_MASTER),
                   Track(id="t1", name="Audio 1", kind=TRACK_AUDIO, gain_db=0.0)]
    asset = Asset(id="a1", kind="audio", name="sine.wav", rel_path=asset_rel,
                  sha256=sha, size_bytes=len(raw), sample_rate=sr, channels=1,
                  frames=len(sig), bit_depth=24)
    take = Take(id="tk1", asset_id="a1", start_frame=0, length_frames=len(sig))
    clip = Clip(id="c1", track_id="t1", start_tick=0, length_ticks=960,
                timebase="beat", kind="audio", take_id="tk1")
    sess.assets = [asset]; sess.takes = [take]; sess.clips = [clip]
    save_session(str(bundle), sess, overwrite=True)
    return str(bundle)


def test_module_boot_render_creates_real_file(tmp_path):
    p = _spawn_module_boot(tmp_path)
    try:
        _send(p, {"id": 1, "method": "dkp.hello", "params": {"granted": ["read", "write"]}}); _recv(p)
        # AS7-16 (7H): render is of a LOADED project. Open a real project first.
        proj = _make_minimal_project(tmp_path)
        _send(p, {"id": 2, "method": "as.project.open", "params": {"path": proj}})
        r_open = _recv(p)
        assert "result" in r_open, f"open failed: {r_open}"
        assert r_open["result"]["session_id"] == "host-proj"
        dest = tmp_path / "out.wav"
        _send(p, {"id": 3, "method": "as.render", "params": {"path": str(dest)}})
        r = _recv(p)
        assert "result" in r, f"render failed: {r}"
        assert dest.exists() and dest.stat().st_size > 0  # REAL file created
        # AS7-05 parity: frames come from the plan (clip end + tail), not a
        # hardcoded 2 s demo. 960 ticks @120bpm = 0.5 s body + 1 s tail = 1.5 s
        # -> ~72000 frames, NOT 2*48000.
        assert r["result"]["frames"] < int(2 * 48000), "host render still hardcoded"
        assert r["result"]["frames"] > 0
    finally:
        _send(p, {"id": 99, "method": "dkp.shutdown"}); _recv(p, timeout=5)
        p.wait(timeout=5)


def test_module_boot_ai_denied_without_grant(tmp_path):
    # No ai.generate in granted -> as.ai.preview must be permission_denied, not faked.
    p = _spawn_module_boot(tmp_path)
    try:
        _send(p, {"id": 1, "method": "dkp.hello", "params": {"granted": ["read", "write"]}}); _recv(p)
        _send(p, {"id": 2, "method": "as.ai.preview", "params": {"prompt": "normalize"}})
        r = _recv(p)
        assert "error" in r and "result" not in r
        assert r["error"]["code"] == "permission_denied"
    finally:
        _send(p, {"id": 99, "method": "dkp.shutdown"}); _recv(p, timeout=5)
        p.wait(timeout=5)


def test_module_boot_unknown_method_typed_error(tmp_path):
    p = _spawn_module_boot(tmp_path)
    try:
        _send(p, {"id": 1, "method": "dkp.hello", "params": {"granted": ["read"]}}); _recv(p)
        _send(p, {"id": 2, "method": "as.bogus", "params": {}})
        r = _recv(p)
        assert "error" in r and r["error"]["code"] in ("not_found", "failed")
    finally:
        _send(p, {"id": 99, "method": "dkp.shutdown"}); _recv(p, timeout=5)
        p.wait(timeout=5)
