# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Темы оформления студии (WRK): тёмная/светлая."""
from PySide6 import QtGui


def apply_theme(widget, dark: bool) -> None:
    if dark:
        style = ("QWidget { background: #23252b; color: #e8e8ec; "
                 "font-size: 10pt; }"
                 "QToolBar, QMenuBar, QMenu { background: #2b2d34; }"
                 "QPushButton { background: #3a3d46; border: 1px solid "
                 "#4a4d56; padding: 4px 10px; border-radius: 4px; }"
                 "QPushButton:hover { background: #4a4d56; }"
                 "QGraphicsView { background: #1a1c20; }"
                 "QListWidget, QSpinBox { background: #2b2d34; }")
    else:
        style = ("QWidget { background: #f5f5f7; color: #1c1c1e; "
                 "font-size: 10pt; }"
                 "QGraphicsView { background: #ffffff; }")
    widget.setStyleSheet(style)
