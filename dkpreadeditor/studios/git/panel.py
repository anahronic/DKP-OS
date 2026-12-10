# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель «Git»: состояние, различия, подготовка, коммит, ветки, история, получение и отправка."""
from __future__ import annotations

import os

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDockWidget,
                               QHBoxLayout, QInputDialog, QLabel, QListWidget, QMenu, QMessageBox, QPlainTextEdit,
                               QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ...i18n import _t
from ...utils import APP_NAME
from ...core.git import GitError, GitRepo, find_root, git_env

_STATUS = {"M": "изменён", "A": "добавлен", "D": "удалён", "R": "переименован", "C": "скопирован",
           "U": "конфликт", "T": "тип изменён", "?": "новый"}


def _mono():
    f = QFont("Consolas", 9)
    f.setStyleHint(QFont.TypeWriter)
    return f


def _diff_view():
    from ..code.highlighter import CodeHighlighter
    from ..code.languages import BY_ID
    view = QPlainTextEdit()
    view.setReadOnly(True)
    view.setFont(_mono())
    view.setLineWrapMode(QPlainTextEdit.NoWrap)
    view._hl = CodeHighlighter(view.document(), BY_ID["diff"])
    return view


class HistoryDialog(QDialog):
    def __init__(self, panel, path=None):
        super().__init__(panel)
        self.repo = panel.repo
        self.setWindowTitle(_t("История Git") + (": " + os.path.basename(path) if path else ""))
        self.resize(1100, 680)
        lay = QVBoxLayout(self)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.commits = self.repo.log(300, path)
        for c in self.commits:
            self.list.addItem(f"{c.short}  {c.date}  {c.author}  —  {c.subject}")
        self.list.currentRowChanged.connect(self._show)
        split.addWidget(self.list)
        self.view = _diff_view()
        split.addWidget(self.view)
        split.setSizes([420, 680])
        lay.addWidget(split, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        if self.commits:
            self.list.setCurrentRow(0)

    def _show(self, row):
        if 0 <= row < len(self.commits):
            self.view.setPlainText(self.repo.show(self.commits[row].hash))
            self.view._hl.rehighlight()


class GitPanel(QDockWidget):
    changed = Signal()

    def __init__(self, studio):
        super().__init__(_t("Git"), studio.win)
        self.studio = studio
        self.setObjectName("dock.git")
        self.repo = None
        self.untrusted_root = None
        self.status = None
        self.job = None
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        self.repo_label = QLabel()
        self.repo_label.setWordWrap(True)
        lay.addWidget(self.repo_label)
        row = QHBoxLayout()
        self.init_btn = QPushButton(_t("Создать репозиторий Git…"))
        self.init_btn.setToolTip(_t("git init в папке проекта — после подтверждения"))
        self.init_btn.clicked.connect(lambda: self.studio.init_repo())
        self.trust_btn = QPushButton(_t("Доверять репозиторию…"))
        self.trust_btn.setToolTip(_t("Разрешить Git запускать программы из настроек этого репозитория"))
        self.trust_btn.clicked.connect(lambda: self.untrusted_root and self.studio.trust(self.untrusted_root))
        for b in (self.init_btn, self.trust_btn):
            b.hide()
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel(_t("Ветка:")))
        self.branch_combo = QComboBox()
        self.branch_combo.activated.connect(self._branch_chosen)
        row.addWidget(self.branch_combo, 1)
        b = QPushButton(_t("Новая…"))
        b.setToolTip(_t("Создать ветку от текущего состояния и перейти на неё"))
        b.clicked.connect(lambda: self.new_branch())
        row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        self.sync_label = QLabel()
        row.addWidget(self.sync_label, 1)
        self.net_buttons = []
        for text, op, tip in ((_t("Получить"), "fetch", _t("git fetch: узнать о новых изменениях на сервере")),
                              (_t("Забрать"), "pull", _t("git pull --ff-only: забрать изменения с сервера")),
                              (_t("Отправить"), "push", _t("git push: отправить коммиты на сервер"))):
            btn = QPushButton(text)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, o=op: self.network(o))
            row.addWidget(btn)
            self.net_buttons.append(btn)
        lay.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.show_diff(it))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree, 2)
        row = QHBoxLayout()
        for text, slot in ((_t("Подготовить всё"), self.stage_all), (_t("Убрать всё"), self.unstage_all),
                           (_t("История…"), lambda: self.show_history()), ("⟳", self.refresh)):
            btn = QPushButton(text)
            btn.clicked.connect(lambda _=False, f=slot: f())
            row.addWidget(btn)
        lay.addLayout(row)
        self.message = QPlainTextEdit()
        self.message.setPlaceholderText(_t("Сообщение коммита (Ctrl+Enter — зафиксировать)"))
        self.message.setMaximumHeight(90)
        lay.addWidget(self.message)
        QShortcut(QKeySequence("Ctrl+Return"), self.message, activated=lambda: self.commit())
        row = QHBoxLayout()
        self.amend = QCheckBox(_t("Исправить последний коммит"))
        row.addWidget(self.amend)
        row.addStretch(1)
        self.commit_btn = QPushButton(_t("Зафиксировать"))
        self.commit_btn.clicked.connect(lambda: self.commit())
        row.addWidget(self.commit_btn)
        lay.addLayout(row)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(_mono())
        self.output.setMaximumHeight(110)
        self.output.setPlaceholderText(_t("Вывод операций Git"))
        lay.addWidget(self.output)
        self.setWidget(body)
        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(lambda: self.isVisible() and not self.busy and self.refresh())
        self.visibilityChanged.connect(lambda on: (self.timer.start() if on else self.timer.stop(),
                                                   on and self.refresh()))
        self.refresh()

    # ------------------------------------------------------------------ состояние
    @property
    def busy(self):
        return self.job is not None and self.job.state() != QProcess.NotRunning

    def set_root(self, folder):
        root = find_root(folder) if folder and os.path.isdir(folder) else None
        self.repo = GitRepo(root) if root else None
        self.refresh()
        return self.repo

    def _blank(self, text):
        self.repo_label.setText(text)
        self.status = None
        self.tree.clear()
        self.branch_combo.clear()
        self.sync_label.clear()
        for w in (*self.net_buttons, self.commit_btn):
            w.setEnabled(False)

    def refresh(self):
        if self.repo is None:
            self.set_root_from_project(refresh=False)
        project = getattr(getattr(self.studio.win, "code", None), "project_root", None)
        self.init_btn.setVisible(self.repo is None and bool(project) and os.path.isdir(project))
        self.trust_btn.hide()
        if self.repo is None:
            self._blank(_t("Папка проекта не в репозитории Git. Создайте репозиторий кнопкой ниже или откройте "
                           "папку репозитория (Код → Открыть папку проекта…).") if self.init_btn.isVisible() else
                        _t("Папка проекта не в репозитории Git. Откройте папку проекта "
                           "(Код → Открыть папку проекта…)."))
            return None
        keys = self.studio.untrusted_keys(self.repo.root)
        if keys:
            # фильтры и внешние различия из чужой папки .git не исполняются без решения пользователя
            self.trust_btn.show()
            self.untrusted_root, root = self.repo.root, self.repo.root
            self.repo = None   # действия панели недоступны: каждое проверяет self.repo
            self._blank(f"<b>{os.path.basename(root)}</b> — {root}<br>" +
                        _t("Настройки репозитория запускают внешние программы при чтении состояния (") +
                        ", ".join(keys) + _t("). Состояние не показывается, пока вы не доверите репозиторий."))
            return None
        try:
            st = self.repo.status()
        except GitError as e:
            self.repo_label.setText(_t("Ошибка Git: ") + str(e))
            return None
        self.status = st
        self.repo_label.setText(f"<b>{os.path.basename(self.repo.root)}</b> — {self.repo.root}")
        self._fill_branches(st)
        sync = []
        if st.upstream:
            sync.append(f"{st.upstream}  ↑{st.ahead} ↓{st.behind}")
        elif st.branch:
            sync.append(_t("ветка не отправлялась на сервер"))
        if self.repo.merging():
            sync.append(_t("идёт слияние"))
        self.sync_label.setText(" · ".join(sync))
        self._fill_tree(st)
        for w in (*self.net_buttons, self.commit_btn):
            w.setEnabled(not self.busy)
        self.changed.emit()
        return st

    def set_root_from_project(self, refresh=True):
        cwd = self.studio.cwd()
        root = find_root(cwd) if cwd and os.path.isdir(cwd) else None
        if root and (self.repo is None or os.path.normcase(self.repo.root) != os.path.normcase(root)):
            self.repo = GitRepo(root)
        elif not root:
            self.repo = None
        if refresh:
            self.refresh()
        return self.repo

    def _fill_branches(self, st):
        self.branch_combo.blockSignals(True)
        self.branch_combo.clear()
        try:
            branches = self.repo.branches()
        except GitError:
            branches = []
        for name, current, _up in branches:
            self.branch_combo.addItem(name, name)
            if current:
                self.branch_combo.setCurrentIndex(self.branch_combo.count() - 1)
        if not st.branch:
            self.branch_combo.insertItem(0, _t("(отделённый HEAD) ") + st.head[:8], None)
            self.branch_combo.setCurrentIndex(0)
        self.branch_combo.blockSignals(False)

    def _fill_tree(self, st):
        expanded = {self.tree.topLevelItem(k).data(0, Qt.UserRole): self.tree.topLevelItem(k).isExpanded()
                    for k in range(self.tree.topLevelItemCount())}
        self.tree.clear()
        groups = ((_t("Конфликты"), "conflict", st.conflicts), (_t("Подготовлено к коммиту"), "staged", st.staged),
                  (_t("Изменения"), "unstaged", st.unstaged))
        for title, key, entries in groups:
            if not entries and key == "conflict":
                continue
            top = QTreeWidgetItem([f"{title} ({len(entries)})"])
            top.setData(0, Qt.UserRole, key)
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self.tree.addTopLevelItem(top)
            for e in entries:
                code = e.index if key == "staged" else (e.worktree if e.kind != "untracked" else "?")
                if key == "conflict":
                    code = "U"
                label = f"{code}  {e.path}" + (f"  ← {e.orig}" if e.orig else "")
                it = QTreeWidgetItem([label])
                it.setToolTip(0, _t(_STATUS.get(code, code)))
                it.setData(0, Qt.UserRole, (key, e.path))
                top.addChild(it)
            top.setExpanded(expanded.get(key, True))

    def _selected(self, key=None):
        out = []
        for it in self.tree.selectedItems() or ([self.tree.currentItem()] if self.tree.currentItem() else []):
            d = it.data(0, Qt.UserRole)
            if isinstance(d, tuple) and (key is None or d[0] == key):
                out.append(d)
        return out

    # ------------------------------------------------------------------ действия с файлами
    def _guard(self, fn, *a):
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            return fn(*a)
        except (GitError, ValueError, OSError) as e:
            QMessageBox.warning(self, APP_NAME, _t("Git: ") + str(e))
            return None
        finally:
            QApplication.restoreOverrideCursor()
            self.refresh()
            watch = getattr(self.studio.win, "diskwatch", None)
            if watch is not None:
                watch.check_all()

    def stage(self, paths):
        return self._guard(self.repo.stage, paths) if self.repo and paths else None

    def unstage(self, paths):
        return self._guard(self.repo.unstage, paths) if self.repo and paths else None

    def stage_all(self):
        return self._guard(self.repo.stage_all) if self.repo else None

    def unstage_all(self):
        if self.repo and self.status and self.status.staged:
            return self.unstage([e.path for e in self.status.staged])
        return None

    def discard(self, paths):
        """Отменить изменения файлов. Перед этим — снимок папки (отмену можно вернуть)."""
        if not self.repo or not paths:
            return None
        names = "\n".join(paths[:10]) + ("\n…" if len(paths) > 10 else "")
        if QMessageBox.question(self, APP_NAME, _t(f"Отменить изменения этих файлов?\n{names}\n\nНовые файлы будут "
                                                   "перемещены в корзину. Перед отменой DKP OS сохранит снимок "
                                                   "папки.")) != QMessageBox.Yes:
            return None
        snap = self.studio.snapshot(self.repo.root, "перед отменой изменений Git")
        from PySide6.QtCore import QFile

        def remove(p):
            ok = QFile.moveToTrash(p)
            return ok[0] if isinstance(ok, tuple) else ok

        done = self._guard(self.repo.discard, paths, remove)
        if done and snap is not None:
            self.log(_t(f"Изменения отменены ({len(done)}). Снимок до отмены: {snap.id}"))
        return done

    def mark_resolved(self, paths):
        return self._guard(self.repo.mark_resolved, paths) if self.repo and paths else None

    def show_diff(self, item):
        d = item.data(0, Qt.UserRole) if item is not None else None
        if not isinstance(d, tuple) or self.repo is None:
            return None
        key, path = d
        try:
            text = self.repo.diff(path, staged=key == "staged")
        except GitError as e:
            text = str(e)
        from ..code.diff import DiffDialog
        added = sum(1 for l in text.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in text.splitlines() if l.startswith("-") and not l.startswith("---"))
        dlg = DiffDialog(self, _t("Различия: ") + path, text, added, removed)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        return dlg

    def _menu(self, pos):
        it = self.tree.itemAt(pos)
        d = it.data(0, Qt.UserRole) if it is not None else None
        if not isinstance(d, tuple):
            return
        key, path = d
        paths = [p for _k, p in self._selected()] or [path]
        m = QMenu(self)
        m.addAction(_t("Различия"), lambda: self.show_diff(it))
        full = os.path.join(self.repo.root, path)
        if os.path.isfile(full):
            m.addAction(_t("Открыть файл"), lambda: self.studio.open_file(full))
        m.addAction(_t("История файла…"), lambda: self.show_history(full))
        m.addSeparator()
        if key == "unstaged":
            m.addAction(_t("Подготовить"), lambda: self.stage(paths))
            m.addAction(_t("Отменить изменения…"), lambda: self.discard(paths))
        elif key == "staged":
            m.addAction(_t("Убрать из подготовленных"), lambda: self.unstage(paths))
        elif key == "conflict":
            m.addAction(_t("Отметить конфликт решённым"), lambda: self.mark_resolved(paths))
            if self.repo.merging():
                m.addAction(_t("Прервать слияние…"), self.abort_merge)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def abort_merge(self):
        if QMessageBox.question(self, APP_NAME, _t("Прервать слияние и вернуть состояние до него?")) == QMessageBox.Yes:
            return self._guard(self.repo.abort_merge)
        return None

    # ------------------------------------------------------------------ коммит и ветки
    def commit(self, message=None):
        if self.repo is None:
            return None
        message = (self.message.toPlainText() if message is None else message).strip()
        amend = self.amend.isChecked()
        st = self.repo.status()
        all_changes = False
        if not st.staged and not amend:
            if not st.unstaged:
                QMessageBox.information(self, APP_NAME, _t("Нет изменений для коммита."))
                return None
            if QMessageBox.question(self, APP_NAME, _t("Нет подготовленных изменений. Подготовить все изменения и "
                                                       "зафиксировать?")) != QMessageBox.Yes:
                return None
            all_changes = True
        if not message and not amend:
            QMessageBox.information(self, APP_NAME, _t("Напишите сообщение коммита."))
            return None
        sha = self._guard(self.repo.commit, message, amend, all_changes)
        if sha:
            self.message.clear()
            self.amend.setChecked(False)
            self.log(_t("Зафиксировано: ") + sha[:8] + "  " + message.splitlines()[0] if message else sha[:8])
            self.studio.journal_commit(self.repo.root, sha, message)
        return sha

    def new_branch(self, name=None):
        if self.repo is None:
            return None
        if name is None:
            name, ok = QInputDialog.getText(self, _t("Новая ветка"), _t("Имя ветки:"))
            if not ok:
                return None
        name = (name or "").strip()
        if not name:
            return None
        if self._guard(self.repo.create_branch, name) is None:
            return None
        self.log(_t("Создана ветка ") + name)
        return name

    def _branch_chosen(self, k):
        name = self.branch_combo.itemData(k)
        if not name or (self.status and name == self.status.branch):
            return None
        return self.switch_branch(name)

    def switch_branch(self, name):
        if self.repo is None:
            return None
        st = self.repo.status()
        if [e for e in st.entries if e.kind != "untracked"] and QMessageBox.question(
                self, APP_NAME, _t("Есть незафиксированные изменения: Git перенесёт их на другую ветку или откажет, "
                                   "если они пересекаются. Переключиться?")) != QMessageBox.Yes:
            self.refresh()
            return None
        res = self._guard(self.repo.checkout, name)
        if res is not None:
            self.log(_t("Переход на ветку ") + name)
        return res

    def show_history(self, path=None):
        if self.repo is None:
            return None
        dlg = HistoryDialog(self, path)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        self._history = dlg
        return dlg

    # ------------------------------------------------------------------ сетевые операции
    def log(self, text):
        self.output.appendPlainText(text)

    def network(self, op):
        """fetch, pull, push — отдельным процессом (хуки репозитория выполняются), вывод — в панель."""
        if self.repo is None or self.busy:
            return False
        st = self.repo.status()
        if op == "push":
            if not self.repo.remotes():
                QMessageBox.information(self, APP_NAME, _t("У репозитория нет удалённого сервера (remote)."))
                return False
            target = st.upstream or "origin/" + (st.branch or "HEAD")
            if QMessageBox.question(self, APP_NAME, _t(f"Отправить коммиты ветки «{st.branch or 'HEAD'}» в {target}?"
                                                       )) != QMessageBox.Yes:
                return False
        argv = self.repo.network_argv(op, set_upstream=(op == "push" and not st.upstream))
        p = QProcess(self)
        env = QProcessEnvironment()
        for k, v in git_env().items():
            env.insert(k, v)
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(self.repo.root)
        p.setProcessChannelMode(QProcess.MergedChannels)
        p.readyReadStandardOutput.connect(lambda: self.log(bytes(p.readAllStandardOutput()).decode("utf-8", "replace")
                                                           .rstrip()))
        p.finished.connect(lambda code, _s, o=op: self._network_done(o, code))
        self.job = p
        self.log("$ " + " ".join(argv[3:] if argv[:3] == ["git", "-c", "core.quotepath=off"] else argv))
        p.start(argv[0], argv[1:])
        self.refresh()
        return True

    def _network_done(self, op, code):
        self.log(_t("Готово.") if code == 0 else _t(f"Ошибка (код {code})."))
        self.job = None
        self.studio.journal_network(self.repo.root if self.repo else "", op, code)
        self.refresh()
        watch = getattr(self.studio.win, "diskwatch", None)
        if watch is not None and op == "pull":
            watch.check_all()
