# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D7 / AS8R-07 (S-30): the session compiler never renders plausible but wrong audio.

Supplier v0.7.0: a missing take/asset or an undecodable file was skipped ("continue"), routes/sends/groups and
master inserts were silently ignored, and every clip start went through the tempo map — a sample-timebase clip at
12 s was placed at 300 s (silence). Here: typed CompileError before any node is built, explicit bypass honoured,
sample clips at their frame (see also test_d5_render: impulse at 12.5 s sample-exact, native = reference)."""
import copy

import numpy as np
import pytest

from dkpas.domain.model import DeviceState, Route, Take
from dkpas.native_bridge import CompileError, compile_session_to_native_graph, is_available, validate_for_compile

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def _session(tmp_path):
    from dkpas_tests.test_as7_integration import _project_with_clip
    from dkpas.formats import load_session
    bundle, _ = _project_with_clip(tmp_path)
    s, _m = load_session(bundle)
    return s


def _code(s):
    with pytest.raises(CompileError) as e:
        validate_for_compile(s)
    return e.value.code


def test_valid_session_passes(tmp_path):
    validate_for_compile(_session(tmp_path))


def test_missing_take_and_asset_are_typed_errors(tmp_path):
    s = _session(tmp_path)
    a = copy.deepcopy(s)
    a.clips[0].take_id = None
    assert _code(a) == "missing_take"
    b = copy.deepcopy(s)
    b.takes = [Take(id="tk1", asset_id="gone", start_frame=0, length_frames=10)]
    assert _code(b) == "missing_asset"
    c = copy.deepcopy(s)
    with pytest.raises(CompileError) as e:                        # an undecodable file is not a silent gap
        compile_session_to_native_graph(c, lambda asset: None)
    assert e.value.code == "missing_asset"


def test_invalid_routing_and_unknown_effects_are_refused_master_inserts_compile(tmp_path):
    """R1 (stage C): sends, returns, groups and master inserts are lowered now; what remains refused is what cannot
    be rendered faithfully — a send to a non-return track, an unknown effect, a route kind without an
    implementation — with a typed code, and a bypassed device is honoured."""
    s = _session(tmp_path)
    r = copy.deepcopy(s)
    r.routes = [Route(id="send1", src_track_id="t1", dst_track_id="master", kind="post_fader")]
    assert _code(r) == "routing"                                  # sends go to return/group tracks only
    r.routes = [Route(id="ins1", src_track_id="t1", dst_track_id="master", kind="insert")]
    assert _code(r) == "unsupported"                              # external insert routing: not implemented
    m = copy.deepcopy(s)
    m.master().devices.append(DeviceState(id="lim", device_type="native:FX-04", name="Limiter", enabled=True))
    validate_for_compile(m)                                       # the master limiter is a native node now
    f = copy.deepcopy(s)
    f.track("t1").devices.append(DeviceState(id="x", device_type="native:NOPE", name="?", enabled=True))
    assert _code(f) == "unsupported"
    f.track("t1").devices[0].enabled = False                      # bypassed: allowed and visible in the model
    validate_for_compile(f)
    v = copy.deepcopy(s)
    v.track("t1").devices.append(DeviceState(id="p", device_type="vst3", name="Plugin", enabled=True))
    assert _code(v) == "invalid"                                  # a plugin device must name its plugin


def test_sample_timebase_clip_is_placed_at_its_frame(tmp_path):
    """Negative control of the supplier lowering: start_tick of a sample clip is a frame, not a tick."""
    from dkpas.native_bridge import NativeEngine
    s = _session(tmp_path)
    clip = s.clips[0]
    clip.timebase, clip.start_tick, clip.length_ticks = "sample", 48000 * 3, 24000
    from dkpas.application.project_store import load_asset
    root = str(tmp_path / "proj.dkpas")
    g = compile_session_to_native_graph(s, lambda a: load_asset(root, a))
    eng = NativeEngine(48000, 2, 256)
    eng.open()
    assert eng.set_graph(g) == 0
    eng.start()
    out = np.concatenate([eng.process_block(256) for _ in range(48000 * 4 // 256)]).reshape(-1, 2)
    first = int(np.flatnonzero(np.abs(out[:, 0]) > 1e-4)[0])
    assert first == 48000 * 3 or first == 48000 * 3 + 1            # sine starts at 0: first non-zero sample
    assert np.abs(out[:48000 * 3, 0]).max() == 0.0
    eng.shutdown()
