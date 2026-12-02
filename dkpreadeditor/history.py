# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""История изменений: версии файлов в отдельном файле .dkp-history.sqlite в папке проекта.

Открытие документа ничего не создаёт рядом с ним (D-034): если в папке ещё нет истории, исходное
состояние хранится в памяти и записывается при первом сохранении. Так просмотр канонических текстов
(например, протоколов в чужом репозитории) не оставляет следов в их папке.

Версия записывается при каждом сохранении (ручном и автосохранении). Автосохранения, сделанные
чаще, чем раз в AUTO_MERGE_SECONDS, объединяются в одну версию, чтобы история не разрасталась.
"""
import difflib
import hashlib
import os
import sqlite3
import time
import zlib

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QSplitter, QListWidget, QListWidgetItem, QPlainTextEdit, QLabel,
    QPushButton, QCheckBox, QMessageBox, QFileDialog, QWidget)
from PySide6.QtGui import QFont

from .i18n import _t
from .utils import settings, data_dir, APP_NAME

DB_NAME = ".dkp-history.sqlite"
AUTO_MERGE_SECONDS = 120
MAX_SNAPSHOT = 150 * 1024 * 1024
TEXT_EXTS = {".txt", ".md", ".tex", ".bib", ".sty", ".cls", ".csv", ".tsv", ".log", ".ini", ".cfg", ".json",
             ".xml", ".yaml", ".yml", ".py", ".js", ".ts", ".css", ".html", ".htm", ".rtf", ".fb2", ".c", ".h",
             ".cpp", ".java", ".cs", ".sql", ".bat", ".ps1", ".sh", ".toml", ".srt", ".ltx"}
KIND_TITLES = {"open": _t("при открытии"), "auto": _t("автосохранение"), "save": _t("сохранение"), "before-restore": _t("перед откатом"),
               "restore": _t("откат")}

_open = {}


def max_versions():
    return settings().value("history/max_versions", 200, type=int)


def _hide(path):
    from .core.platform import hide_file
    hide_file(path)


class History:
    def __init__(self, project_dir):
        self.project_dir = os.path.abspath(project_dir)
        path = os.path.join(self.project_dir, DB_NAME)
        try:
            new = not os.path.exists(path)
            self.conn = sqlite3.connect(path)
            self.conn.execute("PRAGMA journal_mode=DELETE")
            if new:
                _hide(path)
        except sqlite3.Error:
            # папка только для чтения — храним историю у себя
            key = hashlib.sha1(self.project_dir.lower().encode()).hexdigest()[:16]
            d = data_dir() / "history"
            d.mkdir(exist_ok=True)
            path = str(d / f"{key}.sqlite")
            self.conn = sqlite3.connect(path)
        self.path = path
        self.conn.execute("CREATE TABLE IF NOT EXISTS versions (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                          "file TEXT NOT NULL, ts REAL NOT NULL, kind TEXT NOT NULL, size INTEGER, "
                          "sha TEXT, data BLOB)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_file ON versions(file, ts)")
        self.conn.commit()

    def _key(self, file_path):
        p = os.path.abspath(file_path)
        try:
            rel = os.path.relpath(p, self.project_dir)
        except ValueError:
            return p.replace("\\", "/")
        return (p if rel.startswith("..") else rel).replace("\\", "/")

    def record(self, file_path, kind="save", data=None):
        """Записать версию файла; ``data`` — содержимое, снятое раньше (исходное состояние при открытии)."""
        if data is None:
            try:
                if not os.path.isfile(file_path) or os.path.getsize(file_path) > MAX_SNAPSHOT:
                    return False
                with open(file_path, "rb") as f:
                    data = f.read()
            except OSError:
                return False
        key = self._key(file_path)
        sha = hashlib.sha1(data).hexdigest()
        now = time.time()
        last = self.conn.execute("SELECT id, ts, kind, sha FROM versions WHERE file=? ORDER BY ts DESC LIMIT 1",
                                 (key,)).fetchone()
        if last and last[3] == sha:
            return False
        blob = zlib.compress(data, 6)
        if last and kind == "auto" and last[2] == "auto" and now - last[1] < AUTO_MERGE_SECONDS:
            self.conn.execute("UPDATE versions SET ts=?, size=?, sha=?, data=? WHERE id=?",
                              (now, len(data), sha, blob, last[0]))
        else:
            self.conn.execute("INSERT INTO versions(file, ts, kind, size, sha, data) VALUES (?,?,?,?,?,?)",
                              (key, now, kind, len(data), sha, blob))
        keep = max_versions()
        self.conn.execute("DELETE FROM versions WHERE file=? AND id NOT IN (SELECT id FROM versions WHERE file=? "
                          "ORDER BY ts DESC LIMIT ?)", (key, key, keep))
        self.conn.commit()
        return True

    def versions(self, file_path):
        return self.conn.execute("SELECT id, ts, kind, size FROM versions WHERE file=? ORDER BY ts DESC",
                                 (self._key(file_path),)).fetchall()

    def data(self, vid):
        row = self.conn.execute("SELECT data FROM versions WHERE id=?", (vid,)).fetchone()
        return zlib.decompress(row[0]) if row else None

    def delete(self, vid):
        self.conn.execute("DELETE FROM versions WHERE id=?", (vid,))
        self.conn.commit()


MAX_PENDING_SNAPSHOT = 32 * 1024 * 1024  # исходное состояние в памяти до первого сохранения


def exists_in(project_dir):
    """В папке уже есть история (файл создан раньше — пользователем или версией 1.4)."""
    return bool(project_dir) and os.path.isfile(os.path.join(project_dir, DB_NAME))


def snapshot(paths):
    """Содержимое файлов для отложенной версии «при открытии»: {путь: байты}."""
    out = {}
    for p in paths:
        try:
            if os.path.isfile(p) and os.path.getsize(p) <= MAX_PENDING_SNAPSHOT:
                with open(p, "rb") as f:
                    out[p] = f.read()
        except OSError:
            pass
    return out


def for_dir(project_dir):
    if not project_dir or not os.path.isdir(project_dir):
        return None
    key = os.path.normcase(os.path.abspath(project_dir))
    if key not in _open:
        try:
            _open[key] = History(project_dir)
        except sqlite3.Error:
            return None
    return _open[key]


# ====================================================================== папка проекта
def default_project_dir(path):
    if not path:
        return None
    saved = settings().value("project_dir/" + os.path.abspath(path).lower(), "")
    if saved and os.path.isdir(saved):
        return saved
    return os.path.dirname(os.path.abspath(path))


def remember_project_dir(path, folder):
    if path:
        settings().setValue("project_dir/" + os.path.abspath(path).lower(), folder)


# ====================================================================== окно истории
def _decode(data):
    for enc in ("utf-8", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


class HistoryDialog(QDialog):
    """Список версий файла, просмотр/сравнение и откат."""

    def __init__(self, hist: History, file_path, parent=None, restore_cb=None):
        super().__init__(parent)
        self.hist = hist
        self.file_path = file_path
        self.restore_cb = restore_cb
        self.setWindowTitle(_t("История изменений — ") + os.path.basename(file_path))
        self.resize(980, 640)
        lay = QVBoxLayout(self)
        info = QLabel(_t("Версии хранятся в файле ") + f"<b>{hist.path}</b>")
        info.setWordWrap(True)
        lay.addWidget(info)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._show)
        split.addWidget(self.list)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.diff_cb = QCheckBox(_t("Показать отличия от текущего файла"))
        self.diff_cb.setChecked(True)
        self.diff_cb.toggled.connect(lambda _: self._show(self.list.currentItem()))
        rl.addWidget(self.diff_cb)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("Consolas", 9))
        rl.addWidget(self.preview)
        split.addWidget(right)
        split.setSizes([300, 680])
        lay.addWidget(split, 1)
        row = QHBoxLayout()
        self.b_restore = QPushButton(_t("Откатить к этой версии"))
        self.b_restore.clicked.connect(self._restore)
        b_save = QPushButton(_t("Сохранить версию как…"))
        b_save.clicked.connect(self._save_as)
        b_del = QPushButton(_t("Удалить версию"))
        b_del.clicked.connect(self._delete)
        b_close = QPushButton(_t("Закрыть"))
        b_close.clicked.connect(self.reject)
        for b in (self.b_restore, b_save, b_del):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(b_close)
        lay.addLayout(row)
        self._fill()

    def _fill(self):
        self.list.clear()
        for vid, ts, kind, size in self.hist.versions(self.file_path):
            t = time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(ts))
            sz = f"{size} " + _t("Б") if size < 1024 else f"{size / 1024:,.1f} ".replace(",", " ") + _t("КБ")
            it = QListWidgetItem(f"{t}   ·   {_t(KIND_TITLES.get(kind, kind))}   ·   {sz}")
            it.setData(Qt.UserRole, vid)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.preview.setPlainText(_t("Для этого файла ещё нет сохранённых версий."))
        self.b_restore.setEnabled(self.list.count() > 0)

    def _show(self, it):
        if it is None:
            return
        data = self.hist.data(it.data(Qt.UserRole))
        if data is None:
            return
        ext = os.path.splitext(self.file_path)[1].lower()
        if ext not in TEXT_EXTS:
            self.preview.setPlainText(_t("Двоичный файл — предпросмотр недоступен.\n\nРазмер версии: ")
                                      + f"{len(data):,}".replace(",", " ") + _t(" байт.\n\n")
                                      + _t("Версию можно восстановить или сохранить как отдельный файл."))
            return
        old = _decode(data)
        if self.diff_cb.isChecked() and os.path.exists(self.file_path):
            with open(self.file_path, "rb") as f:
                cur = _decode(f.read())
            diff = list(difflib.unified_diff(old.splitlines(), cur.splitlines(),
                                             _t("версия"), _t("текущий файл"), lineterm="", n=2))
            self.preview.setPlainText("\n".join(diff) if diff else _t("Версия совпадает с текущим файлом."))
        else:
            self.preview.setPlainText(old)

    def _current_id(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _restore(self):
        vid = self._current_id()
        if vid is None:
            return
        if QMessageBox.question(self, APP_NAME, _t("Откатить файл к выбранной версии?\n"
                                                   "Текущее состояние тоже сохранится в истории.")) != QMessageBox.Yes:
            return
        data = self.hist.data(vid)
        if self.restore_cb:
            self.restore_cb(data)
        self.accept()

    def _save_as(self):
        vid = self._current_id()
        if vid is None:
            return
        base, ext = os.path.splitext(self.file_path)
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить версию как"), base + _t("_версия") + ext)
        if path:
            from .officeio import _atomic_bytes  # атомарно (DKP-DEV-001.18)
            _atomic_bytes(path, self.hist.data(vid))

    def _delete(self):
        vid = self._current_id()
        if vid is not None and QMessageBox.question(self, APP_NAME, _t("Удалить эту версию из истории?")) == QMessageBox.Yes:
            self.hist.delete(vid)
            self._fill()
