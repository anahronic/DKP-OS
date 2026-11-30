"""Оформление интерфейса: темы (системная, светлая, тёмная, Dikenocracy, киберпанк), шрифт интерфейса,
цвет заголовка окна Windows."""
import sys

from PySide6.QtCore import Qt, QObject, QEvent
from PySide6.QtGui import QPalette, QColor, QFont
from PySide6.QtWidgets import QApplication

from .utils import settings
from .i18n import _t

THEMES = ["system", "light", "dark", "dikenocracy", "cyberpunk"]
THEME_TITLES = {"system": _t("Как в Windows"), "light": _t("Светлая"), "dark": _t("Тёмная"),
                "dikenocracy": _t("Dikenocracy (золото на чёрном)"), "cyberpunk": _t("Киберпанк")}
DARK_THEMES = {"dark", "dikenocracy", "cyberpunk"}

# ---------------------------------------------------------------------- цвета элементов интерфейса
_COLORS = {
    "light": {
        "pdf_bg": "#525659",
        "banner_bg": "#fff4d6", "banner_fg": "#333333", "banner_border": "#e0c98a",
        "gutter_bg": "#f0f0f0", "gutter_fg": "#909090", "gutter_cur": "#202020",
        "current_line": "#f5f8ff", "search_hit": "#ffe082",
        "editor_around": "#e3e5e8", "paper_bg": "#ffffff", "paper_fg": "#000000",
        "ruler_margin": "#c9cdd3", "ruler_fg": "#404040", "ruler_marker": "#f4f5f7",
        "welcome_title": "#b30b00", "welcome_sub": "#555555",
        "muted": "#666666", "error": "#c62828", "warning": "#a66b00",
        "tex_cmd": "#0033b3", "tex_section": "#8b008b", "tex_env": "#00796b", "tex_brace": "#7a7a7a",
        "tex_math": "#2e7d32", "tex_comment": "#8c8c8c", "tex_arg": "#b35900",
    },
    "dark": {
        "pdf_bg": "#3a3c40",
        "banner_bg": "#3d3520", "banner_fg": "#f0e6c8", "banner_border": "#6b5a2e",
        "gutter_bg": "#252526", "gutter_fg": "#6e7681", "gutter_cur": "#d4d4d4",
        "current_line": "#2a2d2e", "search_hit": "#6b5a14",
        "editor_around": "#1e1f22", "paper_bg": "#26282b", "paper_fg": "#dfe1e5",
        "ruler_margin": "#3a3d42", "ruler_fg": "#b8bcc4", "ruler_marker": "#55595f",
        "welcome_title": "#ff6e5a", "welcome_sub": "#b0b0b0",
        "muted": "#9a9a9a", "error": "#ff6b6b", "warning": "#e0b050",
        "tex_cmd": "#569cd6", "tex_section": "#d18be0", "tex_env": "#4ec9b0", "tex_brace": "#9a9a9a",
        "tex_math": "#8fd18f", "tex_comment": "#7f8c7f", "tex_arg": "#ce9178",
    },
    "dikenocracy": {
        "pdf_bg": "#1b1b22",
        "banner_bg": "#1c1910", "banner_fg": "#e4bf47", "banner_border": "#5a4a1a",
        "gutter_bg": "#0f0f12", "gutter_fg": "#5a5a6a", "gutter_cur": "#D4AF37",
        "current_line": "#17171f", "search_hit": "#5c4a12",
        "editor_around": "#0B0B0B", "paper_bg": "#16161e", "paper_fg": "#EAEAEA",
        "ruler_margin": "#24242e", "ruler_fg": "#c9a96e", "ruler_marker": "#3a3a48",
        "welcome_title": "#D4AF37", "welcome_sub": "#888888",
        "muted": "#888888", "error": "#e06a5f", "warning": "#e4bf47",
        "tex_cmd": "#D4AF37", "tex_section": "#f0d36a", "tex_env": "#7fbf8a", "tex_brace": "#5a5a6a",
        "tex_math": "#9fc3e6", "tex_comment": "#5f6070", "tex_arg": "#c9a96e",
    },
    "cyberpunk": {
        "pdf_bg": "#161b29",
        "banner_bg": "#16243a", "banner_fg": "#bfeff3", "banner_border": "#2b6f78",
        "gutter_bg": "#0e111a", "gutter_fg": "#4a5878", "gutter_cur": "#3ad6e0",
        "current_line": "#151b2a", "search_hit": "#5a2440",
        "editor_around": "#0a0c12", "paper_bg": "#121725", "paper_fg": "#d8dee9",
        "ruler_margin": "#1f2638", "ruler_fg": "#8a96b3", "ruler_marker": "#2e3a55",
        "welcome_title": "#3ad6e0", "welcome_sub": "#8a96b3",
        "muted": "#7f8aa6", "error": "#ff5c8a", "warning": "#f2c94c",
        "tex_cmd": "#3ad6e0", "tex_section": "#e0457b", "tex_env": "#f2c94c", "tex_brace": "#56647f",
        "tex_math": "#8be9b0", "tex_comment": "#56607a", "tex_arg": "#ff9e64",
    },
}

# ---------------------------------------------------------------------- палитры Qt
_PALETTES = {
    "dark": dict(window="#2b2d30", base="#1e1f22", alt="#26282b", text="#dfe1e5", button="#393b40",
                 light="#4a4d52", midlight="#3c3f44", mid="#303236", dark="#18191b", tooltip="#3c3f41",
                 placeholder="#7f848e", highlight="#2f65ca", highlight_text="#ffffff", link="#589df6",
                 visited="#b383f2", disabled="#6f737a", disabled_base="#25272a", disabled_button="#2f3134",
                 bright="#ff6b6b", caption="#2b2d30"),
    "dikenocracy": dict(window="#121212", base="#0B0B0B", alt="#16161e", text="#EAEAEA", button="#1d1d26",
                        light="#3a3a48", midlight="#2a2a38", mid="#1a1a22", dark="#050505", tooltip="#16161e",
                        placeholder="#5a5a6a", highlight="#D4AF37", highlight_text="#0B0B0B", link="#e4bf47",
                        visited="#C09B28", disabled="#5a5a6a", disabled_base="#0f0f12", disabled_button="#16161e",
                        bright="#e4bf47", caption="#0B0B0B"),
    "cyberpunk": dict(window="#141826", base="#0d0f17", alt="#121725", text="#d8dee9", button="#1c2336",
                      light="#2e3a55", midlight="#26304a", mid="#1a2032", dark="#07080d", tooltip="#1a2134",
                      placeholder="#56607a", highlight="#1f6f7a", highlight_text="#ffffff", link="#3ad6e0",
                      visited="#e0457b", disabled="#4f5873", disabled_base="#10131c", disabled_button="#161b29",
                      bright="#e0457b", caption="#0d0f17"),
}

# ---------------------------------------------------------------------- таблицы стилей
_QSS_DIKENOCRACY = """
QToolTip { color: #EAEAEA; background: #16161e; border: 1px solid #D4AF37; padding: 3px; }
QMainWindow::separator { background: #2a2a38; width: 1px; height: 1px; }
QMenuBar { background: #0B0B0B; color: #EAEAEA; border-bottom: 1px solid #2a2a38; }
QMenuBar::item { padding: 4px 10px; background: transparent; }
QMenuBar::item:selected { background: #1d1a10; color: #e4bf47; border-radius: 3px; }
QMenuBar::item:disabled { color: #5a5a6a; }
QMenu { background: #121212; color: #EAEAEA; border: 1px solid #3a3320; padding: 3px; }
QMenu::item { padding: 5px 26px 5px 22px; border-radius: 3px; }
QMenu::item:selected { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #2e2816, stop:1 #221d10);
    color: #f0d36a; }
QMenu::item:disabled { color: #5a5a6a; }
QMenu::separator { height: 1px; background: #2a2a38; margin: 4px 8px; }
QToolBar { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #17171d, stop:1 #101014);
    border: none; border-bottom: 1px solid #22222c; spacing: 2px; padding: 2px; }
QToolBar::separator { background: #2a2a38; width: 1px; margin: 4px 4px; }
QStatusBar { background: #0B0B0B; color: #888888; border-top: 1px solid #2a2a38; }

/* raised Windows XP-style buttons - gold */
QPushButton {
    color: #1a1406; font-weight: 600; padding: 4px 16px; min-height: 18px;
    border: 1px solid #7a6118; border-radius: 5px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #fbeaa8, stop:0.08 #f3d87a, stop:0.5 #e2bd4a, stop:0.52 #d4af37, stop:1 #b8922a);
}
QPushButton:hover {
    border-color: #a8862a;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #fff2c4, stop:0.08 #f8e193, stop:0.5 #ebc95a, stop:0.52 #dfba45, stop:1 #c49e30);
}
QPushButton:pressed, QPushButton:checked {
    padding-top: 5px; padding-bottom: 3px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #a8862a, stop:0.15 #c49e30, stop:1 #e4bf47);
}
QPushButton:default { border: 1px solid #4a3a0e; }
QPushButton:focus { border: 1px solid #fff2c4; }
QPushButton:disabled { color: #5a5a6a; border-color: #2a2a38;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1d1d26, stop:1 #16161e); }

QToolButton { color: #EAEAEA; border: 1px solid transparent; border-radius: 4px; padding: 3px 5px; }
QToolButton:hover { border: 1px solid #5a4a1a;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #34301f, stop:0.5 #24211a, stop:1 #1b1913); }
QToolButton:pressed { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #15130d, stop:1 #2a2516); }
QToolButton:checked { color: #1a1406; border: 1px solid #7a6118;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #f8e193, stop:0.5 #e2bd4a, stop:0.52 #d4af37, stop:1 #b8922a); }
QToolButton:disabled { color: #4a4a58; }

QTabWidget::pane { border: 1px solid #2a2a38; top: -1px; }
QTabBar::tab { color: #888888; background: #121212; border: 1px solid #2a2a38; border-bottom: none;
    padding: 5px 12px; margin-right: 2px; border-top-left-radius: 4px; border-top-right-radius: 4px; }
QTabBar::tab:selected { color: #EAEAEA; border-top: 2px solid #D4AF37;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #22222c, stop:1 #16161e); }
QTabBar::tab:hover:!selected { color: #e4bf47; }

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    selection-background-color: #D4AF37; selection-color: #0B0B0B; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #D4AF37; border-radius: 3px; }

QScrollBar:vertical { background: #0B0B0B; width: 12px; margin: 0; }
QScrollBar:horizontal { background: #0B0B0B; height: 12px; margin: 0; }
QScrollBar::handle { background: #2a2a38; border-radius: 5px; margin: 2px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: #8a6d1a; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QHeaderView::section { background: #16161e; color: #888888; border: none; border-right: 1px solid #2a2a38; padding: 4px; }
QGroupBox { border: 1px solid #2a2a38; border-radius: 4px; margin-top: 10px; }
QGroupBox::title { color: #D4AF37; subcontrol-origin: margin; left: 8px; padding: 0 4px; }
QProgressBar { border: 1px solid #2a2a38; border-radius: 4px; text-align: center; background: #0B0B0B; }
QProgressBar::chunk { border-radius: 3px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #f3d87a, stop:1 #b8922a); }
QSplitter::handle { background: #16161e; }
"""

_QSS_CYBERPUNK = """
QToolTip { color: #d8dee9; background: #1a2134; border: 1px solid #2b6f78; padding: 3px; }
QMainWindow::separator { background: #222b42; width: 1px; height: 1px; }
QMenuBar { background: #0d0f17; color: #c9d2e3; border-bottom: 1px solid #1f2a40; }
QMenuBar::item { padding: 4px 10px; background: transparent; }
QMenuBar::item:selected { background: #16243a; color: #3ad6e0; border-radius: 2px; }
QMenuBar::item:disabled { color: #4f5873; }
QMenu { background: #121725; color: #d8dee9; border: 1px solid #26304a; padding: 3px; }
QMenu::item { padding: 5px 26px 5px 22px; border-left: 2px solid transparent; }
QMenu::item:selected { background: #18263a; color: #3ad6e0; border-left: 2px solid #e0457b; }
QMenu::item:disabled { color: #4f5873; }
QMenu::separator { height: 1px; background: #222b42; margin: 4px 8px; }
QToolBar { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #161b2b, stop:1 #10131e);
    border: none; border-bottom: 1px solid #1f2a40; spacing: 2px; padding: 2px; }
QToolBar::separator { background: #26304a; width: 1px; margin: 4px 4px; }
QStatusBar { background: #0d0f17; color: #7f8aa6; border-top: 1px solid #1f2a40; }

/* raised buttons: steel gradient, cyan edge, magenta accent when pressed */
QPushButton {
    color: #e6f7f8; padding: 4px 16px; min-height: 18px;
    border: 1px solid #2b6f78; border-bottom: 2px solid #1b4a52; border-radius: 4px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #2e3d5a, stop:0.08 #273550, stop:0.5 #1c2740, stop:0.52 #182136, stop:1 #141b2c);
}
QPushButton:hover { border-color: #3ad6e0; border-bottom-color: #2b8f99; color: #ffffff;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #34466a, stop:0.5 #213050, stop:0.52 #1c2843, stop:1 #172036); }
QPushButton:pressed, QPushButton:checked { padding-top: 5px; padding-bottom: 3px;
    border-bottom: 2px solid #e0457b;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #10162a, stop:1 #1f2a44); }
QPushButton:default { border-color: #3ad6e0; }
QPushButton:disabled { color: #4f5873; border-color: #222b42;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #171c2b, stop:1 #131726); }

QToolButton { color: #d8dee9; border: 1px solid transparent; border-radius: 3px; padding: 3px 5px; }
QToolButton:hover { border: 1px solid #2b6f78;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #24324a, stop:1 #172036); }
QToolButton:pressed { background: #10162a; }
QToolButton:checked { color: #3ad6e0; border: 1px solid #2b6f78; border-bottom: 2px solid #e0457b;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1f2a44, stop:1 #141b2c); }
QToolButton:disabled { color: #3f4762; }

QTabWidget::pane { border: 1px solid #222b42; top: -1px; }
QTabBar::tab { color: #7f8aa6; background: #121725; border: 1px solid #222b42; border-bottom: none;
    padding: 5px 12px; margin-right: 2px; }
QTabBar::tab:selected { color: #e6f7f8; border-top: 2px solid #3ad6e0; background: #1a2134; }
QTabBar::tab:hover:!selected { color: #3ad6e0; }

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    selection-background-color: #1f6f7a; selection-color: #ffffff; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #3ad6e0; border-radius: 2px; }

QScrollBar:vertical { background: #0d0f17; width: 11px; margin: 0; }
QScrollBar:horizontal { background: #0d0f17; height: 11px; margin: 0; }
QScrollBar::handle { background: #26304a; border-radius: 4px; margin: 2px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: #2b8f99; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QHeaderView::section { background: #121725; color: #7f8aa6; border: none; border-right: 1px solid #222b42; padding: 4px; }
QGroupBox { border: 1px solid #222b42; border-radius: 3px; margin-top: 10px; }
QGroupBox::title { color: #3ad6e0; subcontrol-origin: margin; left: 8px; padding: 0 4px; }
QProgressBar { border: 1px solid #222b42; border-radius: 3px; text-align: center; background: #0d0f17; }
QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2b8f99, stop:1 #3ad6e0); }
QSplitter::handle { background: #121725; }
"""

_INDICATORS = {
    # тема: (рамка, фон, рамка при наведении, заливка отмеченного (верх, низ), цвет галочки)
    "dikenocracy": ("#5a4a1a", "#0B0B0B", "#D4AF37", ("#f3d87a", "#b8922a"), "#1a1406"),
    "cyberpunk": ("#2b6f78", "#0d0f17", "#3ad6e0", ("#1f2a44", "#141b2c"), "#3ad6e0"),
}


def _indicator_qss(t):
    spec = _INDICATORS.get(t)
    if not spec:
        return ""
    border, bg, hover, (top, bottom), mark = spec
    from .utils import data_dir
    d = data_dir() / "theme"
    d.mkdir(exist_ok=True)
    check = d / f"{t}_check.svg"
    dot = d / f"{t}_dot.svg"
    check.write_text("<svg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 14 14'>"
                     f"<path d='M3 7.4 L5.9 10.3 L11.2 3.9' fill='none' stroke='{mark}' stroke-width='2.2' "
                     "stroke-linecap='round' stroke-linejoin='round'/></svg>", encoding="utf-8")
    dot.write_text("<svg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 14 14'>"
                   f"<circle cx='7' cy='7' r='3' fill='{mark}'/></svg>", encoding="utf-8")
    cu, du = check.as_posix(), dot.as_posix()
    grad = f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {top}, stop:1 {bottom})"
    return f"""
QCheckBox::indicator, QTreeView::indicator, QListView::indicator, QGroupBox::indicator {{
    width: 13px; height: 13px; border: 1px solid {border}; border-radius: 3px; background: {bg}; }}
QCheckBox::indicator:hover, QTreeView::indicator:hover {{ border-color: {hover}; }}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QListView::indicator:checked,
QGroupBox::indicator:checked {{ background: {grad}; border-color: {hover}; image: url("{cu}"); }}
QCheckBox::indicator:disabled {{ border-color: #333; background: transparent; }}
QRadioButton::indicator {{ width: 13px; height: 13px; border: 1px solid {border}; border-radius: 7px; background: {bg}; }}
QRadioButton::indicator:checked {{ background: {grad}; border-color: {hover}; image: url("{du}"); }}
QMenu::indicator {{ width: 13px; height: 13px; left: 4px; border: 1px solid {border}; border-radius: 3px; background: {bg}; }}
QMenu::indicator:checked {{ background: {grad}; border-color: {hover}; image: url("{cu}"); }}
"""


_QSS = {
    "dark": "QToolTip { color: #dfe1e5; background: #3c3f41; border: 1px solid #555; }",
    "dikenocracy": _QSS_DIKENOCRACY,
    "cyberpunk": _QSS_CYBERPUNK,
}

_system_palette = None
_system_font = None
_filter = None


def current_theme():
    t = settings().value("ui/theme", "system")
    return t if t in THEMES else "system"


def _effective():
    """Тема, которой реально рисуется интерфейс ("system" -> light/dark)."""
    t = current_theme()
    if t != "system":
        return t
    pal = _system_palette or QApplication.palette()
    return "dark" if pal.color(QPalette.Window).lightness() < 128 else "light"


def is_dark():
    return _effective() in DARK_THEMES


def color(key):
    t = _effective()
    return _COLORS.get(t, _COLORS["dark" if t in DARK_THEMES else "light"])[key]


def qcolor(key):
    return QColor(color(key))


def _palette(spec):
    p = QPalette()
    c = {k: QColor(v) for k, v in spec.items()}
    p.setColor(QPalette.Window, c["window"])
    p.setColor(QPalette.WindowText, c["text"])
    p.setColor(QPalette.Base, c["base"])
    p.setColor(QPalette.AlternateBase, c["alt"])
    p.setColor(QPalette.ToolTipBase, c["tooltip"])
    p.setColor(QPalette.ToolTipText, c["text"])
    p.setColor(QPalette.PlaceholderText, c["placeholder"])
    p.setColor(QPalette.Text, c["text"])
    p.setColor(QPalette.Button, c["button"])
    p.setColor(QPalette.ButtonText, c["text"])
    p.setColor(QPalette.BrightText, c["bright"])
    p.setColor(QPalette.Light, c["light"])
    p.setColor(QPalette.Midlight, c["midlight"])
    p.setColor(QPalette.Mid, c["mid"])
    p.setColor(QPalette.Dark, c["dark"])
    p.setColor(QPalette.Shadow, QColor("#000000"))
    p.setColor(QPalette.Highlight, c["highlight"])
    p.setColor(QPalette.HighlightedText, c["highlight_text"])
    p.setColor(QPalette.Link, c["link"])
    p.setColor(QPalette.LinkVisited, c["visited"])
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, c["disabled"])
    p.setColor(QPalette.Disabled, QPalette.Base, c["disabled_base"])
    p.setColor(QPalette.Disabled, QPalette.Button, c["disabled_button"])
    return p


def dark_palette():
    return _palette(_PALETTES["dark"])


def light_palette():
    return QApplication.style().standardPalette()


def apply_theme(app=None):
    global _system_palette, _filter
    app = app or QApplication.instance()
    if _system_palette is None:
        _system_palette = QPalette(app.palette())
    t = _effective()
    if current_theme() == "system":
        app.setPalette(dark_palette() if t == "dark" else _system_palette)
    elif t == "light":
        app.setPalette(light_palette())
    else:
        app.setPalette(_palette(_PALETTES[t]))
    app.setStyleSheet(_QSS.get(t, "") + _indicator_qss(t))
    if _filter is None and sys.platform == "win32":
        _filter = _TitleBarFilter(app)
        app.installEventFilter(_filter)
    for w in app.topLevelWidgets():
        if w.isVisible():
            apply_titlebar(w, refresh=True)


# ---------------------------------------------------------------------- заголовок окна Windows
def _colorref(hexcolor):
    c = QColor(hexcolor)
    return c.red() | (c.green() << 8) | (c.blue() << 16)


def apply_titlebar(widget, refresh=False):
    """Тёмный/цветной заголовок окна (DWM). Windows 10 — светлый/тёмный, Windows 11 — цвет темы."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = wintypes.HWND(int(widget.winId()))
        dwm = ctypes.windll.dwmapi
        t = _effective()
        val = ctypes.c_int(1 if t in DARK_THEMES else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (новые и старые сборки Windows 10)
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
        spec = _PALETTES.get(t)
        default = ctypes.c_uint(0xFFFFFFFF)  # DWMWA_COLOR_DEFAULT
        if spec and t != "dark":
            cap = ctypes.c_uint(_colorref(spec["caption"]))
            txt = ctypes.c_uint(_colorref(spec["text"]))
            brd = ctypes.c_uint(_colorref(spec["highlight"] if t == "dikenocracy" else spec["light"]))
            dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), 4)  # цвет заголовка (Windows 11)
            dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(txt), 4)  # цвет текста заголовка
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(brd), 4)  # цвет рамки
        else:
            for attr in (34, 35, 36):
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(default), 4)
        if refresh:
            # Windows 10 перерисовывает заголовок только после смены состояния окна
            user32 = ctypes.windll.user32
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
            active = user32.GetForegroundWindow() == hwnd.value
            user32.SendMessageW(hwnd, 0x0086, 0 if active else 1, 0)  # WM_NCACTIVATE: перерисовать заголовок
            user32.SendMessageW(hwnd, 0x0086, 1 if active else 0, 0)
            if not widget.isMaximized() and not widget.isFullScreen():
                g = widget.geometry()
                widget.resize(g.width() + 1, g.height())
                widget.resize(g.width(), g.height())
            else:
                user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0400 | 0x0004)
    except Exception:
        pass


class _TitleBarFilter(QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Show and obj.isWidgetType() and obj.isWindow() \
                and obj.windowType() in (Qt.Window, Qt.Dialog):
            apply_titlebar(obj)
        return False


# ---------------------------------------------------------------------- шрифт
def apply_font(app=None):
    global _system_font
    app = app or QApplication.instance()
    if _system_font is None:
        _system_font = QFont(app.font())
    s = settings()
    fam = s.value("ui/font_family", "")
    size = s.value("ui/font_size", 0, type=float)
    f = QFont(_system_font)
    if fam:
        f.setFamily(fam)
    if size and size > 0:
        f.setPointSizeF(size)
    app.setFont(f)


def system_font():
    return QFont(_system_font) if _system_font is not None else QApplication.font()


def banner_style():
    return (f"background:{color('banner_bg')}; color:{color('banner_fg')}; padding:6px 10px;"
            f"border-bottom:1px solid {color('banner_border')}")
