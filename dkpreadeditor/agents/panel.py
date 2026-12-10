# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель «Агент»: задание, ответы и ход работы ИИ-агента, подтверждения, изменения файлов, остановка."""
from __future__ import annotations

import html
import json
import os
from urllib.parse import quote, unquote

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QFont, QKeySequence, QShortcut, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QDockWidget, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
                               QTextBrowser, QVBoxLayout, QWidget)

from ..core.snapshots import SnapshotStore
from ..i18n import _t
from ..utils import APP_NAME, data_dir, settings
from . import claude, codex_app, policy
from .bridge import ApprovalBridge
from .changes import ChangeTracker, edit_paths, preview_diff
from .claude import TOOLS_PREFIX
from .tools import ToolHost
from .tools import level as tools_level
from .journal import AgentJournal
from .events import DENIED, ERROR, INFO, LIMITS, RESULT, RETRY, SESSION, TEXT, TOOL, TOOL_RESULT, RunOptions
from .run import AgentRun
from .apimodels import FROZEN, providers

PROVIDERS = {claude.ID: claude, codex_app.ID: codex_app}
FILE_SCHEME = "dkp-file"


TASK_UNSAFE_MODES = {"claude": ("acceptEdits", "bypassPermissions"), "codex": ("workspace-write", "danger-full-access")}
"""Режимы, в которых агент меняет файлы без подтверждения каждой правки (во время задачи разработки запрещены)."""
APP_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
"""Каталог работающей DKP OS (её исполняемые файлы агент не меняет в обычной работе, 2J)."""


def _mono():
    f = QFont("Consolas", 9)
    f.setStyleHint(QFont.TypeWriter)
    return f


def _file_link(path):
    return f'<a href="{FILE_SCHEME}:{quote(path)}">{html.escape(os.path.basename(path) or path)}</a>'


class ApprovalCard(QFrame):
    """Запрос разрешения: что агент хочет сделать, различия до применения, решение пользователя."""

    def __init__(self, panel, req):
        super().__init__()
        self.panel, self.req = panel, req
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet("ApprovalCard { border: 2px solid #e0a000; border-radius: 4px; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        what = getattr(req, "description", None) or panel.provider.describe_tool(req.tool_name, req.input)
        title = QLabel(f"<b>{html.escape(panel.provider.NAME)} {_t('просит разрешение')}:</b> "
                       f"{html.escape(what)}")
        title.setWordWrap(True)
        lay.addWidget(title)
        self.risk = panel.assess(req)
        warnings = list(self.risk.reasons)
        unsaved = panel.unsaved_tabs(req)
        if unsaved:
            warnings.append(_t("в редакторе есть несохранённые правки этого файла: ") + ", ".join(unsaved))
        if warnings:
            w = QLabel("⚠ " + html.escape("; ".join(warnings)))
            w.setWordWrap(True)
            w.setStyleSheet("color: #e53935; font-weight: bold;")
            lay.addWidget(w)
        if self.risk.flagged:
            self.setStyleSheet("ApprovalCard { border: 2px solid #e53935; border-radius: 4px; }")
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(_mono())
        self.detail.setLineWrapMode(QPlainTextEdit.NoWrap)
        diff = preview_diff(req.tool_name, req.input)
        if diff:
            self.detail.setPlainText(diff)
            from ..studios.code.highlighter import CodeHighlighter
            from ..studios.code.languages import BY_ID
            self.hl = CodeHighlighter(self.detail.document(), BY_ID["diff"])
            self.hl.rehighlight()
        elif req.tool_name in ("Bash", "PowerShell"):
            cmd = str(req.input.get("command", ""))
            desc = str(req.input.get("description", "") or "")
            self.detail.setPlainText(cmd + (f"\n\n# {desc}" if desc else ""))
        else:
            self.detail.setPlainText(json.dumps(req.input, ensure_ascii=False, indent=2)[:20000])
        self.detail.setMaximumHeight(220 if diff else 110)
        lay.addWidget(self.detail)
        self.reason = QLineEdit()
        self.reason.setPlaceholderText(_t("Причина отказа или указание агенту (необязательно)"))
        lay.addWidget(self.reason)
        row = QHBoxLayout()
        self.allow_btn = QPushButton(_t("Разрешить"))
        self.allow_btn.setDefault(True)
        self.always_btn = QPushButton(panel.rule_title(req))
        self.deny_btn = QPushButton(_t("Отклонить"))
        self.allow_btn.clicked.connect(lambda: panel.approve(req))
        self.always_btn.clicked.connect(lambda: panel.approve(req, remember=True))
        self.deny_btn.clicked.connect(lambda: panel.deny(req, self.reason.text().strip()))
        for b in (self.allow_btn, self.always_btn, self.deny_btn):
            row.addWidget(b)
        if self.risk.flagged:
            self.always_btn.hide()   # опасное действие — только по одному явному разрешению
        row.addStretch(1)
        lay.addLayout(row)


class ChangesDialog(QDialog):
    """Файлы, изменённые агентом в этом разговоре: различия, открыть, отменить изменения."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setWindowTitle(_t("Изменения агента"))
        self.resize(1000, 640)
        lay = QVBoxLayout(self)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        split.addWidget(self.list)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(_mono())
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        from ..studios.code.highlighter import CodeHighlighter
        from ..studios.code.languages import BY_ID
        self.hl = CodeHighlighter(self.view.document(), BY_ID["diff"])
        split.addWidget(self.view)
        split.setSizes([280, 720])
        lay.addWidget(split, 1)
        self.summary = QLabel()
        lay.addWidget(self.summary)
        row = QHBoxLayout()
        self.open_btn = QPushButton(_t("Открыть файл"))
        self.open_btn.clicked.connect(self._open)
        self.revert_btn = QPushButton(_t("Отменить изменения файла…"))
        self.revert_btn.clicked.connect(self._revert)
        self.undo_turn_btn = QPushButton(_t("Откатить последний ход…"))
        self.undo_turn_btn.clicked.connect(self._undo_turn)
        self.undo_all_btn = QPushButton(_t("Откатить весь разговор…"))
        self.undo_all_btn.clicked.connect(self._undo_all)
        for b in (self.open_btn, self.revert_btn, self.undo_turn_btn, self.undo_all_btn):
            row.addWidget(b)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        tracker = self.panel.tracker
        self.files = tracker.files() if tracker else []
        self.list.clear()
        base = tracker.git_root or tracker.root if tracker else ""
        for p in self.files:
            self.list.addItem(os.path.relpath(p, base) if base else p)
        self.summary.setText(_t(f"Изменено файлов: {len(self.files)}") if self.files else
                             _t("Агент пока не изменил ни одного файла."))
        if self.files:
            self.list.setCurrentRow(0)
        else:
            self.view.clear()
        self._sync_buttons()

    def _current(self):
        k = self.list.currentRow()
        return self.files[k] if 0 <= k < len(self.files) else None

    def _sync_buttons(self):
        p = self._current()
        self.open_btn.setEnabled(p is not None and os.path.isfile(p))
        self.revert_btn.setEnabled(p is not None and self.panel.tracker.can_revert(p))
        self.undo_turn_btn.setEnabled(self.panel.turn_snapshot is not None and not self.panel.running)
        self.undo_all_btn.setEnabled(self.panel.tracker is not None and self.panel.tracker.baseline is not None
                                     and not self.panel.running)

    def _show(self, _row):
        p = self._current()
        if p is None:
            self.view.clear()
        else:
            text, added, removed = self.panel.tracker.diff(p)
            if not self.panel.tracker.can_revert(p):
                text = _t("Исходная версия файла неизвестна: правка прошла без подтверждения, а папка не в "
                          "репозитории Git. Отменить её здесь нельзя.")
            self.view.setPlainText(text or _t("Различий нет."))
            self.hl.rehighlight()
        self._sync_buttons()

    def _open(self):
        p = self._current()
        if p:
            self.panel.open_file(p)

    def _revert(self):
        p = self._current()
        if p is None:
            return False
        if QMessageBox.question(self, APP_NAME, _t(f"Вернуть файл к состоянию до правок агента?\n{p}")) != QMessageBox.Yes:
            return False
        ok = self.panel.revert(p)
        self.refresh()
        return ok

    def _undo_turn(self):
        if QMessageBox.question(self, APP_NAME, _t("Вернуть все файлы папки к состоянию перед последним ходом "
                                                    "агента? Файлы, созданные в этом ходе, будут перемещены в "
                                                    "корзину.")) != QMessageBox.Yes:
            return []
        done = self.panel.rollback(self.panel.turn_snapshot, _t("последний ход"))
        self.refresh()
        return done

    def _undo_all(self):
        if QMessageBox.question(self, APP_NAME, _t("Вернуть все файлы папки к состоянию начала разговора? Файлы, "
                                                    "созданные с тех пор, будут перемещены в корзину.")) != QMessageBox.Yes:
            return []
        done = self.panel.rollback(self.panel.tracker.baseline, _t("весь разговор"))
        self.refresh()
        return done


class AgentPanel(QDockWidget):
    def __init__(self, studio):
        super().__init__(_t("Агент"), studio.win)
        self.studio = studio
        self.setObjectName("dock.agent")
        self.provider = claude
        self.bridge = None
        self.tools = ToolHost(self)     # инструменты DKP OS для агента (MCP, 2H)
        self.run = None
        self.run_cwd = None      # папка текущего хода: смена проекта ход не перепривязывает
        self.bound_cwd = None    # папка, к которой относится разговор
        self.session_id = None
        self.tracker = None
        self.rules = set()
        self.cost = 0.0
        self.tokens = 0
        self.limits = ""
        self.version = ""
        self.cards = {}
        self.turn_snapshot = None
        self.snapshots = SnapshotStore(os.path.join(data_dir(), "agents", "snapshots"))
        self.journal = AgentJournal(os.path.join(data_dir(), "agents", "journal"))

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        row = QHBoxLayout()
        self.provider_combo = QComboBox()
        self._providers = providers()
        self._fill_providers()
        self.mode_combo = QComboBox()
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.currentIndexChanged.connect(self._model_changed)
        self.model_combo.lineEdit().editingFinished.connect(lambda: self._model_changed(0))
        self._filling = False
        self.provider_combo.currentIndexChanged.connect(
            lambda _: self.set_provider(self.provider_combo.currentData()))
        for w in (self.provider_combo, self.mode_combo, self.model_combo):
            row.addWidget(w)
        self.connect_btn = QPushButton(_t("Подключить модель…"))
        self.connect_btn.setToolTip(_t("Профили внешних моделей: тип API, адрес, Model ID, ключ в хранилище "
                                       "секретов, лимиты"))
        self.connect_btn.clicked.connect(lambda: self.connect_model())
        row.addWidget(self.connect_btn)
        lay.addLayout(row)
        row = QHBoxLayout()
        self.folder_label = QLabel()
        self.folder_label.setWordWrap(True)
        row.addWidget(self.folder_label, 1)
        b = QPushButton(_t("Папка…"))
        b.setToolTip(_t("Папка проекта, в которой работает агент"))
        b.clicked.connect(lambda: studio.choose_folder())
        row.addWidget(b)
        lay.addLayout(row)
        self.log = QTextBrowser()
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(self._link)
        lay.addWidget(self.log, 1)
        self.cards_box = QWidget()
        self.cards_lay = QVBoxLayout(self.cards_box)
        self.cards_lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.cards_box)
        row = QHBoxLayout()
        self.changes_btn = QPushButton(_t("Изменения"))
        self.changes_btn.clicked.connect(self.show_changes)
        self.new_btn = QPushButton(_t("Новый разговор"))
        self.new_btn.clicked.connect(self.new_conversation)
        self.resume_btn = QPushButton(_t("Продолжить прошлый"))
        self.resume_btn.setToolTip(_t("Продолжить последний разговор в этой папке"))
        self.resume_btn.clicked.connect(self.resume_previous)
        for w in (self.changes_btn, self.new_btn, self.resume_btn):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText(_t("Задание для агента… (Ctrl+Enter — отправить)"))
        self.input.setMaximumHeight(110)
        lay.addWidget(self.input)
        QShortcut(QKeySequence("Ctrl+Return"), self.input, activated=lambda: self.send())
        row = QHBoxLayout()
        self.status = QLabel()
        self.status.setWordWrap(True)
        row.addWidget(self.status, 1)
        self.send_btn = QPushButton(_t("Отправить"))
        self.send_btn.clicked.connect(lambda: self.send())
        self.stop_btn = QPushButton(_t("Остановить"))
        self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.send_btn)
        row.addWidget(self.stop_btn)
        lay.addLayout(row)
        self.setWidget(body)
        want = settings().value("agents/provider", claude.ID)
        self.set_provider(want if want in self._providers else claude.ID)

    # ------------------------------------------------------------------ поставщик
    def set_provider(self, pid):
        """Сменить поставщика (Claude Code, Codex): свои режимы, модели и разговоры."""
        if pid not in self._providers or self.running:
            k = self.provider_combo.findData(self.provider.ID)
            self.provider_combo.blockSignals(True)
            self.provider_combo.setCurrentIndex(max(k, 0))
            self.provider_combo.blockSignals(False)
            return False
        changed = getattr(self, "_provider_id", None) not in (None, pid)
        self._provider_id = pid
        self.provider = self._providers[pid]
        settings().setValue("agents/provider", pid)
        self._filling = True
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(self.provider_combo.findData(pid), 0))
        self.provider_combo.blockSignals(False)
        self.mode_combo.clear()
        for mid, title in self.provider.MODES:
            self.mode_combo.addItem(_t(title), mid)
        k = self.mode_combo.findData(settings().value(f"agents/{pid}/mode", self.provider.MODES[0][0]))
        self.mode_combo.setCurrentIndex(max(k, 0))
        self.model_combo.clear()
        for alias, title in self.provider.MODELS:
            self.model_combo.addItem(_t(title), alias)
        saved = settings().value(f"agents/{pid}/model", "")
        k = self.model_combo.findData(saved)
        if k >= 0:
            self.model_combo.setCurrentIndex(k)
        elif saved:
            self.model_combo.setEditText(saved)
        self.mode_combo.setToolTip(_t("Codex работает в песочнице: без запросов разрешения, запись — только в папке "
                                      "проекта (или только чтение). Изменения видны и отменяются в «Изменения».")
                                   if not getattr(self.provider, "APPROVALS", True) else
                                   _t("Как агент получает разрешение на правки файлов и команды"))
        self._filling = False
        self.version = ""
        if changed:
            self.new_conversation()
        self.refresh_state()
        return True

    def _fill_providers(self):
        """Встроенные поставщики, профили внешних моделей и замороженный локальный агент (не выбирается)."""
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        for pid, mod in self._providers.items():
            self.provider_combo.addItem(mod.NAME, pid)
        for key, (title, tip) in FROZEN.items():
            self.provider_combo.addItem(_t(title), key)
            k = self.provider_combo.count() - 1
            self.provider_combo.model().item(k).setEnabled(False)
            self.provider_combo.setItemData(k, _t(tip), Qt.ToolTipRole)
        cur = getattr(getattr(self, "provider", None), "ID", None)
        if cur is not None:
            self.provider_combo.setCurrentIndex(max(self.provider_combo.findData(cur), 0))
        self.provider_combo.blockSignals(False)

    def reload_providers(self, select=None):
        """После изменения профилей: обновить список; удалённый профиль заменяется Claude Code."""
        self._providers = providers()
        self._fill_providers()
        if self.running:
            return self.provider.ID
        want = select or self.provider.ID
        self.set_provider(want if want in self._providers else claude.ID)
        return self.provider.ID

    def connect_model(self):
        from .apimodels.dialog import ModelProfilesDialog
        dlg = ModelProfilesDialog(self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        self._profiles_dialog = dlg
        return dlg

    def _mode_changed(self, _i):
        if not self._filling and self.mode_combo.count():
            settings().setValue(f"agents/{self.provider.ID}/mode", self.mode)

    def _model_changed(self, _i):
        if not self._filling:
            settings().setValue(f"agents/{self.provider.ID}/model", self.model)

    # ------------------------------------------------------------------ свойства
    @property
    def mode(self):
        return self.mode_combo.currentData() or self.provider.MODES[0][0]

    @property
    def model(self):
        data = self.model_combo.currentData()
        text = self.model_combo.currentText().strip()
        if data is not None and self.model_combo.itemText(self.model_combo.currentIndex()) == text:
            return data
        return text

    @property
    def running(self):
        return self.run is not None and self.run.running

    def cwd(self):
        return self.studio.cwd()

    def _session_key(self):
        cwd = self.run_cwd or self.cwd()
        return f"agents/{self.provider.ID}/session/" + quote(os.path.normcase(cwd), safe="")

    def project_changed(self, root):
        """Открыт другой проект (S-28 §2): разговор относится к папке, поэтому начинается новый. Идущий
        ход не перепривязывается — он завершается в своей папке, новый разговор — после него."""
        root = os.path.abspath(root)
        if self.bound_cwd and os.path.normcase(self.bound_cwd) != os.path.normcase(root):
            if self.running:
                self.note(html.escape(_t(f"Ход агента продолжается в папке «{self.run_cwd}». Новый проект — "
                                         f"«{root}»: следующее задание начнёт в нём новый разговор.")), "#e0a000")
                return False
            if self.session_id or not self.log.document().isEmpty():
                self.new_conversation()
        self.bound_cwd = root
        self.refresh_state()
        return True

    def file_tools(self):
        return getattr(self.provider, "FILE_TOOLS", claude.FILE_TOOLS)

    def refresh_state(self):
        cwd = self.cwd()
        text = _t("Папка: ") + cwd
        if self.running and self.run_cwd and os.path.normcase(self.run_cwd) != os.path.normcase(cwd):
            text = _t("Папка хода: ") + self.run_cwd + "\n" + _t("Папка проекта: ") + cwd
        levels = {"off": _t("выключены"), "read": _t("только чтение"), "full": _t("чтение и изменения")}
        text += "\n" + _t("Инструменты DKP OS: ") + levels[tools_level()]
        self.folder_label.setText(text)
        self.send_btn.setEnabled(not self.running)
        self.provider_combo.setEnabled(not self.running)
        self.stop_btn.setEnabled(self.running)
        self.resume_btn.setVisible(self.session_id is None and bool(settings().value(self._session_key(), "")))
        parts = []
        if self.version:
            parts.append(self.version)
        if self.session_id:
            parts.append(_t("разговор ") + self.session_id[:8])
        if self.cost:
            parts.append(f"${self.cost:.4f}")
        elif self.tokens:
            parts.append(_t("токенов: ") + f"{self.tokens:,}".replace(",", " "))
        if self.limits:
            parts.append(self.limits)
        if self.running:
            parts.insert(0, "⏳ " + _t("работает…"))
        self.status.setText(" · ".join(parts))
        n = len(self.tracker.touched) if self.tracker else 0
        self.changes_btn.setText(_t("Изменения") + (f" ({n})" if n else ""))

    # ------------------------------------------------------------------ журнал
    def _new_block(self):
        """Курсор в новом блоке журнала с чистым оформлением (оформление прошлой записи не наследуется)."""
        c = self.log.textCursor()
        c.movePosition(QTextCursor.End)
        if self.log.document().isEmpty():
            c.setBlockFormat(QTextBlockFormat())
            c.setCharFormat(QTextCharFormat())
        else:
            c.insertBlock(QTextBlockFormat(), QTextCharFormat())
        return c

    def _append_html(self, text):
        c = self._new_block()
        c.insertHtml(text)
        self.log.setTextCursor(c)
        self.log.ensureCursorVisible()

    def _append_markdown(self, text):
        c = self._new_block()
        c.insertMarkdown(text)
        self.log.setTextCursor(c)
        self.log.ensureCursorVisible()

    def note(self, text, color="#808080"):
        self._append_html(f'<span style="color:{color}">{text}</span>')

    def log_text(self):
        return self.log.toPlainText()

    def _link(self, url: QUrl):
        s = url.toString()
        if s.startswith(FILE_SCHEME + ":"):
            self.open_file(unquote(s[len(FILE_SCHEME) + 1:]))

    def open_file(self, path):
        code = getattr(self.studio.win, "code", None)
        if code is not None and os.path.isfile(path):
            return code.open_file(path)
        return None

    # ------------------------------------------------------------------ разговор
    def send(self, prompt=None):
        prompt = (self.input.toPlainText() if prompt is None else prompt).strip()
        if not prompt or self.running:
            return False
        problem = self._task_mode_problem()
        if problem:
            self.note(html.escape(problem), "#e53935")
            return False
        exe = self.provider.find_executable()
        if not exe:
            login = "claude" if self.provider is claude else "codex login"
            self.note(html.escape(_t(f"{self.provider.NAME} не найден. Установите его и войдите в учётную запись "
                                     f"(в терминале: {login}), затем повторите.")), "#e53935")
            return False
        if not self.version:
            self.version = self.provider.version(exe)
        cwd = self.cwd()
        moved = self.bound_cwd and os.path.normcase(self.bound_cwd) != os.path.normcase(os.path.abspath(cwd))
        if moved and self.session_id:
            self.new_conversation()   # разговор прошлого проекта в новой папке не продолжается
        self.bound_cwd = os.path.abspath(cwd)
        self.run_cwd = cwd
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if self.tracker is None or os.path.normcase(self.tracker.root) != os.path.normcase(os.path.abspath(cwd)):
                self.tracker = ChangeTracker(cwd, store=self.snapshots)
                self.tracker.start()   # снимок папки — откат возможен и без Git
                self.turn_snapshot = self.tracker.baseline
            else:
                self.turn_snapshot = self.snapshots.take(cwd, label="перед ходом")
        finally:
            QApplication.restoreOverrideCursor()
        others = self.other_agents(cwd)
        if others:
            self.note(html.escape(_t("В этой же папке в терминале работает: ") + ", ".join(others) + ". " +
                                  _t("Одновременные правки одного файла могут затереть друг друга; перед ходом "
                                     "сделан снимок папки, его можно откатить.")), "#e0a000")
        self.ensure_bridge()
        opts = RunOptions(prompt=prompt, cwd=cwd, mode=self.mode, model=self.model, resume=self.session_id or "",
                          max_turns=settings().value("agents/max_turns", 0, type=int),
                          max_budget_usd=settings().value("agents/max_budget_usd", 0.0, type=float),
                          user_mcp=settings().value("agents/user_mcp", False, type=bool))
        tools = self.bridge.endpoint(tools=True) if self.tools.enabled else None
        if getattr(self.provider, "SERVER", False):
            self.run = self.provider.create_run(exe, opts, parent=self, **({"tools": tools} if tools else {}))
            self.run.requested.connect(self._on_request)
            self.run.cancelled.connect(self._drop_card)
            self.run.resolved.connect(self._drop_card)
        else:
            approval = (self.bridge.endpoint(tools=self.tools.enabled) if getattr(self.provider, "APPROVALS", True)
                        else None)
            self.run = AgentRun(self.provider, exe, opts, approval=approval, parent=self)
        self.journal.write("run_start", provider=self.provider.ID, cwd=cwd, prompt=prompt, mode=opts.mode,
                           model=opts.model, resume=opts.resume,
                           snapshot=self.turn_snapshot.id if self.turn_snapshot else None)
        self.run.event.connect(self._on_event)
        self.run.done.connect(self._on_done)
        self._append_html("<br>" if not self.log.document().isEmpty() else "")
        self._append_html(f'<b style="color:#4f8fd6">▶ {_t("Задание")}:</b> '
                          f'{html.escape(prompt).replace(chr(10), "<br>")}')
        self.input.clear()
        started = self.run.start()
        if not started:
            self.note(html.escape(_t("Не удалось запустить ") + self.provider.NAME), "#e53935")
            self.run = None
        self.refresh_state()
        return started

    def ensure_bridge(self):
        """Локальный мост для MCP-серверов агента (подтверждения и инструменты DKP OS)."""
        if self.bridge is None:
            self.bridge = ApprovalBridge(self)
            self.bridge.requested.connect(self._on_request)
            self.bridge.cancelled.connect(self._drop_card)
            self.bridge.resolved.connect(self._drop_card)
            self.bridge.tool_request.connect(self.tools.handle)
            self.bridge.tool_cancelled.connect(self.tools.dropped)
        return self.bridge

    def stop(self):
        if not self.running:
            return False
        if self.bridge is not None:
            self.bridge.deny_all(_t("Остановлено пользователем."))
        self.run.stop()
        self.note(_t("Остановлено пользователем. Разговор можно продолжить следующим заданием."), "#e0a000")
        self.refresh_state()
        return True

    def new_conversation(self):
        if self.running:
            self.stop()
        self.session_id = None
        self.tracker = None
        self.rules.clear()
        self.cost = 0.0
        self.tokens = 0
        self._append_html("<hr>")
        self.note(_t("Новый разговор."))
        self.refresh_state()

    def resume_previous(self):
        sid = settings().value(self._session_key(), "")
        if sid and not self.running:
            self.session_id = sid
            self.note(_t("Продолжение разговора ") + html.escape(sid[:8]) + _t(": следующее задание его продолжит."))
        self.refresh_state()

    # ------------------------------------------------------------------ события агента
    def _on_event(self, ev):
        pad = "&nbsp;&nbsp;&nbsp;&nbsp;" if ev.nested else ""
        if ev.kind == SESSION:
            sid = ev.data.get("session_id")
            if sid and sid != self.session_id:
                self.session_id = sid
                self.note(pad + html.escape(_t(f"Разговор {sid[:8]} · модель {ev.data.get('model') or '—'} · "
                                               f"режим {ev.data.get('mode') or self.mode}")))
        elif ev.kind == TEXT:
            if ev.nested:
                self.note(pad + html.escape(ev.text[:500]))
            else:
                self._append_markdown(ev.text)
        elif ev.kind == TOOL:
            name, inp = ev.data.get("name"), ev.data.get("input") or {}
            path = inp.get("file_path") or inp.get("notebook_path")
            if name in self.file_tools() and path and self.tracker is not None:
                self.tracker.touch(path)
            self.journal.write("tool", provider=self.provider.ID, name=name, summary=ev.text, path=path)
            text = html.escape(ev.text)
            if path:
                text = html.escape(ev.text.replace(os.path.basename(path), "")) + _file_link(path)
            self.note(pad + "▸ " + text, "#4f8fd6")
        elif ev.kind == TOOL_RESULT:
            if ev.data.get("error"):
                first = "\n".join(ev.text.splitlines()[:4])
                self.note(pad + "✖ " + html.escape(first).replace("\n", "<br>"), "#e53935")
        elif ev.kind == LIMITS:
            util = ev.data.get("utilization")
            kind = {"five_hour": _t("5 ч"), "seven_day": _t("7 дн")}.get(ev.data.get("rateLimitType"), "")
            if isinstance(util, (int, float)):
                self.limits = _t("лимит ") + (kind + " " if kind else "") + f"{util * 100:.0f}%"
        elif ev.kind == RETRY:
            self.note(pad + html.escape(_t(f"Повтор запроса {ev.data.get('attempt')}/{ev.data.get('max_retries')}: "
                                           f"{ev.data.get('error')}")), "#e0a000")
        elif ev.kind == DENIED:
            self.note(pad + "⛔ " + html.escape(_t("Действие отклонено: ") + str(ev.data.get("tool_name") or "")),
                      "#e0a000")
        elif ev.kind == RESULT:
            self._result(ev)
        elif ev.kind == ERROR:
            self.note(html.escape(ev.text).replace("\n", "<br>"), "#e53935")
        elif ev.kind == INFO and ev.text:
            self.note(html.escape(ev.text))
        self.refresh_state()

    def _result(self, ev):
        d = ev.data
        if d.get("session_id"):
            self.session_id = d["session_id"]
            settings().setValue(self._session_key(), self.session_id)
        if isinstance(d.get("cost"), (int, float)):
            self.cost = float(d["cost"])
        if isinstance(d.get("tokens_total"), int):
            self.tokens = d["tokens_total"]
        usage = d.get("usage") or {}
        if not d.get("cost") and isinstance(usage.get("input_tokens"), int):
            self.tokens += usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        secs = (d.get("duration_ms") or 0) / 1000
        if d.get("ok"):
            msg = _t(f"Готово · ходов: {d.get('turns') or 0} · {secs:.0f} с")
            self.note("✔ " + html.escape(msg), "#43a047")
        else:
            reason = {"error_max_turns": _t("достигнут предел ходов"),
                      "error_max_budget_usd": _t("достигнут предел расходов"),
                      "error_during_execution": _t("ошибка во время работы")}.get(d.get("subtype"), d.get("subtype") or "")
            self.note("✖ " + html.escape(_t("Ход завершён с ошибкой: ") + str(reason)), "#e53935")
            for err in d.get("errors") or []:
                self.note(html.escape(str(err))[:500], "#e53935")
        prov = d.get("provenance")
        if isinstance(prov, dict):
            u = d.get("usage") or {}
            price = (f"${d['cost']:.4f}" if isinstance(d.get("cost"), (int, float)) else _t("неизвестна"))
            self.note(html.escape(_t("Источник: ") + f"{prov.get('provider')} · {prov.get('endpoint')} · " +
                                  _t("модель ") + str(prov.get("actual_model") or prov.get("requested_model")) +
                                  _t(" · токены ") + f"{u.get('input_tokens', 0)}/{u.get('output_tokens', 0)}" +
                                  _t(" · стоимость ") + price))
            self.journal.write("api_turn", provider=self.provider.ID, api_provider=prov.get("provider"),
                               **{k: prov.get(k) for k in ("endpoint", "requested_model", "actual_model",
                                                           "adapter_version", "profile")},
                usage=u, cost=d.get("cost"), subtype=d.get("subtype"))
        denials = d.get("denials") or []
        if denials:
            names = ", ".join(sorted({str(x.get("tool_name")) for x in denials if isinstance(x, dict)}))
            self.note("⛔ " + html.escape(_t(f"Отклонено действий: {len(denials)} ({names})")), "#e0a000")

    def _on_done(self, info):
        self.run = None
        self.run_cwd = None
        changed = []
        if self.turn_snapshot is not None:
            try:
                ch = self.snapshots.changes(self.turn_snapshot)
                changed = ch["modified"] + ch["added"] + ch["deleted"]
            except OSError:
                changed = []
        self.journal.write("run_end", provider=self.provider.ID, ok=info.get("ok"), stopped=info.get("stopped"),
                           exit_code=info.get("exit_code"), session=self.session_id, files_changed=changed,
                           result=(info.get("result") or {}).get("subtype"))
        if changed:
            self.note(html.escape(_t(f"Изменено файлов за ход: {len(changed)}. Их можно просмотреть и откатить: "
                                     "«Изменения».")))
        if self.bridge is not None:
            self.bridge.deny_all(_t("Ход агента завершён."))
        for req in list(self.cards):
            self._drop_card(req)
        if info.get("exit_code") not in (0, None) and not info.get("result") and not info.get("stopped"):
            self.note(html.escape(_t(f"{self.provider.NAME} завершился с кодом {info.get('exit_code')}.")), "#e53935")
        watch = getattr(self.studio.win, "diskwatch", None)
        if watch is not None:
            watch.check_all()  # открытые файлы, которые изменил агент, — сразу
        git = getattr(self.studio.win, "git", None)
        if git is not None and git.panel.isVisible():
            git.panel.refresh()
        self.refresh_state()

    # ------------------------------------------------------------------ подтверждения
    def rule_key(self, req):
        if req.tool_name in self.file_tools():
            return ("edit",)
        if req.tool_name in ("Bash", "PowerShell"):
            return ("cmd", str(req.input.get("command", "")))
        return ("tool", req.tool_name)

    def rule_title(self, req):
        key = self.rule_key(req)
        if key[0] == "edit":
            return _t("Разрешать правки файлов в этом разговоре")
        if key[0] == "cmd":
            return _t("Разрешать эту команду в этом разговоре")
        return _t("Разрешать этот инструмент в этом разговоре")

    def assess(self, req):
        own = getattr(req, "risk", None)        # инструмент DKP OS оценивает риск сам (права команды)
        return own if own is not None else policy.assess(req.tool_name, req.input, self.run_cwd or self.cwd(),
                                                         protected=(APP_ROOT,))

    def unsaved_tabs(self, req):
        """Вкладки с несохранёнными правками файлов, которые меняет запрос."""
        paths = {os.path.normcase(os.path.abspath(p)) for p in edit_paths(req.tool_name, req.input)}
        if not paths:
            return []
        win, out = self.studio.win, []
        for k in range(win.tabs.count()):
            t = win.tabs.widget(k)
            tp = getattr(t, "path", None)
            if tp and getattr(t, "modified", False) and os.path.normcase(os.path.abspath(tp)) in paths:
                out.append(os.path.basename(tp))
        return out

    def other_agents(self, cwd):
        """Агенты, запущенные во встроенном терминале в той же папке."""
        term = getattr(self.studio.win, "terminal", None)
        if term is None:
            return []
        key = os.path.normcase(os.path.abspath(cwd))
        return [getattr(v, "label", "") for v in term.sessions()
                if getattr(v, "important", False) and v.running and v.cwd
                and os.path.normcase(os.path.abspath(v.cwd)) == key]

    def _task(self):
        dev = getattr(self.studio.win, "devtask", None)
        return dev.task() if dev is not None else None

    def _task_root(self):
        """Корень активной задачи разработки (строгий режим) или None."""
        t = self._task()
        return t.root if t is not None else None

    def _task_mode_problem(self):
        """Режимы агента без подтверждения каждой правки недопустимы во время задачи разработки."""
        if self._task_root() is None:
            return ""
        if self.mode in TASK_UNSAFE_MODES.get(self.provider.ID, ()):
            return _t("Во время задачи разработки агент работает только в режиме с подтверждением каждой правки "
                      "(«Спрашивать разрешение») или только для чтения: смените режим в панели агента.")
        return ""

    def _on_request(self, req):
        task = self._task()
        if task is not None and not str(req.tool_name).startswith(TOOLS_PREFIX):
            # охраняемые каталоги для команд: основная копия, работающая DKP OS, данные пользователя
            guarded = (task.repo, APP_ROOT, os.path.expanduser("~"))
            reason = policy.task_violation(req.tool_name, req.input, task.root, protected=(APP_ROOT,),
                                           guarded=guarded)
            if reason:
                # строгий режим задачи разработки: отказ без вопроса, с записью в журнал и аудит
                self.journal.write("approval", provider=self.provider.ID, tool=req.tool_name, decision="task_denied",
                                   reason=reason)
                audit = getattr(getattr(self.studio.win, "core", None), "audit", None)
                if audit is not None:
                    try:
                        audit.record(f"agent:{self.provider.ID}", "agent.tool_request", f"tool:{req.tool_name}",
                                     "deny", reason=reason)
                    except Exception:
                        pass
                self.note(html.escape(_t("Отклонено (задача разработки): ") + reason), "#e53935")
                req.deny(_t("Отклонено DKP OS: ") + reason)
                return
        if str(req.tool_name).startswith(TOOLS_PREFIX):
            # инструмент DKP OS: решение принимает сама DKP OS при исполнении (agents/tools.py) —
            # права, подтверждение операций с побочными эффектами, аудит; двойной вопрос не нужен
            self.journal.write("approval", provider=self.provider.ID, tool=req.tool_name, decision="host_enforced")
            req.allow()
            return
        risk = self.assess(req)
        self.journal.write("approval_request", provider=self.provider.ID, tool=req.tool_name, input=req.input,
                           risk=risk.reasons)
        if not risk.flagged and not self.unsaved_tabs(req) and self.rule_key(req) in self.rules:
            self.approve(req, auto=True)
            return
        card = ApprovalCard(self, req)
        self.cards[req] = card
        self.cards_lay.addWidget(card)
        self.show()
        self.raise_()
        QApplication.alert(self.studio.win)
        card.allow_btn.setFocus()

    def approve(self, req, remember=False, auto=False):
        if self.tracker is not None:
            for path in edit_paths(req.tool_name, req.input):
                self.tracker.capture(path)   # исходная версия — до записи агентом
                self.tracker.touch(path)
        flagged = self.assess(req).flagged
        if remember and not flagged:
            self.rules.add(self.rule_key(req))
        if remember and not flagged and hasattr(req, "allow_session"):
            ok = req.allow_session()
        else:
            ok = req.allow()
        self.journal.write("approval", provider=self.provider.ID, tool=req.tool_name,
                           decision="auto_rule" if auto else ("allow_conversation" if remember and not flagged else "allow"))
        self.refresh_state()
        return ok

    def deny(self, req, reason=""):
        self.journal.write("approval", provider=self.provider.ID, tool=req.tool_name, decision="deny", reason=reason)
        return req.deny(reason or _t("Пользователь отклонил это действие."))

    def _drop_card(self, req):
        card = self.cards.pop(req, None)
        if card is not None:
            card.setParent(None)
            card.deleteLater()

    # ------------------------------------------------------------------ изменения
    def show_changes(self):
        if self.tracker is None:
            self.tracker = ChangeTracker(self.cwd())
            self.tracker.start()
        dlg = ChangesDialog(self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        self._changes = dlg
        return dlg

    def revert(self, path):
        from PySide6.QtCore import QFile

        def remove(p):
            ok = QFile.moveToTrash(p)
            return ok[0] if isinstance(ok, tuple) else ok

        ok = self.tracker.revert(path, remove=remove)
        self.journal.write("revert_file", provider=self.provider.ID, path=path, ok=ok)
        watch = getattr(self.studio.win, "diskwatch", None)
        if watch is not None:
            watch.check_all()
        if ok:
            self.note(html.escape(_t("Изменения агента отменены: ")) + _file_link(path))
        return ok

    def rollback(self, snap, what=""):
        """Вернуть папку к снимку (ход или начало разговора). Новые файлы — в корзину."""
        if snap is None or self.running:
            return []
        from PySide6.QtCore import QFile

        def remove(p):
            ok = QFile.moveToTrash(p)
            return ok[0] if isinstance(ok, tuple) else ok

        done = self.snapshots.restore(snap, remove=remove)
        self.journal.write("rollback", provider=self.provider.ID, cwd=snap.workspace, snapshot=snap.id, what=what,
                           files=done)
        watch = getattr(self.studio.win, "diskwatch", None)
        if watch is not None:
            watch.check_all()
        self.note(html.escape(_t(f"Откат ({what}): восстановлено файлов: {len(done)}.")), "#43a047")
        return done

    def shutdown(self):
        if self.running:
            self.run.stop()
        if self.bridge is not None:
            self.bridge.close()
