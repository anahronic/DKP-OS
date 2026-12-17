# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pytest configuration: the ``dkpas`` package is importable from the module root (DKP OS layout,
modules/dkp-as/dkpas); Qt runs offscreen. The native engine is found by ``dkpas.native_bridge``
(DKPAS_ENGINE_LIB or the tools/build_native.py output directory)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, ".."))
if SRC not in sys.path:
    sys.path.insert(0, SRC)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "allow_physical_audio_open: the test may call the physical device open "
                                       "path with an id that cannot resolve (nothing is opened, no sound)")


@pytest.fixture(autouse=True)
def _no_physical_audio(monkeypatch, request):
    """DKP OS (D3): tests never open a physical sound device — no sound from the developer's speakers, no
    capture from a real microphone. A test that needs Play/Record selects an explicit [TEST] driver (as a
    user would in Audio Settings); opening anything else fails the test here instead of making noise."""
    from dkpas.application import studio_controller as sc
    real = sc.StudioController._open_device_for
    allow_unresolvable = request.node.get_closest_marker("allow_physical_audio_open") is not None

    def guarded(self, eng, cfg):
        if allow_unresolvable and cfg.device_id and cfg.device_id.endswith(":0000000000000000:0"):
            return real(self, eng, cfg)
        if not cfg.is_test_device or cfg.device_id not in sc.TEST_DEVICES:
            pytest.fail(f"test tried to open a physical audio device: {cfg.label!r} — select a [TEST] device")
        return real(self, eng, cfg)
    monkeypatch.setattr(sc.StudioController, "_open_device_for", guarded)


# tight float comparison default
def assert_allclose(a, b, rtol=1e-5, atol=1e-6, msg=""):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        raise AssertionError(f"shape mismatch {a.shape} vs {b.shape}: {msg}")
    if not np.allclose(a, b, rtol=rtol, atol=atol):
        diff = np.max(np.abs(a - b))
        raise AssertionError(f"not close (max diff={diff}): {msg}")
