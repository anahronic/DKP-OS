# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pytest configuration — make src/ importable for all tests."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", "src"))
if SRC not in sys.path:
    sys.path.insert(0, SRC)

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
