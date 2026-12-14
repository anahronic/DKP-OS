# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-AS desktop GUI (PySide6/Qt6) — control plane over the engine.

The GUI never mutates the engine graph directly; all edits go through the
command layer (UndoStack) which mutates the Session. The view reads session
snapshots. Render/export drive the offline RenderEngine (or the native C
core via the C ABI) — never the audio callback from the GUI thread.

Offscreen-testable: QT_QPA_PLATFORM=offscreen + real GUI events
(tests/test_gui.py).
"""
from .app import MainWindow, run_app

__all__ = ["MainWindow", "run_app"]
