# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Вкладка Code Studio: файл исходного кода.

Наследует вкладку текстового документа — поэтому сохранение (атомарное, с исходной кодировкой и
концом строк), «Сохранить как», поиск и замена, отмена, печать, история версий, автосохранение
(S-15) и команды меню работают без отдельной реализации. Добавляет редактор кода
(``editor.CodeEdit``), подсветку синтаксиса (``highlighter``), выбор языка, сравнение с
сохранённой версией и черновики восстановления.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QComboBox, QInputDialog, QLabel, QMessageBox, QPlainTextEdit, QPushButton

from ... import officeio
from ...i18n import _t
from ...texttab import ENCODINGS, NEWLINES, TextDocTab
from ...utils import APP_NAME, settings
from . import languages
from .diff import DiffDialog, unified_diff
from .editor import CodeEdit
from .highlighter import CodeHighlighter


class CodeTab(TextDocTab):
    project_root = None   # папка проекта новой вкладки (рабочая среда разработки, S-28 §2)

    def __init__(self, main, path=None, language=None):
        self.language = language or languages.for_path(path)
        self.highlighter = None
        super().__init__(main, path, rich=False)
        self.editor.set_language(self.language)
        self.highlighter = CodeHighlighter(self.editor.document(), self.language)

    # ------------------------------------------------ протокол вкладки и панели
    def _make_editor(self):
        return CodeEdit(self)

    def toolbar_kind(self):
        return "code"

    @property
    def title(self):
        name = os.path.basename(self.path) if self.path else _t("Новый файл кода")
        return ("*" if self.modified else "") + name

    def status_text(self):
        return super().status_text() + "   |   " + self.language.name

    def refresh_theme(self):
        super().refresh_theme()
        if self.highlighter is not None:
            self.highlighter.refresh_theme()

    def _build_plain_toolbar(self):
        tb = self.toolbar
        a = self._act(_t("Перенос строк"), _t("Переносить длинные строки"), self._wrap, None, True)
        a.setChecked(settings().value("code/wrap", False, type=bool))
        self._wrap(a.isChecked())
        a = self._act(_t("Номера строк"), _t("Показывать номера строк"), self.editor.set_numbers_visible, None, True)
        a.setChecked(True)
        tb.addSeparator()
        self._act(_t("Комментарий"), _t("Закомментировать или раскомментировать строки"), self.editor.toggle_comment,
                  "Ctrl+/")
        self._act(_t("Отступ →"), _t("Увеличить отступ строк"), lambda: self.editor.indent_lines(1))
        self._act(_t("← Отступ"), _t("Уменьшить отступ строк"), lambda: self.editor.indent_lines(-1))
        self._act(_t("К строке…"), _t("Перейти к строке"), self.ask_go_to_line, "Ctrl+G")
        self._act(_t("Сравнить с сохранённым"), _t("Показать изменения относительно файла на диске"),
                  self.show_diff_with_saved)
        tb.addSeparator()
        tb.addWidget(QLabel(_t(" Язык: ")))
        self.lang_combo = QComboBox()
        for lang in languages.LANGUAGES:
            self.lang_combo.addItem(lang.name, lang.id)
        self.lang_combo.activated.connect(lambda k: self.set_language(languages.BY_ID[self.lang_combo.itemData(k)]))
        tb.addWidget(self.lang_combo)
        tb.addWidget(QLabel(_t("  Кодировка: ")))
        self.enc_combo = QComboBox()
        for name, enc in ENCODINGS:
            self.enc_combo.addItem(name, enc)
        self.enc_combo.activated.connect(self._encoding_chosen)
        tb.addWidget(self.enc_combo)
        b = QPushButton(_t("Перечитать в кодировке…"))
        b.clicked.connect(self.reload_encoding)
        tb.addWidget(b)
        tb.addWidget(QLabel(_t("  Конец строки: ")))
        self.nl_combo = QComboBox()
        for name, nl in NEWLINES:
            self.nl_combo.addItem(name, nl)
        self.nl_combo.activated.connect(self._newline_chosen)
        tb.addWidget(self.nl_combo)
        self._sync_plain_combos()

    def _wrap(self, on):
        settings().setValue("code/wrap", bool(on))
        self.editor.setLineWrapMode(QPlainTextEdit.WidgetWidth if on else QPlainTextEdit.NoWrap)

    def _sync_plain_combos(self):
        super()._sync_plain_combos()
        if hasattr(self, "lang_combo"):
            self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(self.language.id)))

    # ------------------------------------------------ язык
    def set_language(self, language):
        changed = language is not self.language
        self.language = language
        self.editor.set_language(language, languages.detect_indent(self.editor.toPlainText(), language.indent))
        if self.highlighter is not None:
            self.highlighter.set_language(language)
        self._sync_plain_combos()
        self.statusChanged.emit()
        lsp = self._lsp()
        if changed and lsp is not None:
            lsp.language_changed(self)

    # ------------------------------------------------ языковой сервер (2D)
    def _lsp(self):
        return getattr(getattr(self.main, "code", None), "lsp", None)

    def lsp_attach(self):
        lsp = self._lsp()
        return lsp.attach(self) if lsp is not None else None

    def close_document(self):
        lsp = self._lsp()
        if lsp is not None:
            lsp.detach(self)
        super().close_document()

    def save(self):
        old = self.path
        ok = super().save()
        lsp = self._lsp()
        if ok and lsp is not None and old == self.path:   # «Сохранить как» сообщает серверу сама
            lsp.saved(self)
        return ok

    # ------------------------------------------------ создание и загрузка
    @classmethod
    def new_document(cls, main, rich=False, language_id="python"):
        tab = cls(main, None, languages.BY_ID.get(language_id, languages.BY_ID["python"]))
        tab.newline = "\n"
        tab._sync_plain_combos()
        tab.editor.document().setModified(False)
        return tab

    @classmethod
    def open_file(cls, main, path):
        tab = cls(main, path)
        text, enc, nl = officeio.read_text(path)
        tab.encoding, tab.newline = enc, nl
        tab.highlighter.enabled = False  # подсветить один раз после загрузки, а не на каждый блок вставки
        tab.editor.setPlainText(text)
        tab.highlighter.enabled = len(text) <= 3_000_000
        tab.editor.set_language(tab.language, languages.detect_indent(text, tab.language.indent))
        tab.highlighter.rehighlight()
        if not tab.highlighter.enabled:
            tab.show_banner(_t("Файл очень большой: подсветка синтаксиса отключена."))
        tab._sync_plain_combos()
        tab.editor.document().setModified(False)
        tab.editor.document().clearUndoRedoStacks()
        tab.editor.moveCursor(QTextCursor.Start)
        tab.disk.remember(path)
        return tab

    # ------------------------------------------------ сохранение
    def _untitled_save_dir(self):
        """Новый файл проекта сохраняется в папку проекта (S-28 §2), а не в последнюю папку."""
        root = getattr(self, "project_root", None)
        return root if root and os.path.isdir(root) else super()._untitled_save_dir()

    def _untitled_file_name(self):
        ext = self.language.extensions[0] if self.language.extensions else ".txt"
        return _t("Без имени") + ext

    def _save_filters(self):
        lang = self.language
        own = f"{lang.name} ({' '.join('*' + e for e in lang.extensions)})" if lang.extensions else ""
        return ";;".join(x for x in (own, _t("Все файлы (*.*)")) if x)

    def save_as(self):
        old = self.path
        ok = super().save_as()
        if ok:
            lang = languages.for_path(self.path)
            if lang is not languages.TEXT and lang is not self.language:
                self.set_language(lang)
            lsp = self._lsp()
            if lsp is not None:
                lsp.saved(self, old)
        return ok

    # ------------------------------------------------ действия
    def ask_go_to_line(self):
        n, ok = QInputDialog.getInt(self, _t("Перейти к строке"), _t("Номер строки:"),
                                    self.editor.textCursor().blockNumber() + 1, 1, self.editor.blockCount())
        if ok:
            self.editor.go_to_line(n)

    def diff_with_saved(self):
        """(diff, добавлено, удалено) текущего текста относительно файла на диске."""
        if not self.path or not os.path.exists(self.path):
            return None
        saved, _, _ = officeio.read_text(self.path)
        name = os.path.basename(self.path)
        return unified_diff(saved, self.editor.toPlainText(), _t("сохранено: ") + name, _t("сейчас: ") + name)

    def show_diff_with_saved(self):
        res = self.diff_with_saved()
        if res is None:
            QMessageBox.information(self, APP_NAME, _t("Файл ещё не сохранён — сравнивать не с чем."))
            return None
        dlg = DiffDialog(self, _t("Изменения: ") + os.path.basename(self.path), *res)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        return dlg

    # ------------------------------------------------ восстановление (S-15)
    def recovery_snapshot(self):
        meta = {"studio": "code", "language": self.language.id, "title": self.title.lstrip("*"), "path": self.path,
                "format": "text", "encoding": self.encoding, "newline": self.newline, "project_root": self.project_root}
        return meta, self.editor.toPlainText()

    @classmethod
    def from_recovery(cls, main, meta, content):
        tab = cls.new_document(main, language_id=meta.get("language") or "python")
        root = meta.get("project_root")
        tab.project_root = root if isinstance(root, str) and os.path.isdir(root) else None
        tab.editor.setPlainText(content)
        tab.encoding = meta.get("encoding") or tab.encoding
        tab.newline = meta.get("newline") or tab.newline
        tab._sync_plain_combos()
        tab.editor.document().setModified(True)
        src = meta.get("path") or meta.get("title") or ""
        tab.show_banner(_t(f"Восстановлено после аварийного завершения: {src}. Документ не сохранён — "
                           "сохраните его («Сохранить как»)."))
        return tab
