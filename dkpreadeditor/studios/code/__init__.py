# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code Studio (Phase 2, DKP-DEV-002.02): редактор исходного кода и папка проекта.

* Файлы исходного кода (формат ``source``, ``core/formats.py``) открываются во вкладке ``CodeTab``.
* Меню «Код»: новый файл, открыть папку проекта (дерево — панель «Файлы»), открыть текущий
  документ как код, сравнить с сохранённым, перейти к строке, комментарий. Все действия — команды
  реестра (ADR-0003).
* Панель «Файлы» в режиме проекта закреплена на папке проекта и не следует за активной вкладкой;
  контекстное меню: новый файл, новая папка, переименовать, удалить (в корзину), открыть как код.
* Языковые серверы (LSP, 2D): ошибки и предупреждения в тексте и в панели «Проблемы»,
  подсказки, переход к определению (F12), дополнение — ``lsp.LspManager``.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QDir, QFile, Qt
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox

from ...core.schema import object_schema
from ...i18n import _t
from ...shell.commands_ui import ensure_command
from ...utils import APP_NAME, settings
from . import languages
from .lsp import LspManager
from .tab import CodeTab

__all__ = ["CodeStudio", "CodeTab", "folder_problem", "languages"]


def folder_problem(folder):
    """Почему папку нельзя открыть как проект (пустая строка — можно): нет такой папки, нет доступа."""
    if not os.path.isdir(folder):
        return _t("папки нет")
    try:
        with os.scandir(folder) as it:
            next(it, None)           # чтение содержимого: дерево файлов, Git и агент работают с ним
    except OSError as e:
        return _t("нет доступа: ") + (e.strerror or str(e))
    return ""


class CodeStudio:
    def __init__(self, window):
        self.win = window
        self.project_root = None
        self.lsp = LspManager(window)
        self.problems = None

    def init_panels(self):
        """Панель «Проблемы» — внизу, рядом с терминалом (после создания остальных панелей)."""
        from .problems import ProblemsPanel
        self.problems = ProblemsPanel(self)
        self.win.addDockWidget(Qt.BottomDockWidgetArea, self.problems)
        term = getattr(getattr(self.win, "terminal", None), "panel", None)
        if term is not None:
            self.win.tabifyDockWidget(term, self.problems)
        self.problems.hide()

    def toggle_problems(self, on=None):
        if self.problems is None:
            return False
        on = self.problems.isHidden() if on is None else on
        self.problems.setVisible(on)
        if on:
            self.problems.raise_()
            self.problems.refresh()
        return on

    def shutdown(self):
        self.lsp.shutdown()

    # ------------------------------------------------ открытие
    def open_file(self, path):
        path = os.path.abspath(path)
        existing = self._open_tab_for(path, exact=True)
        if existing is not None and getattr(existing, "tab_kind", "") == "code":
            self.win.tabs.setCurrentWidget(existing)
            return existing
        try:
            tab = CodeTab.open_file(self.win, path)
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Не удалось открыть документ:\n{e}"))
            return None
        tab = self.win.add_text_tab(tab)
        tab.lsp_attach()
        debug = getattr(self.win, "debug", None)
        if debug is not None:
            debug.apply_to(tab)  # точки останова файла и строка остановки отладки
        return tab

    def new_file(self, language_id=None, project_root=None):
        """Новая несохранённая вкладка кода; ``project_root`` — папка, которую предложит «Сохранить как»."""
        lang = language_id or settings().value("code/last_language", "python")
        tab = CodeTab.new_document(self.win, language_id=lang)
        tab.project_root = project_root or self.project_root
        return self.win.add_text_tab(tab)

    def open_as_code(self):
        """Переоткрыть текущий текстовый документ (Markdown, HTML, текст) в редакторе кода."""
        tab = self.win.ctab
        path = getattr(tab, "path", None)
        if tab is None or not path or getattr(tab, "tab_kind", "") == "code":
            return None
        if tab.modified:
            QMessageBox.information(self.win, APP_NAME, _t("Сначала сохраните документ."))
            return None
        for k in range(self.win.tabs.count()):
            if self.win.tabs.widget(k) is tab:
                self.win.close_tab(k)
                break
        return self.open_file(path)

    # ------------------------------------------------ папка проекта
    def open_folder(self, folder=None, workspace=None):
        """Открыть папку проекта. Действие пользователя (выбор в диалоге) — одна транзакция (S-28 §2):
        выбор, проверка доступа, привязка рабочей области, затем терминал, Git, агент и новая вкладка
        кода. Отмена или ошибка доступа ничего не меняют. ``workspace`` — показать рабочую среду
        (по умолчанию — только при выборе в диалоге; вызов из кода меняет только папку проекта)."""
        if workspace is None:
            workspace = not folder
        if not folder:
            start = self.project_root or settings().value("code/project_root", "") or settings().value("last_dir", "")
            folder = QFileDialog.getExistingDirectory(self.win, _t("Открыть папку проекта"), start)
        if not folder:
            return None
        folder = os.path.abspath(folder)
        problem = folder_problem(folder)
        if problem:
            QMessageBox.warning(self.win, APP_NAME, _t(f"Не удалось открыть папку проекта «{folder}»: ") + problem)
            return None
        previous = self.project_root
        devspace = getattr(self.win, "devspace", None)
        if workspace and previous and devspace is not None:
            devspace.save_layout(previous)   # раскладка прежнего проекта — до смены
        self.project_root = folder
        settings().setValue("code/project_root", self.project_root)
        self._sync_workspace()
        files = self.win.workspace.files
        files.pin_root(self.project_root)
        files.show()
        if workspace and devspace is not None:
            devspace.open_project(self.project_root, previous)
        else:
            files.raise_()
        self.win.status.showMessage(_t(f"Папка проекта: {self.project_root}"), 6000)
        return self.project_root

    def close_folder(self):
        self.project_root = None
        settings().remove("code/project_root")
        self._sync_workspace()
        self.win.workspace.files.pin_root(None)

    def _sync_workspace(self):
        """Папка проекта — рабочая область ``project`` (контракт 7)."""
        core = getattr(self.win, "core", None)
        if core is not None:
            core.workspaces.set_project(self.project_root)

    def find_in_project(self, query=""):
        tab = self.win.ctab
        root = self.project_root or (os.path.dirname(tab.path) if getattr(tab, "path", None) else None)
        if not root:
            QMessageBox.information(self.win, APP_NAME, _t("Откройте папку проекта (Код → Открыть папку проекта…)."))
            return None
        from .search import ProjectSearchDialog
        dlg = ProjectSearchDialog(self, root)
        sel = query or (tab.editor.textCursor().selectedText() if tab is not None and hasattr(tab, "editor") else "")
        if sel and "\u2029" not in sel:
            dlg.query.setText(sel)
        self._search = dlg
        dlg.show()
        dlg.query.setFocus()
        return dlg

    # ------------------------------------------------ действия над текущей вкладкой
    def _code_tab(self):
        tab = self.win.ctab
        return tab if getattr(tab, "tab_kind", "") == "code" else None

    def diff_with_saved(self):
        tab = self._code_tab()
        return tab.show_diff_with_saved() if tab else None

    def go_to_line(self):
        tab = self._code_tab()
        if tab:
            tab.ask_go_to_line()

    def toggle_comment(self):
        tab = self._code_tab()
        return tab.editor.toggle_comment() if tab else False

    def go_to_definition(self):
        tab = self._code_tab()
        return bool(tab.editor.go_to_definition()) if tab else False

    def set_lsp_enabled(self, on):
        self.lsp.set_enabled(on)
        if not on and self.problems is not None:
            self.problems.refresh()
        return bool(on)

    def restart_lsp(self):
        if not self.lsp.enabled:
            self.lsp.set_enabled(True)
            self.act_lsp.setChecked(True)
        tabs = self.lsp.restart()
        self.win.status.showMessage(_t(f"Языковые серверы перезапущены: подключено вкладок — {len(tabs)}"), 6000)
        return len(tabs)

    def diagnostics(self, path=None):
        """Проблемы открытых файлов (для скриптов и агентов); ``path`` — только один файл."""
        return self.lsp.all_problems(os.path.abspath(path) if path else None)

    def build_menu(self, menubar):
        A = self.win._act
        C = ("tab.code",)
        self.act_new = A(_t("Новый файл кода"), None, "Ctrl+Alt+N", cmd="code.new_file", perms={"ui", "write"},
                         run=lambda mw, p: mw.code.new_file() is not None)
        self.act_open_folder = A(_t("Открыть папку проекта…"), None, "Ctrl+K", cmd="code.open_folder",
                                 perms={"ui", "read"}, run=lambda mw, p: mw.code.open_folder() is not None)
        self.act_close_folder = A(_t("Закрыть папку проекта"), None, cmd="code.close_folder", perms={"ui"},
                                  run=lambda mw, p: mw.code.close_folder())
        self.act_dev_workspace = getattr(getattr(self.win, "devspace", None), "action", None)
        self.act_find = A(_t("Найти в проекте…"), None, "Ctrl+Shift+F", cmd="code.find_in_project",
                          perms={"ui", "read"}, run=lambda mw, p: mw.code.find_in_project() is not None)
        self.act_as_code = A(_t("Открыть как код"), None, cmd="code.open_as_code", context=("tab.document",),
                             perms={"ui", "read"}, run=lambda mw, p: mw.code.open_as_code() is not None)
        self.act_diff = A(_t("Сравнить с сохранённым"), None, "Ctrl+Alt+D", cmd="code.diff_saved", context=C,
                          perms={"ui", "read"}, run=lambda mw, p: mw.code.diff_with_saved() is not None)
        self.act_goto = A(_t("Перейти к строке…"), None, cmd="code.go_to_line", context=C, perms={"ui"},
                          run=lambda mw, p: mw.code.go_to_line())
        self.act_comment = A(_t("Закомментировать строки"), None, cmd="code.toggle_comment", context=C,
                             perms={"write"}, run=lambda mw, p: mw.code.toggle_comment())
        self.act_definition = A(_t("Перейти к определению"), None, "F12", cmd="code.go_to_definition", context=C,
                                perms={"ui", "read"}, run=lambda mw, p: mw.code.go_to_definition())
        self.act_problems = A(_t("Панель «Проблемы»"), None, "Ctrl+Alt+M", cmd="code.problems", perms={"ui"},
                              run=lambda mw, p: mw.code.toggle_problems())
        E = lambda mw: mw.ctab.editor   # noqa: E731 — редактор активной вкладки кода
        self.act_fold = A(_t("Свернуть блок"), None, "Ctrl+Shift+[", cmd="code.fold", context=C, perms={"ui"},
                          run=lambda mw, p: E(mw).fold())
        self.act_unfold = A(_t("Развернуть блок"), None, "Ctrl+Shift+]", cmd="code.unfold", context=C, perms={"ui"},
                            run=lambda mw, p: E(mw).unfold())
        self.act_fold_all = A(_t("Свернуть все блоки"), None, cmd="code.fold_all", context=C, perms={"ui"},
                              run=lambda mw, p: E(mw).fold_all() >= 0)
        self.act_unfold_all = A(_t("Развернуть все блоки"), None, cmd="code.unfold_all", context=C, perms={"ui"},
                                run=lambda mw, p: E(mw).unfold_all() >= 0)
        # сочетания мультикурсора обрабатывает сам редактор (в фокусе он забирает их у меню)
        self.act_cursor_up = A(_t("Добавить курсор выше (Ctrl+Alt+↑)"), None, cmd="code.add_cursor_above", context=C,
                               perms={"ui"}, run=lambda mw, p: E(mw).add_cursor_vertical(-1))
        self.act_cursor_down = A(_t("Добавить курсор ниже (Ctrl+Alt+↓)"), None, cmd="code.add_cursor_below",
                                 context=C, perms={"ui"}, run=lambda mw, p: E(mw).add_cursor_vertical(1))
        self.act_next_occ = A(_t("Выделить следующее вхождение (Ctrl+D)"), None, cmd="code.add_next_occurrence",
                              context=C, perms={"ui"}, run=lambda mw, p: E(mw).add_next_occurrence())
        self.act_all_occ = A(_t("Выделить все вхождения (Ctrl+Shift+L)"), None, cmd="code.select_all_occurrences",
                             context=C, perms={"ui"}, run=lambda mw, p: E(mw).select_all_occurrences() > 0)
        self.act_clear_cursors = A(_t("Снять дополнительные курсоры (Esc)"), None, cmd="code.clear_cursors", context=C,
                                   perms={"ui"}, run=lambda mw, p: E(mw).clear_cursors() or True)
        self.act_lsp = A(_t("Языковые серверы (LSP)"), None, checkable=True, cmd="code.lsp_enabled", perms={"ui"},
                         run=lambda mw, p: mw.code.set_lsp_enabled(p["on"]))
        self.act_lsp.setChecked(self.lsp.enabled)
        self.act_lsp_restart = A(_t("Перезапустить языковые серверы"), None, cmd="code.lsp_restart", perms={"ui"},
                                 run=lambda mw, p: mw.code.restart_lsp())
        ensure_command("code.diagnostics", _t("Проблемы в открытых файлах кода"),
                       lambda mw, p: mw.code.diagnostics(p.get("path")), permissions={"read"}, category="Code",
                       result={"type": "array"},
                       description=_t("Ошибки и предупреждения языковых серверов: файл, строка, колонка, "
                                      "серьёзность, сообщение"),
                       params=object_schema({"path": {"type": "string"}}))
        m = menubar.addMenu(_t("&Код"))
        for a in (self.act_new, self.act_open_folder, self.act_close_folder, self.act_dev_workspace, self.act_find, None,
                  self.act_as_code, None,
                  self.act_diff, self.act_goto, self.act_comment, None, self.act_definition, self.act_problems,
                  self.act_lsp, self.act_lsp_restart):
            m.addSeparator() if a is None else m.addAction(a)
        sub = m.addMenu(_t("Сворачивание и курсоры"))
        for a in (self.act_fold, self.act_unfold, self.act_fold_all, self.act_unfold_all, None, self.act_cursor_up,
                  self.act_cursor_down, self.act_next_occ, self.act_all_occ, self.act_clear_cursors):
            sub.addSeparator() if a is None else sub.addAction(a)
        return m

    # ------------------------------------------------ контекстное меню панели «Файлы»
    def files_menu(self, files_dock, pos):
        idx = files_dock.source_index(files_dock.tree.indexAt(pos))
        path = files_dock.model.filePath(idx) if idx.isValid() else (files_dock.root or "")
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        m = QMenu(files_dock)
        if os.path.isfile(path):
            m.addAction(_t("Открыть"), lambda: self.win.open_path(path))
            m.addAction(_t("Открыть как код"), lambda: self.open_file(path))
            m.addSeparator()
        if folder:
            m.addAction(_t("Новый файл…"), lambda: self._new_entry(folder, False))
            m.addAction(_t("Новая папка…"), lambda: self._new_entry(folder, True))
        if idx.isValid():
            m.addAction(_t("Переименовать…"), lambda: self._rename(path))
            m.addAction(_t("Удалить в корзину"), lambda: self._trash(path))
        m.exec(files_dock.tree.viewport().mapToGlobal(pos))

    def _new_entry(self, folder, is_dir):
        name, ok = QInputDialog.getText(self.win, _t("Новая папка") if is_dir else _t("Новый файл"), _t("Имя:"))
        name = (name or "").strip()
        if not ok or not name or any(ch in name for ch in '\\/:*?"<>|') or name in (".", ".."):
            return None
        target = os.path.join(folder, name)
        if os.path.exists(target):
            QMessageBox.warning(self.win, APP_NAME, _t("Файл или папка с таким именем уже существует."))
            return None
        if is_dir:
            os.makedirs(target)
            return target
        with open(target, "x", encoding="utf-8"):
            pass  # пустой новый файл; «x» — не перезаписывает существующий
        self.open_file(target)
        return target

    def _rename(self, path):
        name, ok = QInputDialog.getText(self.win, _t("Переименовать"), _t("Новое имя:"), text=os.path.basename(path))
        name = (name or "").strip()
        if not ok or not name or name == os.path.basename(path) or any(ch in name for ch in '\\/:*?"<>|'):
            return None
        target = os.path.join(os.path.dirname(path), name)
        if os.path.exists(target):
            QMessageBox.warning(self.win, APP_NAME, _t("Файл или папка с таким именем уже существует."))
            return None
        if self._open_tab_for(path) is not None:
            QMessageBox.information(self.win, APP_NAME, _t("Сначала закройте вкладку этого файла."))
            return None
        # переименование, а не запись содержимого; существующая цель уже проверена выше
        if not QDir().rename(path, target):
            QMessageBox.warning(self.win, APP_NAME, _t("Не удалось переименовать."))
            return None
        return target

    def _trash(self, path):
        if self._open_tab_for(path) is not None:
            QMessageBox.information(self.win, APP_NAME, _t("Сначала закройте вкладку этого файла."))
            return False
        if QMessageBox.question(self.win, APP_NAME, _t(f"Переместить в корзину?\n{path}")) != QMessageBox.Yes:
            return False
        ok = QFile.moveToTrash(path)
        ok = ok[0] if isinstance(ok, tuple) else ok
        if not ok:
            QMessageBox.warning(self.win, APP_NAME, _t("Не удалось переместить в корзину."))
        return bool(ok)

    def _open_tab_for(self, path, exact=False):
        p = os.path.normcase(os.path.abspath(path))
        for k in range(self.win.tabs.count()):
            t = self.win.tabs.widget(k)
            tp = getattr(t, "path", None)
            if not tp:
                continue
            tp = os.path.normcase(os.path.abspath(tp))
            if tp == p or (not exact and tp.startswith(p + os.sep)):
                return t
        return None
