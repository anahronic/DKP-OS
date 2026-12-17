# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Светлая/тёмная тема DKP-CE (ТЗ §3: светлая/тёмная тема host).

Встроенный режим берёт тему хоста (HostContext.theme); standalone —
настройку профиля. Палитры минимальны и не конфликтуют с темой хоста.
"""
from __future__ import annotations

LIGHT = {
    "window": "#f7f8fa", "base": "#ffffff", "text": "#1c2024",
    "accent": "#0f4c81", "accent_text": "#ffffff", "muted": "#5f6b76",
    "border": "#d6dbe1", "success": "#1a7f37", "warning": "#9a6700",
    "error": "#b3261e", "row_alt": "#eef1f4",
}
DARK = {
    "window": "#15181c", "base": "#1e2227", "text": "#e6e9ec",
    "accent": "#4f9cf9", "accent_text": "#0d1117", "muted": "#9aa7b2",
    "border": "#333a42", "success": "#3fb950", "warning": "#d29922",
    "error": "#f85149", "row_alt": "#262b31",
}


def palette(theme: str) -> dict[str, str]:
    return DARK if theme == "dark" else LIGHT


def apply_theme(app_or_widget, theme: str) -> None:
    """Применить палитру через app.setStyleSheet (масштабируемо для Qt6)."""
    colors = palette(theme)
    style = f"""
    QWidget {{ background: {colors['window']}; color: {colors['text']}; font-size: 13px; }}
    QLabel {{ background: transparent; }}
    QLabel#h1 {{ font-size: 20px; font-weight: 700; }}
    QLabel#h2 {{ font-size: 15px; font-weight: 600; }}
    QLabel#muted {{ color: {colors['muted']}; }}
    QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{
        background: {colors['base']}; border: 1px solid {colors['border']};
        border-radius: 4px; padding: 4px 6px; selection-background-color: {colors['accent']};
    }}
    QPushButton {{
        background: {colors['base']}; border: 1px solid {colors['border']};
        border-radius: 4px; padding: 6px 14px;
    }}
    QPushButton:hover {{ border-color: {colors['accent']}; }}
    QPushButton:disabled {{ color: {colors['muted']}; }}
    QPushButton#primary {{ background: {colors['accent']}; color: {colors['accent_text']}; border: none; }}
    QPushButton#primary:disabled {{ background: {colors['border']}; color: {colors['muted']}; }}
    QListWidget, QTableWidget, QTextBrowser {{
        background: {colors['base']}; border: 1px solid {colors['border']};
        border-radius: 4px;
    }}
    QListWidget::item {{ padding: 6px; }}
    QListWidget::item:selected {{ background: {colors['accent']}; color: {colors['accent_text']}; }}
    QHeaderView::section {{
        background: {colors['window']}; border: none; border-bottom: 1px solid {colors['border']};
        padding: 6px; font-weight: 600;
    }}
    QProgressBar {{ border: 1px solid {colors['border']}; border-radius: 3px;
                    background: {colors['base']}; text-align: center; height: 18px; }}
    QProgressBar::chunk {{ background: {colors['accent']}; }}
    QStatusBar {{ background: {colors['window']}; color: {colors['muted']}; }}
    QTabWidget::pane {{ border: 1px solid {colors['border']}; }}
    QTabBar::tab {{ padding: 6px 14px; background: {colors['window']};
                     border: 1px solid {colors['border']}; }}
    QTabBar::tab:selected {{ background: {colors['base']}; border-bottom: none; }}
    QCheckBox::indicator, QRadioButton::indicator {{ width: 15px; height: 15px; }}
    """
    app_or_widget.setStyleSheet(style)
