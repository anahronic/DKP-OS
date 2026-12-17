# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage F (AT-23, D12): restoration v2 measured against clean references — de-hum (residual hum, adjacent band
kept), de-click (detection rate, click amplitude, false positives on clean material), denoise (SNR improvement,
speech and music), de-clip, spectral selection (attenuation inside, bit-identical outside), DC removal, analysis."""
import numpy as np
import pytest

from dkpas.restoration import ops as R

from . import restoration_fixtures as F

pytestmark = pytest.mark.skipif(pytest.importorskip("scipy") is None, reason="scipy")
SR = F.SR


@pytest.mark.parametrize("f0", [50.0, 60.0])
def test_dehum_removes_hum_and_keeps_the_neighbouring_band(f0):
    clean = F.speech_like(4.0)
    n = clean.shape[1]
    t = np.arange(n) / SR
    probe = 0.02 * np.sin(2 * np.pi * (f0 * 1.4) * t)              # a tone between the fundamental and 2nd harmonic
    clean = clean + probe
    x = clean + F.hum(n, f0)
    y, info = R.dehum(x, SR, f0, harmonics=8, q=30.0)
    yc, _ = R.dehum(clean, SR, f0, harmonics=8, q=30.0)
    mid = slice(SR, n - SR)
    for k in (1, 2, 3, 5):                                        # the filter is linear: y - yc is the hum left
        before = F.tone_level(x[0, mid] - clean[0, mid], f0 * k)
        after = F.tone_level(y[0, mid] - yc[0, mid], f0 * k)
        assert 20 * np.log10(after / before) < -30.0, (k, before, after)
    keep = F.tone_level(y[0, mid], f0 * 1.4) / F.tone_level(clean[0, mid], f0 * 1.4)
    assert abs(20 * np.log10(keep)) < 0.5
    assert F.snr_db(yc[:, mid], y[:, mid]) > 40.0                   # what is left of the hum, all harmonics


@pytest.mark.parametrize("kind", ["speech", "music"])
def test_declick_finds_clicks_repairs_them_and_leaves_clean_material(kind):
    clean = F.speech_like(5.0) if kind == "speech" else F.music_like(5.0)
    x, pos = F.add_clicks(clean, 20)
    y, info = R.declick(x, SR, sensitivity=6.0)
    m = R.detect_clicks(x, SR)
    found = sum(1 for p in pos if m[max(0, p - 3):p + 6].any())
    assert found >= 19, found
    for p in pos:
        w = slice(p - 8, p + 12)
        click = np.max(np.abs(x[:, w] - clean[:, w]))
        left = np.max(np.abs(y[:, w] - clean[:, w]))
        assert left < 0.1 * click, (p, click, left)               # click amplitude down by more than 20 dB
    # false positives: the clean fixture is (almost) untouched
    y0, info0 = R.declick(clean, SR, sensitivity=6.0)
    assert info0["clicks"] <= 2, info0
    changed = np.flatnonzero(np.any(y0 != clean, axis=0))
    assert len(changed) <= 2 * 64


@pytest.mark.parametrize("kind,noise", [("speech", "white"), ("music", "pink")])
def test_denoise_improves_snr_with_a_profile_from_a_noise_only_selection(kind, noise):
    sig = F.speech_like(5.0) if kind == "speech" else F.music_like(5.0)
    lead = np.zeros((2, SR))                                       # 1 s of noise only for the profile
    clean = np.concatenate([lead, sig], axis=1)
    n = clean.shape[1]
    nz = F.white(n, 0.01) if noise == "white" else F.pink(n, 0.01)
    x = clean + nz
    prof = R.noise_profile(x, SR, R.Selection(0, SR))
    y, info = R.denoise(x, SR, prof, reduction_db=20.0)
    body = slice(SR + SR // 2, n - SR // 2)
    gain = F.snr_db(clean[:, body], y[:, body]) - F.snr_db(clean[:, body], x[:, body])
    assert gain >= 6.0, gain
    assert np.corrcoef(clean[0, body], y[0, body])[0, 1] > 0.97


def test_spectral_selection_attenuates_inside_and_leaves_outside_bit_identical():
    n = 4 * SR
    t = np.arange(n) / SR
    x = np.vstack([0.2 * np.sin(2 * np.pi * 1000 * t) + 0.1 * np.sin(2 * np.pi * 5000 * t)] * 2)
    sel = R.Selection(SR, 2 * SR, f_lo=4000.0, f_hi=6000.0, fade=480)
    y, info = R.spectral_attenuate(x, SR, sel, attenuation_db=-30.0)
    mid = slice(int(1.3 * SR), int(1.7 * SR))
    assert 20 * np.log10(F.tone_level(y[0, mid], 5000) / 0.1) < -25.0
    assert abs(20 * np.log10(F.tone_level(y[0, mid], 1000) / 0.2)) < 0.1
    assert np.array_equal(y[:, :SR], x[:, :SR]) and np.array_equal(y[:, 2 * SR:], x[:, 2 * SR:])


def test_selection_limits_every_operation():
    clean = F.music_like(3.0)
    x = clean + F.hum(clean.shape[1], 50.0)
    sel = R.Selection(SR, 2 * SR, fade=240)
    y, _ = R.dehum(x, SR, 50.0, sel=sel)
    assert np.array_equal(y[:, :SR], x[:, :SR]) and np.array_equal(y[:, 2 * SR:], x[:, 2 * SR:])
    assert not np.array_equal(y[:, SR + 1000:2 * SR - 1000], x[:, SR + 1000:2 * SR - 1000])


def test_declip_reestimates_bounded_clipping():
    """Bounded clipping (peaks up to 1 dB over the clip level, ~10 % of the samples): the error on the clipped
    samples drops by more than 6 dB; unclipped samples are untouched."""
    t = np.arange(SR) / SR
    clean = np.vstack([0.9 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 1.5 * t))] * 2)
    x = F.clip(clean, 0.8)
    y, info = R.declip(x, SR, level=0.8)
    m = np.abs(x[0]) >= 0.8
    err_before = np.sqrt(np.mean((x[0, m] - clean[0, m]) ** 2))
    err_after = np.sqrt(np.mean((y[0, m] - clean[0, m]) ** 2))
    assert info["runs_repaired"] > 10 and 20 * np.log10(err_after / err_before) < -6.0, (err_before, err_after)
    assert np.max(np.abs(y)) > 0.85 and np.array_equal(y[:, ~np.any(np.abs(x) >= 0.8, axis=0)],
                                                      x[:, ~np.any(np.abs(x) >= 0.8, axis=0)])


def test_dc_removal_trim_and_analysis():
    clean = F.speech_like(3.0)
    x = clean + 0.05
    y, info = R.remove_dc(x)
    assert np.max(np.abs(y.mean(axis=1))) < 1e-9
    pad = np.concatenate([np.zeros((2, SR)), clean, np.zeros((2, SR))], axis=1)
    a, b = R.silence_bounds(pad, SR, -60.0)
    assert abs(a - SR) < 2 * SR // 100 + 480 and abs(b - (pad.shape[1] - SR)) < SR // 2
    bad, _ = F.add_clicks(clean + F.hum(clean.shape[1], 60.0), 10)
    rep = R.analyze(F.clip(bad * 2.5, 0.8), SR)
    assert rep["hum"]["likely"] == "60 Hz" and rep["clicks"]["count"] >= 5 and rep["clipping"]["runs"] > 0
    rep0 = R.analyze(F.music_like(3.0), SR)
    assert rep0["hum"]["likely"] is None and rep0["clipping"]["confidence"] in ("none", "low")


def test_chunked_processing_does_not_depend_on_the_chunk_size():
    clean = F.music_like(4.0)
    x = clean + F.hum(clean.shape[1], 50.0) + F.white(clean.shape[1], 0.005)
    from scipy.signal import iirnotch, sosfiltfilt, tf2sos
    sos = tf2sos(*iirnotch(50.0, 30.0, fs=SR))
    whole = sosfiltfilt(sos, x, axis=1)
    parts = R.chunked(x, lambda s: sosfiltfilt(sos, s, axis=1), SR // 3, 3 * SR)
    assert np.max(np.abs(whole - parts)) < 1e-6


def test_restoration_service_on_a_clip_is_non_destructive_and_undoable(tmp_path):
    import hashlib
    from dkpas.application import StudioController
    from dkpas.application.project_store import load_asset
    from dkpas.domain.model import Asset, Clip, RenderSpec, Session, Take, Track, TRACK_AUDIO, TRACK_MASTER
    from dkpas.formats import AudioData
    clean = F.music_like(3.0)
    sig = clean + F.hum(clean.shape[1], 50.0)
    s = Session(id="rs", name="Restore", sample_rate=SR, render_spec=RenderSpec(sample_rate=SR, channels=2,
                                                                              tail_seconds=0.0))
    s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER), Track(id="a", name="A", kind=TRACK_AUDIO)]
    mem = {"src": AudioData(sig.astype(np.float32), SR, 2, sig.shape[1])}
    s.assets = [Asset(id="src", kind="audio", name="src", rel_path="assets/src.wav",
                      sha256=hashlib.sha256(b"src").hexdigest(), size_bytes=1, sample_rate=SR, channels=2,
                      frames=sig.shape[1])]
    s.takes = [Take(id="k", asset_id="src", start_frame=0, length_frames=sig.shape[1])]
    s.clips = [Clip(id="c", track_id="a", start_tick=0, length_ticks=sig.shape[1], timebase="sample", kind="audio",
                    take_id="k")]
    root = str(tmp_path)
    ctrl = StudioController(session=s, project_root=root,
                            asset_loader=lambda a: mem[a.id] if a.id in mem else load_asset(root, a))
    rep = ctrl.restoration.analyze("c")
    assert rep["report"]["hum"]["likely"] == "50 Hz"
    pv = ctrl.restoration.preview("c", [{"op": "dehum", "fundamental": 50}], 0, SR)
    assert pv["difference_rms_dbfs"] is not None                 # A/B: the gain that matches processed to original
    assert abs(pv["ab_match_gain_db"] - (pv["original_lufs"] - pv["processed_lufs"])) < 1e-3 and pv["ab_match_gain_db"] > 0
    res = ctrl.restoration.apply("c", [{"op": "dehum", "fundamental": 50, "harmonics": 8}])
    assert s.clips[0].take_id == res["take_id"] and any(a.id == res["asset_id"] for a in s.assets)
    restored = ctrl.loader()(next(a for a in s.assets if a.id == res["asset_id"]))
    hum_left = F.tone_level(restored.samples[0, SR:2 * SR] - clean[0, SR:2 * SR], 50.0)
    assert hum_left < 0.05 * 0.02                                 # hum at 50 Hz down by more than 26 dB
    assert np.array_equal(mem["src"].samples, sig.astype(np.float32))   # the source is untouched
    assert s.metadata["restorations"][res["take_id"]]["chain"][0]["op"] == "dehum"
    ctrl.undo()
    assert s.clips[0].take_id == "k" and "restorations" not in s.metadata
    ctrl.shutdown()
