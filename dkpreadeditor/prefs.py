# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно настроек: общие, интерфейс (язык, тема, шрифт), панели инструментов."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog, QTabWidget, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLineEdit, QComboBox, QCheckBox,
    QFontComboBox, QDoubleSpinBox, QSpinBox, QLabel, QDialogButtonBox, QTreeWidget, QTreeWidgetItem, QPushButton,
    QApplication)

from . import theme
from .toolbars import REGISTRY, KIND_TITLES
from .utils import settings, author_name
from .i18n import _t

LANGUAGES = [("ru", _t("Русский")), ("en", "English"), ("he", "עברית")]


class PreferencesDialog(QDialog):
    def __init__(self, parent=None, page=0):
        super().__init__(parent)
        self.setWindowTitle(_t("Настройки"))
        self.resize(620, 560)
        s = settings()
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        # ---------------- общие
        g = QWidget()
        f = QFormLayout(g)
        self.author = QLineEdit(author_name())
        self.zoom = QComboBox()
        self.zoom_values = ["width", "page", "100"]
        self.zoom.addItems([_t("По ширине"), _t("Страница целиком"), "100%"])
        cur = s.value("default_zoom", "width")
        cur = {_t("По ширине"): "width", _t("Страница целиком"): "page", "100%": "100"}.get(cur, cur)
        self.zoom.setCurrentIndex(self.zoom_values.index(cur) if cur in self.zoom_values else 0)
        self.restore = QCheckBox(_t("Открывать документ на последней просмотренной странице"))
        self.restore.setChecked(s.value("restore_page", True, type=bool))
        f.addRow(_t("Имя автора комментариев:"), self.author)
        f.addRow(_t("Масштаб PDF при открытии:"), self.zoom)
        f.addRow(self.restore)
        f.addRow(QLabel(""))
        # автосохранение по сроку после первого несохранённого изменения (S-15)
        self.autosave = QCheckBox(_t("Автосохранение изменений"))
        self.autosave.setChecked(s.value("autosave/enabled", True, type=bool))
        f.addRow(self.autosave)
        self.interval = QSpinBox()
        self.interval.setRange(1, 120)
        self.interval.setSuffix(_t(" мин"))
        self.interval.setValue(s.value("autosave/interval_min", 5, type=int))
        f.addRow(_t("Сохранять через (после первого изменения):"), self.interval)
        self.show_counter = QCheckBox(_t("Показывать счётчик несохранённых изменений"))
        self.show_counter.setChecked(s.value("autosave/show_counter", True, type=bool))
        f.addRow(self.show_counter)
        self.show_after = QSpinBox()
        self.show_after.setRange(0, 119)
        self.show_after.setSuffix(_t(" мин"))
        self.show_after.setValue(s.value("autosave/show_after_min", 2, type=int))
        f.addRow(_t("Показывать счётчик через:"), self.show_after)
        self.recovery = QCheckBox(_t("Восстанавливать несохранённые документы после аварийного завершения"))
        self.recovery.setChecked(s.value("recovery/enabled", True, type=bool))
        f.addRow(self.recovery)
        self.hist = QCheckBox(_t("Вести историю изменений (файл .dkp-history.sqlite в папке проекта)"))
        self.hist.setChecked(s.value("history/enabled", True, type=bool))
        f.addRow(self.hist)
        self.keep = QSpinBox()
        self.keep.setRange(5, 5000)
        self.keep.setValue(s.value("history/max_versions", 200, type=int))
        f.addRow(_t("Хранить версий каждого файла:"), self.keep)
        note = QLabel(_t("Папка проекта — папка, из которой открыт файл (можно сменить: Файл → Папка проекта…). "
                         "Откат к прежней версии: Файл → История изменений… (Ctrl+Alt+Z)."))
        note.setWordWrap(True)
        f.addRow(note)
        self.tabs.addTab(g, _t("Общие"))

        # ---------------- интерфейс
        ui = QWidget()
        f2 = QFormLayout(ui)
        self.lang = QComboBox()
        for code, name in LANGUAGES:
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(s.value("ui/language", "ru"))))
        f2.addRow(_t("Язык интерфейса:"), self.lang)
        f2.addRow("", QLabel(_t("<small>Язык меняется после перезапуска программы.</small>")))
        self.theme = QComboBox()
        for t in theme.THEMES:
            self.theme.addItem(theme.THEME_TITLES[t], t)
        self.theme.setCurrentIndex(max(0, self.theme.findData(theme.current_theme())))
        f2.addRow(_t("Цветовая тема:"), self.theme)
        self.dark_paper = QCheckBox(_t("Тёмный лист в редакторе документов (при тёмной теме)"))
        self.dark_paper.setChecked(s.value("ui/dark_paper", True, type=bool))
        f2.addRow("", self.dark_paper)
        sysf = theme.system_font()
        self.font_default = QCheckBox(_t("Системный шрифт"))
        fam = s.value("ui/font_family", "")
        self.font_default.setChecked(not fam)
        self.font = QFontComboBox()
        self.font.setCurrentFont(QFont(fam or sysf.family()))
        self.font.setEnabled(bool(fam))
        self.font_default.toggled.connect(lambda on: self.font.setEnabled(not on))
        row = QHBoxLayout()
        row.addWidget(self.font, 1)
        row.addWidget(self.font_default)
        f2.addRow(_t("Шрифт интерфейса:"), row)
        self.size = QDoubleSpinBox()
        self.size.setRange(6, 28)
        self.size.setSingleStep(0.5)
        self.size.setDecimals(1)
        self.size.setSuffix(_t(" пт"))
        self.size.setValue(s.value("ui/font_size", 0, type=float) or sysf.pointSizeF() or 9)
        f2.addRow(_t("Размер шрифта:"), self.size)
        self.preview = QLabel(_t("Пример текста интерфейса — Interface text sample 123"))
        self.preview.setMinimumHeight(40)
        f2.addRow(_t("Образец:"), self.preview)
        for w in (self.font, self.size, self.font_default):
            sig = w.currentFontChanged if w is self.font else (w.valueChanged if w is self.size else w.toggled)
            sig.connect(self._update_preview)
        self._update_preview()
        self.tabs.addTab(ui, _t("Интерфейс"))

        # ---------------- инструменты
        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.addWidget(QLabel(_t("Отметьте инструменты, которые показывать на панелях. Скрытые инструменты "
                            "остаются доступны в меню «Инструменты» и по горячим клавишам.\n"
                            "Быстро скрыть инструмент можно и правым щелчком по панели.")))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        tl.addWidget(self.tree, 1)
        b = QPushButton(_t("Показать всё"))
        b.clicked.connect(self._show_all)
        tl.addWidget(b, 0, Qt.AlignLeft)
        self._fill_tree()
        self.tabs.addTab(tw, _t("Инструменты"))

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.Apply)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        bb.button(QDialogButtonBox.Apply).clicked.connect(self.apply)
        lay.addWidget(bb)
        self.tabs.setCurrentIndex(page)
        self.language_changed = False

    def _update_preview(self, *_):
        f = QFont(theme.system_font() if self.font_default.isChecked() else self.font.currentFont())
        f.setPointSizeF(self.size.value())
        self.preview.setFont(f)

    def _fill_tree(self):
        self.tree.clear()
        hidden, bars = REGISTRY.hidden_ids(), REGISTRY.hidden_bars()
        for kind, items in REGISTRY.catalog().items():
            top = QTreeWidgetItem(self.tree, [KIND_TITLES.get(kind, kind)])
            top.setFlags(top.flags() | Qt.ItemIsUserCheckable)
            top.setCheckState(0, Qt.Unchecked if kind in bars else Qt.Checked)
            top.setData(0, Qt.UserRole, ("bar", kind))
            for gid, label in items:
                it = QTreeWidgetItem(top, [label])
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Unchecked if gid in hidden else Qt.Checked)
                it.setData(0, Qt.UserRole, ("item", gid))
        self.tree.expandAll()

    def _show_all(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            top.setCheckState(0, Qt.Checked)
            for k in range(top.childCount()):
                top.child(k).setCheckState(0, Qt.Checked)

    def apply(self):
        s = settings()
        s.setValue("author", self.author.text().strip() or author_name())
        s.setValue("default_zoom", self.zoom_values[self.zoom.currentIndex()])
        s.setValue("restore_page", self.restore.isChecked())
        s.setValue("autosave/enabled", self.autosave.isChecked())
        s.setValue("autosave/interval_min", self.interval.value())
        s.setValue("autosave/show_counter", self.show_counter.isChecked())
        s.setValue("autosave/show_after_min", min(self.show_after.value(), self.interval.value()))
        s.setValue("recovery/enabled", self.recovery.isChecked())
        s.setValue("history/enabled", self.hist.isChecked())
        s.setValue("history/max_versions", self.keep.value())
        lang = self.lang.currentData()
        if lang != s.value("ui/language", "ru"):
            self.language_changed = True
        s.setValue("ui/language", lang)
        s.setValue("ui/theme", self.theme.currentData())
        s.setValue("ui/dark_paper", self.dark_paper.isChecked())
        s.setValue("ui/font_family", "" if self.font_default.isChecked() else self.font.currentFont().family())
        sysf = theme.system_font()
        size = self.size.value()
        s.setValue("ui/font_size", 0 if abs(size - (sysf.pointSizeF() or 9)) < 0.01 else size)
        hidden, bars = set(), set()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.checkState(0) != Qt.Checked:
                bars.add(top.data(0, Qt.UserRole)[1])
            for k in range(top.childCount()):
                ch = top.child(k)
                if ch.checkState(0) != Qt.Checked:
                    hidden.add(ch.data(0, Qt.UserRole)[1])
        s.setValue("tools/hidden", sorted(hidden))
        s.setValue("tools/hidden_bars", sorted(bars))
        theme.apply_theme()
        theme.apply_font()
        REGISTRY.apply_all()
        if self.parent() is not None and hasattr(self.parent(), "refresh_theme"):
            self.parent().refresh_theme()
            self.parent().apply_autosave_settings()

    def accept(self):
        self.apply()
        super().accept()
