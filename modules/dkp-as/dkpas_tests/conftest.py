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

# tight float comparison default
def assert_allclose(a, b, rtol=1e-5, atol=1e-6, msg=""):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        raise AssertionError(f"shape mismatch {a.shape} vs {b.shape}: {msg}")
    if not np.allclose(a, b, rtol=rtol, atol=atol):
        diff = np.max(np.abs(a - b))
        raise AssertionError(f"not close (max diff={diff}): {msg}")
