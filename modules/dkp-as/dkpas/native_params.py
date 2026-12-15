# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Parameter ids of the native processors (DKP-DEV-011-R1).

Read from ``native/include/dkpas/params.h`` — the single source of truth shared with the C++ engine — so the
Python compiler and the engine cannot drift apart. ``P.GAIN`` is ``DKPAS_P_GAIN`` and so on.
"""
from __future__ import annotations

import re
from pathlib import Path

_HEADER = Path(__file__).resolve().parents[1] / "native" / "include" / "dkpas" / "params.h"
_DEF = re.compile(r"DKPAS_P_([A-Z0-9_]+)\s*=\s*([0-9]+)")


def _load() -> dict:
    text = _HEADER.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = {}
    for name, value in _DEF.findall(text):
        if name in out and out[name] != int(value):
            raise RuntimeError(f"params.h: {name} defined twice")
        out[name] = int(value)
    return out


class _Params:
    def __init__(self, table: dict):
        self.__dict__.update(table)
        self._table = dict(table)

    def table(self) -> dict:
        return dict(self._table)


P = _Params(_load())

__all__ = ["P"]
