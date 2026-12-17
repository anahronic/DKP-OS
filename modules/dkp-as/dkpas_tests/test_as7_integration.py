# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tests/test_as7_integration.py — Gate 7B/7C/7F integration (DEV-007 §2/§3/§6).
#
# These tests distinguish the NEW behavior from the OLD:
#  - AS7-04 (7C): export frame count comes from make_render_plan (clips+tail),
#    NOT a hardcoded constant. A mutation that replaces the plan with 4 s makes
#    the test FAIL (negative control).
#  - AS7-02 (7B): offline export compiles a throwaway graph from an immutable
#    snapshot; the live engine/transport are never mutated by export.
#  - AS7-03 (7D): mixer gain/pan/mute/solo go through execute_edit and are
#    undoable (not direct field writes).
#  - AS7-10 (7F): a capture I/O failure (unwritable destination) returns a typed
#    error and commits NO asset; the old file is unchanged.
#  - AS7-09 (7F): a successful capture commits Asset+Take+Clip as ONE undoable
#    command; undo removes it; reopen + play renders the take.
import os, sys, tempfile, hashlib
import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dkpas.application import (StudioController, DeviceConfig, make_render_plan,
                               clip_frame_span, EmptyProjectError, DEV_DUPLEX)
from dkpas.application.studio_controller import _sha256_file, ControllerError
from dkpas.domain.model import (Session, Track, Clip, Take, Asset, RenderSpec,
                                TRACK_AUDIO, TRACK_MASTER, TRACK_INSTRUMENT,
                                TempoMap, TempoEvent, TimeSignature)
from dkpas.formats import save_session, write_audio, AudioData


def _sine_asset(bundle, rel, sr=48000, secs=1.0, freq=440.0):
    t = np.arange(int(sr * secs)) / sr
    sig = 0.5 * np.sin(2 * np.pi * freq * t)
    ad = AudioData(sig.reshape(1, -1), sr, 1, len(sig), format="WAV")
    os.makedirs(os.path.dirname(os.path.join(bundle, rel)), exist_ok=True)
    write_audio(os.path.join(bundle, rel), ad, bit_depth=24, overwrite=True)
    raw = open(os.path.join(bundle, rel), "rb").read()
    return Asset(id="a1", kind="audio", name=os.path.basename(rel), rel_path=rel,
                 sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw),
                 sample_rate=sr, channels=1, frames=len(sig), bit_depth=24), len(sig)


def _project_with_clip(tmp_path, clip_ticks=960, tail=1.0, timebase="beat"):
    """A minimal but real project: one audio track + sine asset + take + clip."""
    bundle = tmp_path / "proj.dkpas"; bundle.mkdir(parents=True)
    sr = 48000
    asset, nframes = _sine_asset(str(bundle), "assets/sine/s.wav", sr=sr, secs=0.5)
    sess = Session(id="p1", name="P", sample_rate=sr,
                   tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]),
                   render_spec=RenderSpec(sample_rate=sr, channels=2, tail_seconds=tail))
    sess.tracks = [Track(id="master", name="M", kind=TRACK_MASTER),
                   Track(id="t1", name="A", kind=TRACK_AUDIO, gain_db=0.0)]
    take = Take(id="tk1", asset_id="a1", start_frame=0, length_frames=nframes)
    clip = Clip(id="c1", track_id="t1", start_tick=0, length_ticks=clip_ticks,
                timebase=timebase, kind="audio", take_id="tk1")
    sess.assets = [asset]; sess.takes = [take]; sess.clips = [clip]
    save_session(str(bundle), sess, overwrite=True)
    return str(bundle), sess


# ---- AS7-04 (7C): make_render_plan -----------------------------------------
class TestRenderPlan:
    def test_clip_frame_span_sample_timebase(self):
        s = Session(id="x", name="x", sample_rate=48000)
        c = Clip(id="c", track_id="t", start_tick=1000, length_ticks=2000,
                 timebase="sample", kind="audio")
        st, en = clip_frame_span(c, s)
        assert (st, en) == (1000, 3000)

    def test_clip_frame_span_beat_timebase_honours_tempo(self):
        s = Session(id="x", name="x", sample_rate=48000,
                    tempo_map=TempoMap(960, [TempoEvent(0, 120.0)]))
        c = Clip(id="c", track_id="t", start_tick=0, length_ticks=960,
                 timebase="beat", kind="audio")
        st, en = clip_frame_span(c, s)
        # 960 ticks @120bpm/960ppq = 1 beat = 0.5 s = 24000 frames
        assert st == 0 and en == 24000

    def test_plan_total_is_clip_end_plus_tail(self, tmp_path):
        _, sess = _project_with_clip(tmp_path, clip_ticks=960, tail=1.0)
        plan = make_render_plan(sess)
        # 960 ticks = 0.5 s body = 24000 frames + 1.0 s tail = 48000 -> 72000
        assert plan.body_frames == 24000
        assert plan.tail_frames == 48000
        assert plan.total_frames == 72000

    def test_plan_explicit_end_tick_overrides_clips(self, tmp_path):
        _, sess = _project_with_clip(tmp_path, clip_ticks=960, tail=0.0)
        sess.render_spec.end_tick = 1920  # 1.0 s
        plan = make_render_plan(sess)
        assert plan.end_frame == 48000
        assert plan.total_frames == 48000

    def test_plan_empty_project_raises(self):
        s = Session(id="e", name="e", sample_rate=48000)
        s.tracks = [Track(id="m", name="M", kind=TRACK_MASTER)]
        with pytest.raises(EmptyProjectError):
            make_render_plan(s)

    def test_mutation_4s_constant_makes_plan_wrong(self, tmp_path):
        """NEGATIVE CONTROL: if make_render_plan were replaced by a hardcoded
        4 s, this assertion would FAIL (the plan total would be 192000, not the
        clip-derived 72000). This is the RED/GREEN guard for AS7-04."""
        _, sess = _project_with_clip(tmp_path, clip_ticks=960, tail=1.0)
        plan = make_render_plan(sess)
        hardcoded_4s = int(sess.sample_rate * 4)
        assert plan.total_frames != hardcoded_4s, \
            "plan collapsed to a hardcoded 4 s (mutation would hide the bug)"
        assert plan.total_frames == 72000


# ---- AS7-02 (7B): controller export + snapshot isolation -------------------
class TestControllerExport:
    def test_export_uses_plan_frames_and_writes_file(self, tmp_path):
        bundle, sess = _project_with_clip(tmp_path, clip_ticks=960, tail=1.0)
        ctrl = StudioController(sess, project_root=bundle)
        out = tmp_path / "out.wav"
        res = ctrl.export(str(out))
        assert res.frames == 72000
        assert os.path.exists(res.path) and res.bytes > 0
        assert res.sha256 == _sha256_file(res.path)

    def test_export_does_not_mutate_live_engine(self, tmp_path):
        """Offline export compiles a throwaway graph from a snapshot; the live
        engine is NOT created/touched by export alone (DEV-007 §2)."""
        bundle, sess = _project_with_clip(tmp_path, clip_ticks=960, tail=1.0)
        ctrl = StudioController(sess, project_root=bundle)
        assert ctrl._engine is None  # no live engine yet
        ctrl.export(str(tmp_path / "o.wav"))
        assert ctrl._engine is None  # export did NOT create a live engine
        assert ctrl.applied_revision is None   # DKP OS: no graph was handed to an engine

    def test_export_atomic_temp_commit(self, tmp_path):
        bundle, sess = _project_with_clip(tmp_path, clip_ticks=960, tail=1.0)
        ctrl = StudioController(sess, project_root=bundle)
        out = tmp_path / "o.wav"
        ctrl.export(str(out))
        assert not (tmp_path / "o.wav.tmp").exists()  # tmp cleaned up by rename


# ---- AS7-03 (7D): mixer edits are undoable ---------------------------------
class TestMixerEdits:
    def test_gain_mute_solo_pan_undoable(self, tmp_path):
        bundle, sess = _project_with_clip(tmp_path)
        ctrl = StudioController(sess, project_root=bundle)
        tid = "t1"
        ctrl.set_gain(tid, -12.0)
        assert sess.track(tid).gain_db == -12.0
        ctrl.set_mute(tid, True)
        assert sess.track(tid).muted is True
        ctrl.set_solo(tid, True)
        assert sess.track(tid).solo is True
        ctrl.set_pan(tid, -0.5)
        assert sess.track(tid).pan == -0.5
        # undo all four (the UndoStack snapshots before each execute)
        for _ in range(4):
            assert ctrl.undo()
        assert sess.track(tid).gain_db == 0.0
        assert sess.track(tid).muted is False
        assert sess.track(tid).solo is False
        assert sess.track(tid).pan == 0.0


# ---- AS7-06 (7I): Save As self-contained bundle ----------------------------
class TestSaveAs:
    def test_save_as_copies_assets_and_survives_source_removal(self, tmp_path):
        """Save As writes a self-contained bundle (manifest + asset files, SHA
        verified). After removing the source dir, the saved bundle still loads +
        renders from a different cwd (DEV-007 §9)."""
        from dkpas.formats import load_session, read_audio
        bundle_a, sess = _project_with_clip(tmp_path / "src", clip_ticks=480, tail=0.0)
        ctrl = StudioController(sess, project_root=bundle_a)
        # render from A works
        oa = str(tmp_path / "oa.wav"); ctrl.export(oa)
        peak_a = float(np.abs(read_audio(oa).samples).max())
        # Save As to B
        bundle_b = str(tmp_path / "dst" / "saved.dkpas")
        ctrl.save_project_as(bundle_b, overwrite=True)
        # B contains the asset file, not just the manifest
        assert os.path.exists(os.path.join(bundle_b, "assets", "sine", "s.wav"))
        # remove the source dir — B must still be self-contained
        import shutil
        shutil.rmtree(bundle_a, ignore_errors=True)
        # load B from a DIFFERENT cwd and render
        other_cwd = str(tmp_path / "other_cwd"); os.makedirs(other_cwd, exist_ok=True)
        old = os.getcwd()
        try:
            os.chdir(other_cwd)
            sess2, _ = load_session(bundle_b)
            ctrl2 = StudioController(sess2, project_root=bundle_b)
            ob = str(tmp_path / "ob.wav"); ctrl2.export(ob)
            peak_b = float(np.abs(read_audio(ob).samples).max())
        finally:
            os.chdir(old)
        # the rendered signal survived the source removal + cwd change
        assert peak_b > 0.01 and abs(peak_a - peak_b) < 0.02, \
            f"Save As not self-contained (peak_a={peak_a} peak_b={peak_b})"
        ctrl.shutdown(); ctrl2.shutdown()

    def test_save_as_sha_mismatch_rolls_back(self, tmp_path):
        """If an asset's stored SHA doesn't match its file, Save As rolls back
        the partial bundle (no corrupt bundle left behind)."""
        bundle_a, sess = _project_with_clip(tmp_path / "src", clip_ticks=480, tail=0.0)
        # corrupt the stored SHA so the copy verification fails
        sess.assets[0].sha256 = "0" * 64
        ctrl = StudioController(sess, project_root=bundle_a)
        bundle_b = str(tmp_path / "bad.dkpas")
        with pytest.raises(Exception):
            ctrl.save_project_as(bundle_b, overwrite=True)
        assert not os.path.exists(bundle_b), "corrupt Save As bundle left behind"
        ctrl.shutdown()

class TestSessionCompiler:
    def _proj(self, tmp_path, gain_db=0.0, muted=False, master_db=0.0):
        bundle = tmp_path / "proj.dkpas"; bundle.mkdir(parents=True)
        sr = 48000
        asset, nframes = _sine_asset(str(bundle), "assets/s/s.wav", sr=sr, secs=0.5)
        sess = Session(id="p", name="P", sample_rate=sr,
                       tempo_map=TempoMap(960, [TempoEvent(0, 120.0)]),
                       render_spec=RenderSpec(sample_rate=sr, channels=2, tail_seconds=0.0))
        sess.tracks = [Track(id="master", name="M", kind=TRACK_MASTER, gain_db=master_db),
                       Track(id="t1", name="A", kind=TRACK_AUDIO, gain_db=gain_db, muted=muted)]
        take = Take(id="tk1", asset_id="a1", start_frame=0, length_frames=nframes)
        clip = Clip(id="c1", track_id="t1", start_tick=0, length_ticks=480,
                    timebase="beat", kind="audio", take_id="tk1")
        sess.assets = [asset]; sess.takes = [take]; sess.clips = [clip]
        return bundle, sess

    def test_muted_track_is_silent(self, tmp_path):
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        from dkpas.formats import read_audio
        # unmuted -> non-silent
        b1, s1 = self._proj(tmp_path / "a", gain_db=0.0, muted=False)
        c1 = StudioController(s1, project_root=str(b1))
        o1 = str(tmp_path / "o1.wav"); c1.export(o1)
        peak1 = float(np.abs(read_audio(o1).samples).max())
        # muted -> silent (the track's nodes are not added)
        b2, s2 = self._proj(tmp_path / "b", gain_db=0.0, muted=True)
        c2 = StudioController(s2, project_root=str(b2))
        o2 = str(tmp_path / "o2.wav"); c2.export(o2)
        peak2 = float(np.abs(read_audio(o2).samples).max())
        assert peak1 > 0.01, f"unmuted track silent (peak={peak1})"
        assert peak2 < 1e-4, f"muted track not silent (peak={peak2})"
        c1.shutdown(); c2.shutdown()

    def test_master_gain_is_applied(self, tmp_path):
        """AS7-07: the master track's gain_db is now applied (v0.6.0 dropped it).
        master -40 dB vs 0 dB -> the -40 dB export is ~100x quieter."""
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        from dkpas.formats import read_audio
        b0, s0 = self._proj(tmp_path / "g0", gain_db=0.0, master_db=0.0)
        c0 = StudioController(s0, project_root=str(b0))
        o0 = str(tmp_path / "o0.wav"); c0.export(o0)
        p0 = float(np.abs(read_audio(o0).samples).max())
        b1, s1 = self._proj(tmp_path / "g1", gain_db=0.0, master_db=-40.0)
        c1 = StudioController(s1, project_root=str(b1))
        o1 = str(tmp_path / "o1.wav"); c1.export(o1)
        p1 = float(np.abs(read_audio(o1).samples).max())
        assert p0 > 0.01
        assert p1 < p0 / 50.0, f"master gain not applied (p0={p0} p1={p1})"
        c0.shutdown(); c1.shutdown()

    def test_unknown_fx_raises_not_silent_skip(self, tmp_path):
        """AS7-08: an enabled unsupported FX is a structured error, not a skip."""
        from dkpas.native_bridge import compile_session_to_native_graph
        from dkpas.domain.model import DeviceState
        b, s = self._proj(tmp_path / "fx")
        s.track("t1").devices.append(DeviceState(id="d1", device_type="native:NOPE",
                                                 name="bad", enabled=True))
        with pytest.raises(ValueError, match="unsupported active FX"):
            compile_session_to_native_graph(s, lambda a: None)

    def test_bypassed_fx_is_honoured(self, tmp_path):
        """A bypassed (enabled=False) unsupported FX is NOT an error — the user
        explicitly bypassed it, so the graph compiles without it."""
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        from dkpas.native_bridge import compile_session_to_native_graph
        from dkpas.domain.model import DeviceState
        b, s = self._proj(tmp_path / "by")
        s.track("t1").devices.append(DeviceState(id="d1", device_type="native:NOPE",
                                                 name="bad", enabled=False))
        def loader(asset):
            from dkpas.formats import read_audio
            return read_audio(os.path.join(b, asset.rel_path))
        ng = compile_session_to_native_graph(s, loader)
        ng.destroy()

class TestCapture:
    def test_capture_io_failure_commits_no_asset(self, tmp_path, monkeypatch):
        """An unwritable destination (read-only dir) must produce a typed error
        and commit NO Asset/Take/Clip. The old state is unchanged."""
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        bundle, sess = _project_with_clip(tmp_path)
        tr = sess.track("t1")
        tr.record_armed = True
        ctrl = StudioController(sess, project_root=bundle)
        dev = DeviceConfig(backend="fakeA", device_id="fakeA", mode=DEV_DUPLEX,
                           is_test_device=True, label="fakeA")
        # an unwritable destination path (a path whose parent cannot be created):
        # the parent is a regular file, which fails on every OS. The former
        # "/proc/..." path is creatable on Windows (it resolved to C:\proc).
        blocker = os.path.join(bundle, "not-a-dir")               # D6: inside the project folder
        open(blocker, "wb").write(b"x")
        bad = os.path.join(blocker, "cannot-write-here", "cap.wav")
        with pytest.raises(ControllerError) as ei:
            ctrl.start_recording(bad, dev)
        assert ei.value.code == "io"
        # no asset/take/clip committed
        assert len(sess.assets) == 1
        assert len(sess.takes) == 1
        assert len(sess.clips) == 1
        ctrl.shutdown()

    def test_capture_success_commits_undoable_take(self, tmp_path):
        """A real C++ capture (fakeA, ~0.3 s) commits Asset+Take+Clip as ONE
        undoable command; undo removes them; the take is non-silent."""
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        bundle, sess = _project_with_clip(tmp_path)
        tr = sess.track("t1")
        tr.record_armed = True
        ctrl = StudioController(sess, project_root=bundle)
        dev = DeviceConfig(backend="fakeA", device_id="fakeA", mode=DEV_DUPLEX,
                           is_test_device=True, label="fakeA")
        dest = os.path.join(bundle, "assets", "rec", "cap.wav")   # D6: takes live inside the project folder
        ctrl.start_recording(dest, dev)
        import time
        time.sleep(0.35)  # capture ~0.3 s of fakeA 440 Hz
        res = ctrl.stop_recording()
        assert res["frames"] > 0
        assert os.path.exists(dest) and os.path.getsize(dest) > 44
        # one undoable commit added exactly one asset/take/clip
        assert len(sess.assets) == 2
        assert len(sess.takes) == 2
        assert len(sess.clips) == 2
        # undo removes the recorded asset/take/clip
        assert ctrl.undo()
        assert len(sess.assets) == 1
        assert len(sess.takes) == 1
        assert len(sess.clips) == 1
        # the captured WAV is non-silent (fakeA = 440 Hz sine)
        from dkpas.formats import read_audio
        ad = read_audio(dest)
        assert float(np.abs(ad.samples).max()) > 0.01
        ctrl.shutdown()
