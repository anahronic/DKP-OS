# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plugin tests — scanner, isolation policy, test plugins (AT-17, AT-18)."""
import os
import json
import numpy as np
import pytest

from dkpas.plugins import (
    PluginRegistry, PluginScanner, IsolationPolicy,
    TestPluginGain, TestPluginDelay, TestPluginInstrument,
)
from dkpas.dsp import osc_sine

SR = 48000


class TestScanner:
    def test_scan_empty_dir(self, tmp_path):
        reg = PluginRegistry()
        sc = PluginScanner(reg)
        found = sc.scan_paths([str(tmp_path)])
        assert found == []

    def test_scan_descriptor(self, tmp_path):
        # drop a fake vst3 with a descriptor JSON
        p = tmp_path / "Test.vst3"
        p.write_bytes(b"\x00" * 1024)
        d = tmp_path / "Test.vst3.dkpas-meta.json"
        d.write_text(json.dumps({
            "plugin_id": "test-001", "vendor": "DKP", "name": "Test",
            "version": "1.0", "category": "effect", "channels_in": 2,
            "channels_out": 2, "latency_samples": 0,
        }))
        reg = PluginRegistry()
        sc = PluginScanner(reg)
        found = sc.scan_paths([str(tmp_path)])
        assert len(found) == 1
        assert found[0].plugin_id == "test-001"
        assert found[0].vendor == "DKP"

    def test_scan_bounded_too_many_paths(self, tmp_path):
        reg = PluginRegistry()
        sc = PluginScanner(reg)
        with pytest.raises(ValueError):
            sc.scan_paths([str(tmp_path)] * 20)


class TestIsolation:
    def test_refuse_untrusted_without_sandbox(self):
        from dkpas.plugins import PluginMeta
        m = PluginMeta(plugin_id="x", vendor="u", name="x", version="0",
                       format="vst3", category="effect", path="x", sha256="0"*64)
        pol = IsolationPolicy(os_sandbox_available=False)
        ok, _ = pol.can_execute(m, trusted=False)
        assert not ok

    def test_native_allowed(self):
        from dkpas.plugins import PluginMeta
        m = PluginMeta(plugin_id="n", vendor="u", name="n", version="0",
                       format="native", category="effect", path="x", sha256="0"*64)
        pol = IsolationPolicy(os_sandbox_available=False)
        ok, _ = pol.can_execute(m, trusted=False)
        assert ok


class TestTestPlugins:
    def test_gain_deterministic(self):
        fx = TestPluginGain(SR, 2)
        fx.set_param("gain", 0.5)
        x = np.stack([osc_sine(440, 1024, SR), osc_sine(440, 1024, SR)], axis=0).astype(np.float32)
        y = fx.process(x)
        assert np.allclose(y, x * 0.5, atol=1e-5)

    def test_delay_latency(self):
        fx = TestPluginDelay(SR, 2)
        fx.set_param("delay_samples", 512)
        fx.prepare(1024)
        assert fx.latency_samples() == 512
        x = np.zeros((2, 2048), dtype=np.float32)
        x[:, 0] = 1.0
        y = fx.process(x)
        assert int(np.argmax(np.abs(y[0]))) == 512

    def test_state_recall(self):
        fx = TestPluginGain(SR, 2)
        fx.set_param("gain", 2.0)
        st = fx.state_dict()
        fx2 = TestPluginGain(SR, 2)
        fx2.load_state(st)
        assert fx2.get_param("gain") == 2.0

    def test_instrument_audible(self):
        inst = TestPluginInstrument(SR, 2)
        inst.note_on(69, 100, 0, 0)
        out = inst.process_block(4096)
        assert out.std() > 0.05
        # 440 Hz A4 (allow one FFT bin = 48000/4096 ≈ 11.7 Hz)
        sp = np.abs(np.fft.rfft(out[0].astype(np.float64)))
        freqs = np.fft.rfftfreq(4096, 1 / SR)
        assert abs(freqs[np.argmax(sp)] - 440.0) < 12.0
