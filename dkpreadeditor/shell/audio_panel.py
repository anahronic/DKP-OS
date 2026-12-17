# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель DKP Audio Studio (DKP-DEV-011-R1, этап G): собственный интерфейс DKP OS для звуковой студии, которая
работает в отдельном процессе песочницы isolated. Код студии в процесс DKP OS не загружается: панель вызывает
только команды ``as.*`` через реестр команд (без блокировки интерфейса — ``submit``).

* **Проект** — проекты в папке студии, новый проект, сохранение, отмена/повтор, звуковое устройство (через DKP OS,
  по правам audio.playback / audio.record), транспорт (воспроизведение, запись, петля), громкость мастера в
  режиме EBU (M, S, I, LRA, true peak) со сбросом.
* **Микшер** — дорожки (громкость, панорама, mute, solo, запись, мониторинг), новые дорожки, импорт аудиофайла
  (файл выбирает пользователь; DKP OS копирует его в папку студии — сама студия вне своей папки ничего не читает).
* **Live** — сетка сцен и дорожек: запуск клипа и сцены на границе квантования, остановка, возврат к аранжировке,
  паника, запись исполнения в аранжировку, запись в пустой слот, клип из аранжировки в слот, темп сцены.
* **Экспорт** — формат, частота, разрядность, дизеринг, нормализация громкости, стемы; отчёт о громкости и
  проверках; копия результата — туда, куда укажет пользователь.
* **Реставрация** — анализ клипа (щелчки, гул, клиппинг), цепочка обработки, прослушивание A/B (числа), применение
  (новый дубль клипа, исходник не меняется; отмена).
* **Плагины** — поиск CLAP и VST3 в стандартных папках (право plugins.read), вставка на дорожку, параметры,
  окно плагина, состояние.
"""
from __future__ import annotations

import collections
import json
import os
import shutil
import time
import uuid

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from ..core import safefile
from ..core.commands import USER, CommandError
from ..i18n import _t

QUANTS = ["none", "1/16", "1/8", "1/4", "1/2", "1 bar", "2 bars", "4 bars"]
FORMATS = ["WAV", "AIFF", "FLAC", "W64", "RF64", "OGG", "OPUS", "MP3"]
RATES = [44100, 48000, 88200, 96000]


def pretty(v) -> str:
    return json.dumps(v, ensure_ascii=False, indent=1, default=str)


def fmt_db(v, unit) -> str:
    return "—" if v is None else f"{v:.1f} {unit}"


def inbox_name(path: str) -> str:
    """The name of the copy handed to the studio: a unique prefix and the user's file name, with the characters some
    systems allow in a name but no copy may carry replaced (":" makes a Windows stream, "\\" a folder) — "Intro: Take
    2.wav" is imported, not refused (audit 2, L3)."""
    base = "".join("_" if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in os.path.basename(path)) or "audio"
    return f"{uuid.uuid4().hex[:8]}-{base}"


def _copy_to(src, path: str) -> None:
    src.seek(0)
    with open(path, "xb") as out:
        shutil.copyfileobj(src, out, 1 << 20)


class AudioPanel(QWidget):
    def __init__(self, parent, registry, state_dir: str | None = None):
        super().__init__(parent)
        self.registry = registry
        self.state_dir = state_dir
        self.setObjectName("dkp-as-panel")
        self.project = None
        self._pending = 0
        self._queue = collections.deque()
        self._busy = False
        self._running_poll = False
        lay = QVBoxLayout(self)
        note = QLabel(_t("DKP Audio Studio работает в отдельном процессе песочницы (без сети). Звуковая карта — "
                         "только через DKP OS и только с выданными правами; файлы — только из папки студии."))
        note.setWordWrap(True)
        lay.addWidget(note)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._project_tab(), _t("Проект"))
        self.tabs.addTab(self._mixer_tab(), _t("Микшер"))
        self.tabs.addTab(self._live_tab(), _t("Live"))
        self.tabs.addTab(self._export_tab(), _t("Экспорт"))
        self.tabs.addTab(self._restore_tab(), _t("Реставрация"))
        self.tabs.addTab(self._plugins_tab(), _t("Плагины"))
        self.tabs.addTab(self._edit_tab(), _t("MIDI и автоматизация"))
        lay.addWidget(self.tabs, 1)
        self.status = QLabel("")
        lay.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        QTimer.singleShot(0, self.refresh_all)

    # ------------------------------------------------------------------ команды
    def call(self, cid: str, params: dict | None, done=None, what: str = "", quiet: bool = False,
             poll: bool = False):
        """Команда студии без блокировки интерфейса; итог — ``done(результат)`` или сообщение об ошибке.

        Команды выполняются строго по очереди, в порядке действий пользователя: асинхронная отправка без очереди
        могла поменять их местами («Сохранить», затем «Новый проект» — и сохранялся уже новый проект).
        Периодический опрос (``poll``) не встаёт в очередь за командой пользователя и не дублируется — он
        пропускается до следующего такта."""
        if poll and ((self._busy and not self._running_poll) or any(q[0] == cid for q in self._queue)):
            return
        self._queue.append((cid, params or {}, done, what, quiet, poll))
        self._pump()

    def _alive(self) -> bool:
        """The panel still exists (the dock is closed and the widget deleted when the studio stops; a reply or a
        queued command that arrives after that is dropped)."""
        try:
            from shiboken6 import isValid
        except ImportError:                    # pragma: no cover
            return True
        return isValid(self) and isValid(self.status)

    def _pump(self):
        if self._busy or not self._queue or not self._alive():
            return
        cid, params, done, what, quiet, poll = self._queue.popleft()
        self._busy = True
        self._running_poll = poll
        self._pending += 1
        if not quiet:
            self.status.setText(_t("Выполняется: ") + (what or cid))

        def on_done(ok, value):
            self._pending -= 1
            self._busy = False
            if not self._alive():
                return
            try:
                if ok:
                    if not quiet:
                        self.status.setText(_t("Готово: ") + (what or cid))
                    if done is not None:
                        done(value)
                else:
                    msg = value.message if isinstance(value, CommandError) else str(value)
                    self.status.setText(_t("Ошибка: ") + msg)
            finally:
                QTimer.singleShot(0, self._pump)
        try:
            self.registry.submit(cid, params, USER, on_done=on_done)
        except CommandError as e:
            on_done(False, e)

    def available(self) -> bool:
        try:
            self.registry.get("as.status")
            return True
        except Exception:                      # noqa: BLE001 — студия не запущена
            return False

    def refresh_all(self):
        if not self.available():
            self.status.setText(_t("DKP Audio Studio не запущена: включите подсистему в «Подсистемах»."))
            return
        self.refresh_projects()
        self.refresh_state()
        self.refresh_devices()

    def poll(self):
        if not self.isVisible() or not self.available() or self._pending > 4:
            return
        self.call("as.status", {}, self._show_status, quiet=True, poll=True)
        self.call("as.meter.loudness", {}, self._show_loudness, quiet=True, poll=True)
        if self.tabs.currentIndex() == 2:
            self.call("as.live.poll", {}, self._show_live, quiet=True, poll=True)
        if self.tabs.currentIndex() == 1:
            self.call("as.meter.tracks", {}, self._show_meters, quiet=True, poll=True)

    def _show_meters(self, r):
        """Post-fader peak / RMS of every track (dBFS) in the mixer's level column."""
        meters = (r or {}).get("tracks") or {}
        tracks = [t for t in (self.project or {}).get("tracks", []) if t["kind"] != "master"]
        for row, t in enumerate(tracks):
            if row >= self.mixer.rowCount():
                break
            m = meters.get(t["id"]) or {}
            pk, rms = m.get("peak_db"), m.get("rms_db")
            text = "—" if pk is None else f"{pk:.1f} / {rms:.1f}" if rms is not None else f"{pk:.1f}"
            it = QTableWidgetItem(text)
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            if pk is not None and pk > -0.1:
                it.setBackground(QColor("#e06060"))       # at or over full scale
            self.mixer.setItem(row, 7, it)

    # ------------------------------------------------------------------ проект и транспорт
    def _project_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.projects = QListWidget()
        self.projects.setMaximumHeight(120)
        row.addWidget(self.projects, 1)
        col = QVBoxLayout()
        for title, fn in ((_t("Открыть"), self.open_project), (_t("Новый…"), self.new_project),
                          (_t("Сохранить"), lambda: self.call("as.project.save", {}, lambda r: self.refresh_state(),
                                                              _t("сохранение"))),
                          (_t("Отменить"), lambda: self.call("as.edit.undo", {}, lambda r: self.refresh_state())),
                          (_t("Повторить"), lambda: self.call("as.edit.redo", {}, lambda r: self.refresh_state()))):
            b = QPushButton(title)
            b.clicked.connect(fn)
            col.addWidget(b)
        row.addLayout(col)
        lay.addLayout(row)
        dev = QHBoxLayout()
        self.devices = QComboBox()
        self.dev_mode = QComboBox()
        self.dev_mode.addItems([_t("вывод"), _t("ввод"), _t("ввод и вывод")])
        b = QPushButton(_t("Выбрать устройство"))
        b.clicked.connect(self.select_device)
        dev.addWidget(QLabel(_t("Устройство:")))
        dev.addWidget(self.devices, 1)
        dev.addWidget(self.dev_mode)
        dev.addWidget(b)
        lay.addLayout(dev)
        tr = QHBoxLayout()
        for title, cid in ((_t("▶ Воспроизвести"), "as.transport.play"), (_t("■ Стоп"), "as.transport.stop"),
                           (_t("● Запись"), "as.record.start"), (_t("Остановить запись"), "as.record.stop")):
            b = QPushButton(title)
            b.clicked.connect(lambda _c=False, c=cid: self.call(c, self._record_params() if c == "as.record.start"
                                                                else {}, lambda r: self.refresh_state()))
            tr.addWidget(b)
        self.punch = QCheckBox(_t("Punch: только в пределах петли"))
        tr.addWidget(self.punch)
        self.loop_on = QCheckBox(_t("Петля, с:"))
        self.loop_a = QDoubleSpinBox()
        self.loop_b = QDoubleSpinBox()
        for s in (self.loop_a, self.loop_b):
            s.setRange(0, 36000)
            s.setDecimals(2)
        self.loop_b.setValue(8.0)
        self.loop_on.toggled.connect(self.set_loop)
        tr.addWidget(self.loop_on)
        tr.addWidget(self.loop_a)
        tr.addWidget(self.loop_b)
        lay.addLayout(tr)
        self.transport_label = QLabel("")
        lay.addWidget(self.transport_label)
        meter = QGridLayout()
        self.loud = {}
        for i, (key, title) in enumerate((("momentary", "M"), ("short_term", "S"), ("integrated", "I"),
                                          ("lra", "LRA"), ("true_peak_dbtp", _t("True peak")),
                                          ("max_short_term", _t("макс. S")))):
            meter.addWidget(QLabel(title), 0, i)
            lab = QLabel("—")
            lab.setObjectName(f"loud-{key}")
            meter.addWidget(lab, 1, i)
            self.loud[key] = lab
        b = QPushButton(_t("Сброс измерителя"))
        b.clicked.connect(lambda: self.call("as.meter.control", {"op": "reset"}))
        meter.addWidget(b, 1, 6)
        lay.addWidget(QLabel(_t("Громкость мастера (EBU R 128, режим EBU):")))
        lay.addLayout(meter)
        lay.addStretch(1)
        return w

    def refresh_projects(self):
        def show(r):
            self.projects.clear()
            self.projects.addItems(r.get("projects", []))
        self.call("as.project.list", {}, show, quiet=True)

    def _keep_unsaved(self, then) -> None:
        """Before another project replaces this one: unsaved changes are saved, discarded or the action is
        cancelled — by the user, never silently."""
        if not (self.project or {}).get("dirty"):
            then(False)
            return
        ans = QMessageBox.question(self, _t("Несохранённые изменения"),
                                   _t("В проекте есть несохранённые изменения. Сохранить их?"),
                                   QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if ans == QMessageBox.Save:
            self.call("as.project.save", {}, lambda r: then(False), _t("сохранение"))
        elif ans == QMessageBox.Discard:
            then(True)

    def open_project(self):
        it = self.projects.currentItem()
        if it is None:
            return
        path = it.text()
        self._keep_unsaved(lambda discard: self.call("as.project.open", {"path": path, "discard_changes": discard},
                                                     self._opened, _t("открытие проекта")))

    def _opened(self, r):
        """After open: an autosave newer than the project or a recording cut off by a crash — the user decides."""
        self.refresh_state()
        rec = (r or {}).get("recovery") or {}
        a = rec.get("autosave")
        if a and a.get("damaged"):
            self.status.setText(_t("Автосохранение повреждено и не загружено") +
                                (f" ({_t('сохранено как')} {a['kept_as']})" if a.get("kept_as") else ""))
        elif a:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(a["saved_at"]))
            ans = QMessageBox.question(self, _t("Восстановление"),
                                       _t("Найдено автосохранение, более новое, чем сохранённый проект. "
                                          "Восстановить его? «Нет» — удалить его; закрыть окно — решить позже "
                                          "(оно будет отложено в папку автосохранения).") + "\n" + when,
                                       QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
            # audit 2, M3: only an explicit "No" discards; closing the question keeps the autosave aside
            act = {QMessageBox.Yes: "autosave", QMessageBox.No: "discard"}.get(ans, "keep")

            def done(r):
                self.refresh_state()
                if r and r.get("kept_as"):
                    self.status.setText(_t("Автосохранение отложено: ") + r["kept_as"])
                # restored: the takes found at open (none of them is in the autosave); otherwise the studio's new list
                self._offer_takes(rec if act == "autosave" else ((r or {}).get("recovery") or {}))
            self.call("as.project.recover", {"action": act}, done, _t("восстановление"))
            return                                   # the takes are offered once the autosave is decided
        self._offer_takes(rec)

    def _offer_takes(self, rec):
        for t in rec.get("takes", []):
            if t.get("error") or not t.get("frames"):
                continue
            secs = t["frames"] / float(t.get("sample_rate") or 48000)
            ans = QMessageBox.question(self, _t("Восстановление"),
                                       _t("Найдена прерванная запись. Добавить её на дорожку?") +
                                       f"\n{t['rel_path']} — {t['frames']} ({secs:.1f} s)")
            if ans == QMessageBox.Yes:
                self.call("as.project.recover", {"action": "take", "rel_path": t["rel_path"]},
                          lambda _r: self.refresh_state(), _t("восстановление"))

    def new_project(self):
        name, ok = QInputDialog.getText(self, _t("Новый проект"), _t("Название"))
        if ok and name.strip():
            self._keep_unsaved(lambda discard: self.call(
                "as.project.new", {"name": name.strip(), "discard_changes": discard},
                lambda r: (self.refresh_projects(), self.refresh_state()), _t("новый проект")))

    def refresh_devices(self):
        def show(r):
            self.devices.clear()
            for d in r.get("test", []):
                self.devices.addItem(d["label"], d["id"])
            for d in r.get("physical", []):
                self.devices.addItem(f"{d.get('name', d['id'])}", d["id"])
            if r.get("error"):
                self.status.setText(str(r["error"]))
        self.call("as.audio.devices", {}, show, quiet=True)

    def select_device(self):
        dev = self.devices.currentData()
        if dev is None:
            return
        self.call("as.audio.select", {"device_id": dev, "mode": self.dev_mode.currentIndex() + 1},
                  None, _t("выбор устройства"))

    def _record_params(self) -> dict:
        """Punch-in/out: the take keeps only what was recorded between the loop's start and end."""
        if not self.punch.isChecked():
            return {}
        sr = (self.project or {}).get("sample_rate", 48000)
        return {"punch_in": int(self.loop_a.value() * sr), "punch_out": int(self.loop_b.value() * sr)}

    def set_loop(self, on):
        sr = (self.project or {}).get("sample_rate", 48000)
        a, b = int(self.loop_a.value() * sr), int(self.loop_b.value() * sr)
        if on and b <= a:
            self.status.setText(_t("Петля: конец должен быть позже начала"))
            self.loop_on.setChecked(False)
            return
        self.call("as.transport.loop", {"start": a, "end": max(b, a + 1), "enabled": bool(on)})

    def _show_status(self, st):
        sr = (self.project or {}).get("sample_rate", 48000) or 48000
        pos = st.get("position", 0) / float(sr)
        self.transport_label.setText(f"{st.get('state', '?')}  {pos:8.2f} s  {_t('ревизия')} {st.get('revision')}"
                                     + (f"  {st['device']}" if st.get("device") else ""))

    def _show_loudness(self, r):
        lo = r.get("loudness") or {}
        for key, lab in self.loud.items():
            v = lo.get(key)
            lab.setText(fmt_db(v, "LU" if key == "lra" else ("dBTP" if key == "true_peak_dbtp" else "LUFS")))

    def refresh_state(self):
        self.call("as.project.state", {}, self._show_state, quiet=True)

    def _show_state(self, st):
        self.project = st
        self._fill_mixer()
        self._fill_live_grid()
        self._fill_clip_lists()
        self._fill_edit_lists()
        self._fill_clips()

    # ------------------------------------------------------------------ микшер
    def _mixer_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        for title, kind in ((_t("+ Аудиодорожка"), "audio"), (_t("+ Инструмент"), "instrument"),
                            (_t("+ Возврат"), "aux")):
            b = QPushButton(title)
            b.clicked.connect(lambda _c=False, k=kind: self.call("as.track.add", {"kind": k},
                                                                 lambda r: self.refresh_state()))
            row.addWidget(b)
        b = QPushButton(_t("Импорт аудиофайла…"))
        b.clicked.connect(self.import_audio)
        row.addWidget(b)
        lay.addLayout(row)
        self.mixer = QTableWidget(0, 8)
        self.mixer.setHorizontalHeaderLabels([_t("Дорожка"), _t("Тип"), _t("Громкость, дБ"), _t("Панорама"),
                                              "Mute", "Solo", _t("Запись"), _t("Уровень, dBFS (пик / RMS)")])
        self.mixer.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.mixer, 1)
        lay.addWidget(QLabel(_t("Клипы на таймлайне")))
        self.clips = QTableWidget(0, 4)
        self.clips.setHorizontalHeaderLabels([_t("Клип"), _t("Дорожка"), _t("Начало, с"), _t("Длина, с")])
        self.clips.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.clips.setEditTriggers(QTableWidget.NoEditTriggers)
        self.clips.setSelectionBehavior(QTableWidget.SelectRows)
        lay.addWidget(self.clips, 1)
        row = QHBoxLayout()
        for title, fn in ((_t("Переместить…"), self.move_clip), (_t("Разрезать…"), self.split_clip),
                          (_t("Обрезать…"), self.trim_clip), (_t("Удалить клип"), self.delete_clip)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        return w

    def _fill_clips(self):
        clips = (self.project or {}).get("clips", [])
        names = {t["id"]: t["name"] for t in (self.project or {}).get("tracks", [])}
        cur = self.selected_clip()
        self.clips.setRowCount(len(clips))
        for r, c in enumerate(clips):
            it = QTableWidgetItem(c["name"] or c["id"])
            it.setData(Qt.UserRole, c["id"])
            self.clips.setItem(r, 0, it)
            self.clips.setItem(r, 1, QTableWidgetItem(names.get(c["track_id"], c["track_id"])))
            self.clips.setItem(r, 2, QTableWidgetItem(f"{c['start_s']:.3f}"))
            self.clips.setItem(r, 3, QTableWidgetItem(f"{c['length_s']:.3f}"))
            if c["id"] == cur:
                self.clips.selectRow(r)

    def selected_clip(self):
        r = self.clips.currentRow() if hasattr(self, "clips") else -1
        it = self.clips.item(r, 0) if r >= 0 else None
        return it.data(Qt.UserRole) if it is not None else None

    def _clip_info(self):
        cid = self.selected_clip()
        return next((c for c in (self.project or {}).get("clips", []) if c["id"] == cid), None)

    def move_clip(self):
        c = self._clip_info()
        if c is None:
            return
        v, ok = QInputDialog.getDouble(self, _t("Переместить клип"), _t("Новое начало, с"), c["start_s"], 0.0, 36000.0, 3)
        if ok:
            self.call("as.clip.move", {"clip_id": c["id"], "start_s": v}, self._after_edit, _t("перемещение клипа"))

    def split_clip(self):
        c = self._clip_info()
        if c is None:
            return
        mid = c["start_s"] + c["length_s"] / 2
        v, ok = QInputDialog.getDouble(self, _t("Разрезать клип"), _t("Точка разреза, с"), mid, c["start_s"],
                                       c["start_s"] + c["length_s"], 3)
        if ok:
            self.call("as.clip.split", {"clip_id": c["id"], "at_s": v}, self._after_edit, _t("разрез клипа"))

    def trim_clip(self):
        c = self._clip_info()
        if c is None:
            return
        a, ok = QInputDialog.getDouble(self, _t("Обрезать клип"), _t("Начало, с"), c["start_s"], c["start_s"],
                                       c["start_s"] + c["length_s"], 3)
        if not ok:
            return
        b, ok = QInputDialog.getDouble(self, _t("Обрезать клип"), _t("Конец, с"), c["start_s"] + c["length_s"], a,
                                       c["start_s"] + c["length_s"], 3)
        if ok:
            self.call("as.clip.trim", {"clip_id": c["id"], "start_s": a, "end_s": b}, self._after_edit,
                      _t("обрезка клипа"))

    def delete_clip(self):
        c = self._clip_info()
        if c is not None:
            self.call("as.clip.delete", {"clip_id": c["id"]}, self._after_edit, _t("удаление клипа"))

    def _fill_mixer(self):
        tracks = [t for t in (self.project or {}).get("tracks", []) if t["kind"] != "master"]
        self.mixer.setRowCount(len(tracks))
        for r, t in enumerate(tracks):
            self.mixer.setItem(r, 0, QTableWidgetItem(t["name"]))
            self.mixer.setItem(r, 1, QTableWidgetItem(t["kind"]))
            g = QDoubleSpinBox()
            g.setRange(-120.0, 24.0)
            g.setDecimals(1)
            g.setValue(t["gain_db"])
            g.editingFinished.connect(lambda tid=t["id"], s=g: self.call("as.track.set",
                                                                         {"track_id": tid, "gain_db": s.value()},
                                                                         self._after_edit))
            self.mixer.setCellWidget(r, 2, g)
            p = QDoubleSpinBox()
            p.setRange(-1.0, 1.0)
            p.setSingleStep(0.1)
            p.setValue(t["pan"])
            p.editingFinished.connect(lambda tid=t["id"], s=p: self.call("as.track.set",
                                                                         {"track_id": tid, "pan": s.value()},
                                                                         self._after_edit))
            self.mixer.setCellWidget(r, 3, p)
            for col, key, cid, arg in ((4, "muted", "as.track.set", "muted"), (5, "solo", "as.track.set", "solo"),
                                       (6, "armed", "as.track.arm", "armed")):
                cb = QCheckBox()
                cb.setChecked(bool(t.get(key)))
                cb.toggled.connect(lambda on, tid=t["id"], c=cid, a=arg: self.call(c, {"track_id": tid, a: bool(on)},
                                                                                         self._after_edit))
                self.mixer.setCellWidget(r, col, cb)

    def _after_edit(self, _r=None):
        """После изменения дорожки — свежее состояние проекта (то, что действительно применила студия)."""
        self.refresh_state()

    def current_track(self, audio_only=False):
        r = self.mixer.currentRow()
        tracks = [t for t in (self.project or {}).get("tracks", []) if t["kind"] != "master"]
        if 0 <= r < len(tracks):
            return tracks[r]
        cand = [t for t in tracks if not audio_only or t["kind"] == "audio"]
        return cand[0] if cand else None

    def import_audio(self):
        """The user picks a file; DKP OS copies it into the studio's folder; the studio imports it from there."""
        tr = self.current_track(audio_only=True)
        if tr is None or tr["kind"] != "audio" or not self.state_dir:
            self.status.setText(_t("Выберите аудиодорожку (или создайте её)"))
            return
        path, _f = QFileDialog.getOpenFileName(self, _t("Импорт аудиофайла"), "",
                                               _t("Звук (*.wav *.aif *.aiff *.flac *.ogg *.mp3)"))
        if path:
            self.import_file(path, tr["id"])

    def import_file(self, path: str, track_id: str, start_s: float = 0.0):
        """The copy goes into the studio's own folder without following links (audit R1-6: the sandboxed studio
        writes there too and could put a link in place of ``inbox``); the studio removes it after the import."""
        name = inbox_name(path)

        def copy(dst):
            with open(path, "rb") as src:
                shutil.copyfileobj(src, dst, 1 << 20)
        try:
            safefile.create_inside(self.state_dir, "inbox", name, copy)
        except OSError as e:
            self.status.setText(_t("Импорт отклонён: ") + str(e))
            return
        self.call("as.clip.import", {"path": f"inbox/{name}", "track_id": track_id, "start_s": start_s},
                  lambda r: self.refresh_state(), _t("импорт"))

    # ------------------------------------------------------------------ Live
    def _live_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.quant = QComboBox()
        self.quant.addItems(QUANTS)
        self.quant.setCurrentText("1 bar")
        self.quant.activated.connect(lambda _i: self.call("as.live.quantization", {"value": self.quant.currentText()}))
        row.addWidget(QLabel(_t("Квантование:")))
        row.addWidget(self.quant)
        for title, fn in ((_t("Стоп всё"), lambda: self.call("as.live.stop_all", {})),
                          (_t("К аранжировке"), lambda: self.call("as.live.back", {})),
                          (_t("Паника"), lambda: self.call("as.live.panic", {})),
                          (_t("Сцена ▶"), self.launch_scene),
                          (_t("Стоп дорожки"), self.stop_track)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.capture = QCheckBox(_t("Записывать исполнение в аранжировку"))
        self.capture.toggled.connect(lambda on: self.call("as.live.capture.start" if on else "as.live.capture.stop",
                                                          {}, lambda r: self.refresh_state()))
        row.addWidget(self.capture)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.clip_for_slot = QComboBox()
        b = QPushButton(_t("Клип → выбранный слот"))
        b.clicked.connect(self.put_clip)
        b2 = QPushButton(_t("Записать в слот"))
        b2.clicked.connect(self.record_slot)
        b3 = QPushButton(_t("Закончить запись"))
        b3.clicked.connect(lambda: self.call("as.live.record.stop", {}))
        b4 = QPushButton(_t("Темп сцены…"))
        b4.clicked.connect(self.scene_tempo)
        for x in (QLabel(_t("Клип:")), self.clip_for_slot, b, b2, b3, b4):
            row2.addWidget(x)
        lay.addLayout(row2)
        self.grid = QTableWidget(8, 0)
        self.grid.cellDoubleClicked.connect(self.launch_cell)
        lay.addWidget(self.grid, 1)
        lay.addWidget(QLabel(_t("Двойной щелчок по ячейке — запуск клипа на границе квантования; зелёный — играет, "
                                "жёлтый — ожидает запуска.")))
        return w

    def _grid_tracks(self):
        return [t for t in (self.project or {}).get("tracks", []) if t["kind"] in ("audio", "instrument", "midi")]

    def _fill_live_grid(self):
        tracks = self._grid_tracks()
        scenes = max(8, len((self.project or {}).get("scenes", [])))
        self.grid.setColumnCount(len(tracks))
        self.grid.setRowCount(scenes)
        self.grid.setHorizontalHeaderLabels([t["name"] for t in tracks])
        sc = (self.project or {}).get("scenes", [])
        self.grid.setVerticalHeaderLabels([
            (sc[i]["name"] + (f" ({sc[i]['tempo']:.0f})" if sc[i].get("tempo") else "")) if i < len(sc)
            else _t("Сцена ") + str(i + 1) for i in range(scenes)])
        slots = {(s["track_id"], s["scene"]): s for s in (self.project or {}).get("slots", [])}
        for c, t in enumerate(tracks):
            for r in range(scenes):
                s = slots.get((t["id"], r))
                it = QTableWidgetItem(s["name"] or s.get("kind", "") if s else "")
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.grid.setItem(r, c, it)

    def _show_live(self, r):
        tracks = self._grid_tracks()
        for c, t in enumerate(tracks):
            st = (r.get("tracks") or {}).get(t["id"], {})
            for row in range(self.grid.rowCount()):
                it = self.grid.item(row, c)
                if it is None:
                    continue
                if st.get("playing") == row:
                    it.setBackground(QColor("#7ccf7c"))
                elif st.get("queued") == row:
                    it.setBackground(QColor("#f0d060"))
                else:
                    it.setBackground(QColor(0, 0, 0, 0))

    def launch_cell(self, row, col):
        tracks = self._grid_tracks()
        if 0 <= col < len(tracks):
            self.call("as.live.launch", {"track_id": tracks[col]["id"], "scene": row}, None, _t("запуск"))

    def launch_scene(self):
        row = max(0, self.grid.currentRow())
        self.call("as.live.scene", {"scene": row}, None, _t("сцена"))

    def stop_track(self):
        col = self.grid.currentColumn()
        tracks = self._grid_tracks()
        if 0 <= col < len(tracks):
            self.call("as.live.stop", {"track_id": tracks[col]["id"]})

    def put_clip(self):
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        tracks = self._grid_tracks()
        cid = self.clip_for_slot.currentData()
        if cid and 0 <= col < len(tracks) and row >= 0:
            self.call("as.live.slot.set", {"track_id": tracks[col]["id"], "scene": row, "clip_id": cid},
                      lambda r: self.refresh_state(), _t("клип в слот"))

    def record_slot(self):
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        tracks = self._grid_tracks()
        if 0 <= col < len(tracks) and row >= 0:
            self.call("as.live.record.start", {"track_id": tracks[col]["id"], "scene": row}, None,
                      _t("запись в слот"))

    def scene_tempo(self):
        row = max(0, self.grid.currentRow())
        v, ok = QInputDialog.getDouble(self, _t("Темп сцены"), _t("Ударов в минуту (0 — без смены темпа)"), 120.0,
                                       0.0, 999.0, 1)
        if ok:
            self.call("as.live.scene.set", {"scene": row, "tempo": v if v >= 1.0 else None},
                      lambda r: self.refresh_state())

    # ------------------------------------------------------------------ экспорт
    def _export_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()
        self.ex_name = QLineEdit("export.wav")
        self.ex_format = QComboBox()
        self.ex_format.addItems(FORMATS)
        self.ex_rate = QComboBox()
        for r in RATES:
            self.ex_rate.addItem(str(r), r)
        self.ex_rate.setCurrentText("48000")
        self.ex_bits = QComboBox()
        self.ex_bits.addItem("24", 24)
        self.ex_bits.addItem("16", 16)
        self.ex_bits.addItem(_t("32 float"), 0)
        self.ex_dither = QComboBox()
        self.ex_dither.addItems(["off", "triangular", "rectangular"])
        self.ex_norm = QCheckBox(_t("Нормализовать громкость до"))
        self.ex_target = QDoubleSpinBox()
        self.ex_target.setRange(-70.0, 0.0)
        self.ex_target.setValue(-14.0)
        self.ex_ceiling = QDoubleSpinBox()
        self.ex_ceiling.setRange(-24.0, 0.0)
        self.ex_ceiling.setValue(-1.0)
        self.ex_stems = QCheckBox(_t("Стемы (по дорожкам, папка с этим именем)"))
        nrow = QHBoxLayout()
        nrow.addWidget(self.ex_norm)
        nrow.addWidget(self.ex_target)
        nrow.addWidget(QLabel("LUFS, " + _t("потолок")))
        nrow.addWidget(self.ex_ceiling)
        nrow.addWidget(QLabel("dBTP"))
        form.addRow(_t("Файл в папке студии"), self.ex_name)
        form.addRow(_t("Формат"), self.ex_format)
        form.addRow(_t("Частота"), self.ex_rate)
        form.addRow(_t("Разрядность"), self.ex_bits)
        form.addRow(_t("Дизеринг"), self.ex_dither)
        form.addRow(nrow)
        form.addRow(self.ex_stems)
        lay.addLayout(form)
        row = QHBoxLayout()
        b = QPushButton(_t("Экспортировать"))
        b.clicked.connect(self.export)
        b2 = QPushButton(_t("Сохранить копию…"))
        b2.clicked.connect(self.copy_export)
        b3 = QPushButton(_t("Экспорт MIDI"))
        b3.setToolTip(_t("MIDI-клипы аранжировки — стандартный MIDI-файл (то, что звучит; с картой темпа)"))
        b3.clicked.connect(self.export_midi)
        row.addWidget(b)
        row.addWidget(b2)
        row.addWidget(b3)
        lay.addLayout(row)
        self.ex_report = QPlainTextEdit()
        self.ex_report.setReadOnly(True)
        lay.addWidget(self.ex_report, 1)
        self.last_export = None
        return w

    def export(self):
        name = self.ex_name.text().strip()
        if not name:
            return
        if self.ex_stems.isChecked():
            self.call("as.render.stems", {"path": os.path.splitext(name)[0]},
                      lambda r: self.ex_report.setPlainText(pretty(r)), _t("стемы"))
            return
        p = {"path": name, "format": self.ex_format.currentText(), "sample_rate": self.ex_rate.currentData(),
             "bit_depth": self.ex_bits.currentData(), "dither": self.ex_dither.currentText(),
             "ceiling_db": self.ex_ceiling.value()}
        if self.ex_norm.isChecked():
            p["normalize_lufs"] = self.ex_target.value()

        def done(r):
            self.last_export = r.get("path")
            self.ex_report.setPlainText(pretty(r))
        self.call("as.render", p, done, _t("экспорт"))

    def export_midi(self):
        name = os.path.splitext(self.ex_name.text().strip() or "export")[0] + ".mid"

        def done(r):
            self.last_export = r.get("path")
            self.ex_report.setPlainText(pretty(r))
        self.call("as.render.midi", {"path": name}, done, _t("экспорт MIDI"))

    def copy_export(self):
        """The exported file is copied only from inside the studio's folder, opened without following links and
        checked to be one regular file (audit R1-6: the path comes from the sandboxed studio; DKP OS must not copy
        a file the sandbox itself cannot read)."""
        if not self.last_export or not self.state_dir:
            self.status.setText(_t("Сначала экспортируйте"))
            return
        try:
            src = safefile.open_inside(self.state_dir, self.last_export)
        except FileNotFoundError:
            self.status.setText(_t("Сначала экспортируйте"))
            return
        except OSError as e:
            self.status.setText(_t("Копия не сохранена: ") + str(e))
            return
        with src:
            dest, _f = QFileDialog.getSaveFileName(self, _t("Сохранить копию"), os.path.basename(self.last_export))
            if not dest:
                return
            try:
                safefile.write_atomic(dest, lambda tmp: _copy_to(src, tmp))
            except OSError as e:
                self.status.setText(_t("Копия не сохранена: ") + str(e))
                return
        self.status.setText(_t("Скопировано: ") + dest)

    # ------------------------------------------------------------------ реставрация
    def _restore_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.rs_clip = QComboBox()
        b = QPushButton(_t("Анализ"))
        b.clicked.connect(lambda: self.rs_clip.currentData() and self.call(
            "as.restore.analyze", {"clip_id": self.rs_clip.currentData()},
            lambda r: self.rs_report.setPlainText(pretty(r)), _t("анализ")))
        row.addWidget(QLabel(_t("Клип:")))
        row.addWidget(self.rs_clip, 1)
        row.addWidget(b)
        lay.addLayout(row)
        form = QFormLayout()
        self.rs_dc = QCheckBox(_t("Убрать постоянную составляющую"))
        self.rs_hum = QCheckBox(_t("Гул"))
        self.rs_hum_f = QComboBox()
        self.rs_hum_f.addItems(["50", "60"])
        self.rs_click = QCheckBox(_t("Щелчки"))
        self.rs_click_s = QDoubleSpinBox()
        self.rs_click_s.setRange(3.0, 20.0)
        self.rs_click_s.setValue(6.0)
        self.rs_clip_fix = QCheckBox(_t("Клиппинг (ограниченный)"))
        self.rs_noise = QCheckBox(_t("Шум, профиль по участку, с:"))
        self.rs_noise_a = QDoubleSpinBox()
        self.rs_noise_b = QDoubleSpinBox()
        for s in (self.rs_noise_a, self.rs_noise_b):
            s.setRange(0, 36000)
            s.setDecimals(2)
        self.rs_noise_b.setValue(1.0)
        self.rs_red = QDoubleSpinBox()
        self.rs_red.setRange(3, 40)
        self.rs_red.setValue(18)
        hrow = QHBoxLayout()
        hrow.addWidget(self.rs_hum)
        hrow.addWidget(self.rs_hum_f)
        hrow.addWidget(QLabel(_t("Гц")))
        crow = QHBoxLayout()
        crow.addWidget(self.rs_click)
        crow.addWidget(QLabel(_t("чувствительность")))
        crow.addWidget(self.rs_click_s)
        nrow = QHBoxLayout()
        for x in (self.rs_noise, self.rs_noise_a, self.rs_noise_b, QLabel(_t("снижение, дБ")), self.rs_red):
            nrow.addWidget(x)
        form.addRow(self.rs_dc)
        form.addRow(hrow)
        form.addRow(crow)
        form.addRow(self.rs_clip_fix)
        form.addRow(nrow)
        lay.addLayout(form)
        row = QHBoxLayout()
        for title, fn in ((_t("Прослушать A/B"), self.restore_preview), (_t("Применить"), self.restore_apply)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        self.rs_report = QPlainTextEdit()
        self.rs_report.setReadOnly(True)
        lay.addWidget(self.rs_report, 1)
        return w

    def restore_chain(self):
        sr = (self.project or {}).get("sample_rate", 48000)
        chain = []
        if self.rs_dc.isChecked():
            chain.append({"op": "dc"})
        if self.rs_hum.isChecked():
            chain.append({"op": "dehum", "fundamental": float(self.rs_hum_f.currentText()), "harmonics": 8})
        if self.rs_click.isChecked():
            chain.append({"op": "declick", "sensitivity": self.rs_click_s.value()})
        if self.rs_clip_fix.isChecked():
            chain.append({"op": "declip"})
        if self.rs_noise.isChecked():
            chain.append({"op": "denoise", "noise": [int(self.rs_noise_a.value() * sr), int(self.rs_noise_b.value() * sr)],
                          "reduction_db": self.rs_red.value()})
        return chain

    def restore_preview(self):
        cid = self.rs_clip.currentData()
        if cid and self.restore_chain():
            self.call("as.restore.preview", {"clip_id": cid, "chain": self.restore_chain()},
                      lambda r: self.rs_report.setPlainText(pretty(r)), _t("прослушивание A/B"))

    def restore_apply(self):
        cid = self.rs_clip.currentData()
        if cid and self.restore_chain():
            self.call("as.restore.apply", {"clip_id": cid, "chain": self.restore_chain()},
                      lambda r: (self.rs_report.setPlainText(pretty(r)), self.refresh_state()), _t("реставрация"))

    def _fill_clip_lists(self):
        clips = [c for c in (self.project or {}).get("clips", []) if c["kind"] == "audio"]
        allc = (self.project or {}).get("clips", [])
        for box, items in ((self.rs_clip, clips), (self.clip_for_slot, allc)):
            cur = box.currentData()
            box.clear()
            for c in items:
                box.addItem(f"{c['name'] or c['id']} ({c['track_id']}, {c['start_s']:.2f} s)", c["id"])
            i = box.findData(cur)
            if i >= 0:
                box.setCurrentIndex(i)
        devs = [(t["id"], d) for t in (self.project or {}).get("tracks", []) for d in t["devices"]
                if d["type"] in ("clap", "vst3")]
        cur = self.pl_device.currentData()
        self.pl_device.clear()
        for tid, d in devs:
            self.pl_device.addItem(f"{d['name']} ({tid})", d["id"])
        i = self.pl_device.findData(cur)
        if i >= 0:
            self.pl_device.setCurrentIndex(i)

    # ------------------------------------------------------------------ плагины
    def _plugins_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        b = QPushButton(_t("Найти плагины"))
        b.clicked.connect(lambda: self.call("as.plugin.scan", {}, self._show_plugins, _t("поиск плагинов")))
        b2 = QPushButton(_t("Вставить на выбранную дорожку микшера"))
        b2.clicked.connect(self.add_plugin)
        row.addWidget(b)
        row.addWidget(b2)
        lay.addLayout(row)
        self.pl_list = QTableWidget(0, 4)
        self.pl_list.setHorizontalHeaderLabels([_t("Плагин"), _t("Производитель"), _t("Формат"), _t("Тип")])
        self.pl_list.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.pl_list, 1)
        row = QHBoxLayout()
        self.pl_device = QComboBox()
        b3 = QPushButton(_t("Параметры"))
        b3.clicked.connect(self.plugin_params)
        b4 = QPushButton(_t("Окно плагина"))
        b4.clicked.connect(lambda: self.pl_device.currentData() and self.call(
            "as.plugin.gui", {"device_id": self.pl_device.currentData()}))
        b5 = QPushButton(_t("Состояние"))
        b5.clicked.connect(lambda: self.call("as.plugin.status", {}, lambda r: self.pl_info.setPlainText(pretty(r))))
        b6 = QPushButton(_t("Перезапустить"))
        b6.setToolTip(_t("Упавший или зависший плагин молчит, пока его не перезапустят"))
        b6.clicked.connect(self.restart_plugin)
        for x in (QLabel(_t("На дорожке:")), self.pl_device, b3, b4, b5, b6):
            row.addWidget(x)
        lay.addLayout(row)
        self.pl_params = QTableWidget(0, 3)
        self.pl_params.setHorizontalHeaderLabels([_t("Параметр"), _t("Значение"), _t("Диапазон")])
        self.pl_params.itemChanged.connect(self._param_edited)
        lay.addWidget(self.pl_params, 1)
        self.pl_info = QPlainTextEdit()
        self.pl_info.setReadOnly(True)
        self.pl_info.setMaximumHeight(100)
        lay.addWidget(self.pl_info)
        self._plugins = []
        return w

    def _show_plugins(self, r):
        self._plugins = r.get("plugins", [])
        self.pl_list.setRowCount(len(self._plugins))
        for i, p in enumerate(self._plugins):
            for j, v in enumerate((p.get("name"), p.get("vendor"), p.get("format"),
                                   _t("инструмент") if p.get("instrument") else _t("эффект"))):
                self.pl_list.setItem(i, j, QTableWidgetItem(str(v or "")))
        if r.get("failed"):
            self.pl_info.setPlainText(pretty({"failed": r["failed"]}))

    def add_plugin(self):
        i = self.pl_list.currentRow()
        tr = self.current_track()
        if 0 <= i < len(self._plugins) and tr is not None:
            self.call("as.plugin.add", {"track_id": tr["id"], "key": self._plugins[i]["key"]},
                      lambda r: self.refresh_state(), _t("вставка плагина"))

    def plugin_params(self):
        dev = self.pl_device.currentData()
        if not dev:
            return

        def show(r):
            self.pl_params.blockSignals(True)
            ps = r.get("params", [])
            self.pl_params.setRowCount(len(ps))
            for i, p in enumerate(ps):
                name = QTableWidgetItem(str(p.get("name", p.get("id"))))
                name.setData(Qt.UserRole, p.get("id"))
                name.setFlags(name.flags() & ~Qt.ItemIsEditable)
                self.pl_params.setItem(i, 0, name)
                self.pl_params.setItem(i, 1, QTableWidgetItem(str(p.get("value"))))
                rng = QTableWidgetItem(f"{p.get('min')} … {p.get('max')}")
                rng.setFlags(rng.flags() & ~Qt.ItemIsEditable)
                self.pl_params.setItem(i, 2, rng)
            self.pl_params.blockSignals(False)
        self.call("as.plugin.params", {"device_id": dev}, show, _t("параметры"))

    def restart_plugin(self):
        dev = self.pl_device.currentData()
        if dev:
            self.call("as.plugin.restart", {"device_id": dev}, lambda r: self.pl_info.setPlainText(pretty(r)),
                      _t("перезапуск плагина"))

    def _param_edited(self, item):
        if item.column() != 1:
            return
        pid = self.pl_params.item(item.row(), 0).data(Qt.UserRole)
        try:
            v = float(item.text())
        except ValueError:
            return
        self.call("as.plugin.set", {"device_id": self.pl_device.currentData(), "param_id": int(pid), "value": v})

    # ------------------------------------------------------------------ MIDI и автоматизация
    STEP = 240                      # 1/16 при 960 тиках на четверть
    ROWS = 24                       # две октавы от базовой ноты

    def _edit_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.ed_track = QComboBox()
        self.ed_track.currentIndexChanged.connect(lambda _i: self._fill_edit_lists())
        self.ed_clip = QComboBox()
        self.ed_bars = QSpinBox()
        self.ed_bars.setRange(1, 32)
        self.ed_bars.setValue(1)
        self.ed_bars.valueChanged.connect(lambda _v: self._grid_resize())
        self.ed_base = QSpinBox()
        self.ed_base.setRange(0, 127 - self.ROWS + 1)
        self.ed_base.setValue(48)
        self.ed_base.valueChanged.connect(lambda _v: self._grid_labels())
        self.ed_vel = QSpinBox()
        self.ed_vel.setRange(1, 127)
        self.ed_vel.setValue(100)
        for label, wid in ((_t("Инструмент:"), self.ed_track), (_t("Клип:"), self.ed_clip), (_t("Тактов:"), self.ed_bars),
                           (_t("Нижняя нота:"), self.ed_base), (_t("Сила:"), self.ed_vel)):
            row.addWidget(QLabel(label))
            row.addWidget(wid)
        lay.addLayout(row)
        self.ed_grid = QTableWidget(self.ROWS, 16)
        self.ed_grid.setEditTriggers(QTableWidget.NoEditTriggers)
        self.ed_grid.cellClicked.connect(self._toggle_step)
        self.ed_grid.horizontalHeader().setDefaultSectionSize(22)
        self.ed_grid.verticalHeader().setDefaultSectionSize(16)
        self._grid_resize()
        lay.addWidget(self.ed_grid, 2)
        row = QHBoxLayout()
        for title, fn in ((_t("Загрузить клип"), self.load_midi_clip), (_t("Сохранить клип"), self.save_midi_clip),
                          (_t("Очистить сетку"), self._grid_clear)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        lay.addWidget(QLabel(_t("Автоматизация")))
        row = QHBoxLayout()
        self.au_track = QComboBox()
        self.au_track.currentIndexChanged.connect(lambda _i: self.load_automation())
        self.au_param = QComboBox()
        self.au_param.currentIndexChanged.connect(lambda _i: self._show_lane())
        row.addWidget(QLabel(_t("Дорожка:")))
        row.addWidget(self.au_track, 1)
        row.addWidget(QLabel(_t("Параметр:")))
        row.addWidget(self.au_param, 1)
        lay.addLayout(row)
        self.au_points = QTableWidget(0, 3)
        self.au_points.setHorizontalHeaderLabels([_t("Такт (1 = начало)"), _t("Значение"), _t("Ступенькой")])
        self.au_points.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.au_points, 1)
        row = QHBoxLayout()
        for title, fn in ((_t("+ точка"), self._add_point), (_t("− точка"), self._del_point),
                          (_t("Сохранить автоматизацию"), self.save_automation)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        self._lanes = {}
        return w

    def _grid_resize(self):
        self.ed_grid.setColumnCount(16 * self.ed_bars.value())
        self.ed_grid.setHorizontalHeaderLabels([f"{c // 16 + 1}.{c % 16 // 4 + 1}" if c % 4 == 0 else ""
                                                for c in range(self.ed_grid.columnCount())])
        self._grid_labels()

    def _grid_labels(self):
        names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        base = self.ed_base.value()
        self.ed_grid.setVerticalHeaderLabels([f"{names[(base + r) % 12]}{(base + r) // 12 - 1}"
                                              for r in reversed(range(self.ROWS))])

    def _cell_on(self, r, c) -> bool:
        it = self.ed_grid.item(r, c)
        return it is not None and bool(it.data(Qt.UserRole))

    def _set_cell(self, r, c, on, vel=None):
        it = self.ed_grid.item(r, c) or QTableWidgetItem("")
        it.setData(Qt.UserRole, bool(on))
        it.setData(Qt.UserRole + 1, int(vel or self.ed_vel.value()))
        it.setBackground(QColor("#5a8fd8") if on else QColor(0, 0, 0, 0))
        self.ed_grid.setItem(r, c, it)

    def _toggle_step(self, r, c):
        self._set_cell(r, c, not self._cell_on(r, c))

    def _grid_clear(self):
        for r in range(self.ed_grid.rowCount()):
            for c in range(self.ed_grid.columnCount()):
                if self._cell_on(r, c):
                    self._set_cell(r, c, False)

    def grid_notes(self) -> list:
        """Neighbouring steps of one pitch are one note: [tick, length, key, velocity]."""
        out = []
        base = self.ed_base.value()
        for r in range(self.ROWS):
            key = base + (self.ROWS - 1 - r)
            c = 0
            while c < self.ed_grid.columnCount():
                if self._cell_on(r, c):
                    start, vel = c, int(self.ed_grid.item(r, c).data(Qt.UserRole + 1) or self.ed_vel.value())
                    while c < self.ed_grid.columnCount() and self._cell_on(r, c):
                        c += 1
                    out.append([start * self.STEP, (c - start) * self.STEP, key, vel])
                else:
                    c += 1
        return sorted(out)

    def save_midi_clip(self):
        tid = self.ed_track.currentData()
        if not tid:
            self.status.setText(_t("Добавьте дорожку-инструмент"))
            return
        p = {"track_id": tid, "notes": self.grid_notes(), "length_ticks": 16 * self.STEP * self.ed_bars.value()}
        if self.ed_clip.currentData():
            p["clip_id"] = self.ed_clip.currentData()

        def done(r):
            self._select_clip = r.get("clip_id")
            self.refresh_state()
        self.call("as.midi.clip.set", p, done, _t("MIDI-клип"))

    def load_midi_clip(self):
        cid = self.ed_clip.currentData()
        if not cid:
            return

        def show(r):
            self.ed_bars.setValue(max(1, -(-int(r["length_ticks"]) // (16 * self.STEP))))
            keys = [n[2] for n in r["notes"]]
            if keys and (min(keys) < self.ed_base.value() or max(keys) >= self.ed_base.value() + self.ROWS):
                self.ed_base.setValue(max(0, min(127 - self.ROWS + 1, min(keys))))
            self._grid_clear()
            base = self.ed_base.value()
            for tick, length, key, vel in r["notes"]:
                if not (base <= key < base + self.ROWS):
                    continue
                c0 = int(round(tick / self.STEP))
                for c in range(c0, min(self.ed_grid.columnCount(), c0 + max(1, int(round(length / self.STEP))))):
                    self._set_cell(self.ROWS - 1 - (key - base), c, True, vel)
        self.call("as.midi.clip.get", {"clip_id": cid}, show, _t("MIDI-клип"))

    def _fill_edit_lists(self):
        tracks = [t for t in (self.project or {}).get("tracks", [])]
        cur = self.ed_track.currentData()
        self.ed_track.blockSignals(True)
        self.ed_track.clear()
        for t in tracks:
            if t["kind"] == "instrument":
                self.ed_track.addItem(t["name"], t["id"])
        i = self.ed_track.findData(cur)
        if i >= 0:
            self.ed_track.setCurrentIndex(i)
        self.ed_track.blockSignals(False)
        tid = self.ed_track.currentData()
        want = getattr(self, "_select_clip", None) or self.ed_clip.currentData()
        self.ed_clip.clear()
        self.ed_clip.addItem(_t("новый клип"), None)
        for c in (self.project or {}).get("clips", []):
            if c["track_id"] == tid and c["kind"] == "midi":
                self.ed_clip.addItem(f"{c['name'] or c['id']} ({c['start_s']:.2f} s)", c["id"])
        i = self.ed_clip.findData(want)
        if i >= 0:
            self.ed_clip.setCurrentIndex(i)
        self._select_clip = None
        cur = self.au_track.currentData()
        self.au_track.blockSignals(True)
        self.au_track.clear()
        for t in tracks:
            self.au_track.addItem(t["name"], t["id"])
        i = self.au_track.findData(cur)
        if i >= 0:
            self.au_track.setCurrentIndex(i)
        self.au_track.blockSignals(False)

    def load_automation(self):
        tid = self.au_track.currentData()
        if not tid:
            return

        def show(r):
            self._lanes = r.get("lanes", {})
            cur = self.au_param.currentText()
            self.au_param.blockSignals(True)
            self.au_param.clear()
            self.au_param.addItems(r.get("params", []))
            i = self.au_param.findText(cur)
            if i >= 0:
                self.au_param.setCurrentIndex(i)
            self.au_param.blockSignals(False)
            self._show_lane()
        self.call("as.automation.get", {"track_id": tid}, show, quiet=True)

    def _ticks_per_bar(self) -> int:
        tempo = (self.project or {}).get("tempo") or [{"signature": [4, 4]}]
        num, den = tempo[0]["signature"]
        return int(960 * 4 * num / den)

    def _show_lane(self):
        pts = self._lanes.get(self.au_param.currentText(), [])
        self.au_points.setRowCount(0)
        tpb = self._ticks_per_bar()
        for tick, value, interp in pts:
            self._add_point(1 + tick / tpb, value, interp == "step")

    def _add_point(self, bar=None, value=None, step=False):
        r = self.au_points.rowCount()
        self.au_points.insertRow(r)
        if bar is None:
            bar = 1.0 if r == 0 else float(self.au_points.item(r - 1, 0).text() or 1) + 1
            value = 0.0
        self.au_points.setItem(r, 0, QTableWidgetItem(f"{bar:g}"))
        self.au_points.setItem(r, 1, QTableWidgetItem(f"{value:g}"))
        it = QTableWidgetItem("")
        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
        it.setCheckState(Qt.Checked if step else Qt.Unchecked)
        self.au_points.setItem(r, 2, it)

    def _del_point(self):
        r = self.au_points.currentRow()
        if r >= 0:
            self.au_points.removeRow(r)

    def automation_points(self) -> list:
        tpb = self._ticks_per_bar()
        out = []
        for r in range(self.au_points.rowCount()):
            try:
                bar = float(self.au_points.item(r, 0).text().replace(",", "."))
                value = float(self.au_points.item(r, 1).text().replace(",", "."))
            except (AttributeError, ValueError):
                raise ValueError(_t("Точка автоматизации: такт и значение — числа")) from None
            step = self.au_points.item(r, 2).checkState() == Qt.Checked
            out.append([int(round((bar - 1.0) * tpb)), value, "step" if step else "linear"])
        return out

    def save_automation(self):
        tid, param = self.au_track.currentData(), self.au_param.currentText()
        if not tid or not param:
            return
        try:
            pts = self.automation_points()
        except ValueError as e:
            self.status.setText(str(e))
            return
        self.call("as.automation.set", {"track_id": tid, "param": param, "points": pts},
                  lambda _r: (self.refresh_state(), self.load_automation()), _t("автоматизация"))

def create(services, parent):
    """Фабрика панели для ``ModuleManager(host_panels=...)``: панель работает с реестром команд DKP OS; папка
    студии нужна только для импорта (DKP OS копирует выбранный пользователем файл в неё)."""
    from ..core.commands import REGISTRY
    handle = getattr(getattr(parent, "modules", None), "_handles", {}).get("dkp-as")
    state = str(handle[1].state_dir) if handle and getattr(handle[1], "state_dir", None) else None
    return AudioPanel(parent, REGISTRY, state)
