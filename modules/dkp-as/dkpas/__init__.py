# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP Audio Studio — native offline DAW engine.

AGPL-3.0-or-later. See LICENSE and NOTICE.

This package implements the offline render / DSP / project / MIDI / format /
restoration / mastering core of DKP-AS in pure Python + NumPy/SciPy.

The real-time audio callback path (AS-RT) and physical device I/O (AS-IO)
require a native C++ engine (Tracktion/JUCE). That path is BLOCKED in this
sandbox (no cmake/ninja, no /dev/snd) — see docs/KNOWN_LIMITATIONS.md and
ADR-001. The offline render path implemented here is a genuine, verifiable
audio engine: it produces real PCM files with deterministic, numerically
tested DSP, and is the same project model / DSP code a future native engine
would compile against.
"""

from __future__ import annotations

__version__ = "0.7.0"
__schema_version__ = 2
__api_version__ = "1.0.0-draft"
__license__ = "AGPL-3.0-or-later"
__all__ = ["__version__", "__schema_version__", "__api_version__", "__license__"]
