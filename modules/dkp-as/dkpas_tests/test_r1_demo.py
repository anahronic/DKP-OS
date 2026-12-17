# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-32 / AS4-17: the end-to-end demo (tools/make_demo.py) built through the product API — an imported audio
clip (44.1 kHz drum loop, converted), MIDI on the built-in synthesizer (lead and bass), insert effects with an
automated filter, sends to reverb and delay, volume and pan automation, a mastering chain — saved, exported (WAV
and a normalised FLAC), reopened and exported again bit-identically. The output is checked by an independent
analysis: the notes of the bass and of the lead are present in the spectrum where the MIDI puts them, the drum loop
is heard (low-frequency transients), the FLAC is at -14 LUFS with true peak at most -1 dBTP (file meter), the
render reports exist."""
import json
import os
import sys

import numpy as np
import pytest

from dkpas.native_bridge import is_available

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def _peak_near(y, sr, f, width=0.03):
    spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    freqs = np.fft.rfftfreq(len(y), 1.0 / sr)
    band = (freqs > f * (1 - width)) & (freqs < f * (1 + width))
    ref = (freqs > 40) & (freqs < 4000)
    return float(np.max(spec[band]) / np.median(spec[ref]))


def test_demo_is_built_through_the_product_and_reproducible(tmp_path, monkeypatch):
    import soundfile as sf
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    sys.path.insert(0, os.path.join(MODULE, "tools"))
    try:
        import make_demo
    finally:
        sys.path.pop(0)
    rep = make_demo.build(tmp_path / "demo", bars=4)
    assert rep["reproducible"], rep                                 # reopened project renders the same bytes
    out = tmp_path / "demo"
    assert (out / "demo.dkpas" / "manifest.json").is_file()
    assert (out / "demo_master.wav.render.json").is_file() and (out / "demo_master.flac.render.json").is_file()
    y, sr = sf.read(str(out / "demo_master.wav"), always_2d=True)
    assert sr == 48000 and np.all(np.isfinite(y)) and np.max(np.abs(y)) > 0.1
    mono = y[: int(4 * 4 * 60 / 110 * sr), :].mean(axis=1)          # the four bars
    for f in (65.41, 87.31):                                        # bass C2 (bar 1) and F2 (bar 3)
        assert _peak_near(mono, sr, f) > 20, f
    for f in (523.25, 659.26, 783.99, 880.0):                       # lead C5 E5 G5 A5
        assert _peak_near(mono, sr, f) > 20, f
    # the drums as a stem of the same project: a hit on every beat (16 beats in four bars)
    from dkpas.application import StudioController
    c = StudioController()
    try:
        c.open_project(str(out / "demo.dkpas"))
        drums_id = next(t.id for t in c.session.tracks if t.name == "Drums")
        stems = c.export_stems(str(tmp_path / "stems"))
    finally:
        c.shutdown()
    drum = next(x["path"] for x in stems["stems"] if os.path.basename(x["path"]).split(".")[0] == drums_id)
    d, _ = sf.read(drum, always_2d=True)
    beat = 60.0 / 110 * sr
    hits = 0
    for b in range(16):
        s0 = int(b * beat)
        before = np.max(np.abs(d[max(0, s0 - 2400): max(1, s0 - 240), 0])) if s0 > 2400 else 0.0
        after = np.max(np.abs(d[s0: s0 + 2400, 0]))
        hits += after > 0.05 and after > 3 * before
    assert hits >= 15, hits
    from dkpas.mastering.loudness import measure_loudness
    z, zsr = sf.read(str(out / "demo_master.flac"), always_2d=True)
    lm = measure_loudness(z.T, zsr)                                  # planar (channels, n)
    assert abs(lm.integrated_lufs + 14.0) < 0.3 and lm.true_peak_dbtp <= -1.0 + 0.05, lm
    saved = json.loads((out / "demo_report.json").read_text(encoding="utf-8"))
    assert saved["wav"]["sha256"] == saved["reopened_sha256"]
