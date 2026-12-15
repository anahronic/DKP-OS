# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage D in projects (D10, AS7-13/14, AT-10/17): plugin devices of a session — an effect plugin with a
parameter set in the project and automated, an instrument plugin playing a MIDI clip, export through separate
plugin instances, save/reopen with the plugin's state, a missing plugin as a silent placeholder in playback and a
typed refusal in export."""
import hashlib
import math
import os
import wave

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application.session_compiler import CompileError
from dkpas.domain.model import (Asset, AutomationLane, AutomationPoint, Clip, DeviceState, RenderSpec, Session, Take,
                                Track, TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER)
from dkpas.formats import AudioData, save_session, write_audio
from dkpas.native_bridge import is_available
from dkpas.plugins.host import host_exe

from .r1_util import SR, sine, tone_amp

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTPLUG = os.path.join(MODULE, "native", "build", "dkpas_testplug.clap")
LAW = math.cos(math.pi / 4)
AMP = 0.1                       # audio level: with gains up to 3 and the instrument the mix stays below full scale
pytestmark = pytest.mark.skipif(not is_available() or host_exe() is None or not os.path.isfile(TESTPLUG),
                                reason="PLATFORM: plugin host / test plugins not built")


def _project(tmp_path, gain=0.5, automate=False, plugin_path=TESTPLUG):
    from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_file
    bundle = str(tmp_path / "plug.dkpas")
    os.makedirs(os.path.join(bundle, "assets"), exist_ok=True)
    s = Session(id="plug", name="Plugins", sample_rate=SR, render_spec=RenderSpec(sample_rate=SR, channels=2,
                                                                                  tail_seconds=0.0))
    sig = sine(440, SR, AMP)
    rel = "assets/a.wav"
    write_audio(os.path.join(bundle, rel), AudioData(sig.reshape(1, -1), SR, 1, SR), bit_depth=32, format="WAV",
                overwrite=True)
    raw = open(os.path.join(bundle, rel), "rb").read()
    s.assets.append(Asset(id="a", kind="audio", name="a", rel_path=rel, sha256=hashlib.sha256(raw).hexdigest(),
                          size_bytes=len(raw), sample_rate=SR, channels=1, frames=SR, bit_depth=32))
    mf = StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=[MidiEvent(0, "note_on", 0, 81, 127),
                                                                             MidiEvent(960, "note_off", 0, 81, 0)])])
    write_smf_file(mf, os.path.join(bundle, "assets", "m.mid"))
    raw = open(os.path.join(bundle, "assets", "m.mid"), "rb").read()
    s.assets.append(Asset(id="m", kind="midi", name="m", rel_path="assets/m.mid", sha256=hashlib.sha256(raw).hexdigest(),
                          size_bytes=len(raw)))
    fx = DeviceState(id="g", device_type="clap", name="DKP Test Gain", plugin_id="clap:org.dkp-os.test.gain",
                     plugin_path=plugin_path, params={"p1": gain})
    syn = DeviceState(id="syn", device_type="clap", name="DKP Test Sine", plugin_id="clap:org.dkp-os.test.sine",
                      plugin_path=plugin_path)
    aud = Track(id="aud", name="A", kind=TRACK_AUDIO, devices=[fx])
    if automate:
        aud.automation.append(AutomationLane("dev.g.p1", [AutomationPoint(0, 0.5, "step"),
                                                          AutomationPoint(960, 2.0, "step")]))   # 0.5 s at 120 BPM
    s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER), aud,
                Track(id="ins", name="S", kind=TRACK_INSTRUMENT, devices=[syn], instrument_device_id="syn")]
    s.takes = [Take(id="k", asset_id="a", start_frame=0, length_frames=SR)]
    s.clips = [Clip(id="c", track_id="aud", start_tick=0, length_ticks=SR, timebase="sample", kind="audio",
                    take_id="k"),
               Clip(id="cm", track_id="ins", start_tick=0, length_ticks=1920, kind="midi", midi_asset_id="m")]
    save_session(bundle, s, overwrite=True)
    return bundle


def _wav(path):
    with wave.open(path, "rb") as w:
        n, ch, sw = w.getnframes(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(n)
    if sw == 4:
        x = np.frombuffer(raw, "<i4") / 2.0 ** 31
    else:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        x = np.where(v >= 1 << 23, v - (1 << 24), v) / float(1 << 23)
    return x.reshape(-1, ch)


def _ctrl(bundle):
    c = StudioController()
    c.trusted_plugins = {TESTPLUG}                 # standalone (no DKP OS sandbox): the test trusts its own plugins
    c.open_project(bundle)
    return c


def test_project_with_plugin_effect_and_instrument_exports_exactly(tmp_path):
    c = _ctrl(_project(tmp_path))
    try:
        res = c.export(str(tmp_path / "out.wav"))
        x = _wav(res.path)[:, 0]
        # audio track: 0.4 sine * 0.5 (plugin gain) * track law; instrument: A5 (880 Hz) at velocity 1, track law
        assert abs(tone_amp(x[4800:SR // 2 - 4800], 440.0) - AMP * 0.5 * LAW) < 2e-3
        assert abs(tone_amp(x[4800:SR // 2 - 4800], 880.0) - LAW) < 2e-3
        again = c.export(str(tmp_path / "out2.wav"))
        assert np.max(np.abs(_wav(again.path) - _wav(res.path))) == 0.0        # deterministic export instances
    finally:
        c.shutdown()


def test_plugin_parameter_automation_and_live_edit(tmp_path):
    c = _ctrl(_project(tmp_path, automate=True))
    try:
        x = _wav(c.export(str(tmp_path / "a.wav")).path)[:, 0]
        assert abs(tone_amp(x[4800:SR // 2 - 4800], 440.0) - AMP * 0.5 * LAW) < 2e-3
        assert abs(tone_amp(x[SR // 2 + 4800:SR - 4800], 440.0) - AMP * 2.0 * LAW) < 2e-3
        c2 = _ctrl(_project(tmp_path / "b"))
        try:
            c2.set_plugin_param("g", 1, 3.0)                     # undoable project edit
            x = _wav(c2.export(str(tmp_path / "b.wav")).path)[:, 0]
            assert abs(tone_amp(x[4800:SR // 2 - 4800], 440.0) - AMP * 3.0 * LAW) < 2e-3
            c2.undo()
            x = _wav(c2.export(str(tmp_path / "b2.wav")).path)[:, 0]
            assert abs(tone_amp(x[4800:SR // 2 - 4800], 440.0) - AMP * 0.5 * LAW) < 2e-3
        finally:
            c2.shutdown()
    finally:
        c.shutdown()


def test_missing_plugin_is_a_placeholder_in_playback_and_refused_in_export(tmp_path):
    bundle = _project(tmp_path, plugin_path=str(tmp_path / "gone.clap"))
    c = _ctrl(bundle)
    try:
        g = c._compile_graph(c.session, c.loader())                 # playback compile: placeholder + warning
        try:
            assert {w["device"] for w in c.plugin_warnings} == {"g", "syn"}
        finally:
            g.destroy()
        with pytest.raises(Exception) as e:
            c.export(str(tmp_path / "x.wav"))
        assert getattr(e.value, "code", None) == "plugin_missing"
        assert not os.path.exists(tmp_path / "x.wav")
        st = c.plugin_status()["devices"]
        assert st["g"]["plugin"] == "clap:org.dkp-os.test.gain"         # the device and its data stay
    finally:
        c.shutdown()


def test_plugin_state_is_saved_with_the_project(tmp_path):
    bundle = _project(tmp_path, gain=1.0)
    c = _ctrl(bundle)
    try:
        g = c._compile_graph(c.session, c.loader())                 # starts the live hosts
        g.destroy()
        host = c.plugins().manager.instances["g"].host
        host.set_param(1, 2.5)                                      # a change made in the plugin's own editor
        import time
        time.sleep(0.1)
        from dkpas.native_bridge import NativeEngine, NativeGraph
        # let the change reach the plugin's audio thread (it applies queued changes in process)
        g2 = NativeGraph(SR, 2)
        g2.add_node("p", "plugin", "", "master")
        g2.plugin_attach("p", host.shm)
        g2.prepare()
        e = NativeEngine(SR, 2, 256)
        e.open(); e.set_graph(g2)
        for _ in range(8):
            e.process_block(256)
        e.shutdown()
        c.save_project()
        saved = c.session.track("aud").devices[0].opaque_state_b64
        assert saved
    finally:
        c.shutdown()
    c = _ctrl(bundle)
    try:
        dev = c.session.track("aud").devices[0]
        assert dev.opaque_state_b64 == saved
        dev.params.pop("p1")                                        # only the saved state sets the gain now
        x = _wav(c.export(str(tmp_path / "s.wav")).path)[:, 0]
        assert abs(tone_amp(x[4800:SR // 2 - 4800], 440.0) - AMP * 2.5 * LAW) < 2e-3
    finally:
        c.shutdown()
