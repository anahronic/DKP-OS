# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Темы DKP-ACE (светлая/тёмная; ACE-R14). Подсистема не меняет таблицу
стилей ПРИЛОЖЕНИЯ хоста (контракт 15) — только свои виджеты."""
from __future__ import annotations

LIGHT_QSS = """
QWidget { font-size: 13px; color: #1c1f24; background: #f7f8fa; }
QLabel#h1 { font-size: 18px; font-weight: 600; padding: 4px 0; }
QPushButton { padding: 6px 14px; border: 1px solid #c9cdd4;
  border-radius: 6px; background: #ffffff; }
QPushButton:hover { background: #eef1f5; }
QPushButton:disabled { color: #9aa0a8; background: #eceef1; }
QPushButton#primary { background: #2563eb; color: #ffffff; border: none; }
QPushButton#primary:disabled { background: #a9c0f0; }
QPushButton#danger { background: #dc2626; color: #ffffff; border: none; }
QLineEdit, QPlainTextEdit, QTextBrowser, QSpinBox, QComboBox {
  border: 1px solid #c9cdd4; border-radius: 6px; padding: 5px;
  background: #ffffff; }
QListWidget { border: 1px solid #d7dae0; border-radius: 6px;
  background: #ffffff; }
QTabWidget::pane { border: 1px solid #d7dae0; }
QTableWidget { border: 1px solid #d7dae0; background: #ffffff; }
QHeaderView::section { background: #eef1f5; padding: 4px; border: none; }
QStatusBar { background: #eef1f5; }
"""

DARK_QSS = """
QWidget { font-size: 13px; color: #e6e9ee; background: #15181e; }
QLabel#h1 { font-size: 18px; font-weight: 600; padding: 4px 0; }
QPushButton { padding: 6px 14px; border: 1px solid #3a4048;
  border-radius: 6px; background: #23272f; }
QPushButton:hover { background: #2d323c; }
QPushButton:disabled { color: #61666e; background: #1d2027; }
QPushButton#primary { background: #2f6fed; color: #ffffff; border: none; }
QPushButton#primary:disabled { background: #24406e; color: #7f95b8; }
QPushButton#danger { background: #b91c1c; color: #ffffff; border: none; }
QLineEdit, QPlainTextEdit, QTextBrowser, QSpinBox, QComboBox {
  border: 1px solid #3a4048; border-radius: 6px; padding: 5px;
  background: #1b1f26; color: #e6e9ee; }
QListWidget { border: 1px solid #343941; border-radius: 6px;
  background: #1b1f26; }
QTabWidget::pane { border: 1px solid #343941; }
QTableWidget { border: 1px solid #343941; background: #1b1f26; }
QHeaderView::section { background: #23272f; padding: 4px; border: none; }
QStatusBar { background: #23272f; }
"""


def apply_theme(widget, theme: str) -> None:
    """Применить тему к виджетам ACE (не к QApplication)."""
    widget.setStyleSheet(DARK_QSS if theme == "dark" else LIGHT_QSS)
