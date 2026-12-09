# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель DKP Court (2Q, COURT-F13): собственный интерфейс DKP OS для модуля, работающего в отдельном процессе
песочницы isolated. Код модуля в процесс DKP OS не загружается: панель вызывает только команды ``court.*``
через реестр команд (без блокировки интерфейса — ``submit``).

* **Дела** — список, новое дело, анализ, моделирование, стратегия, мировое соглашение, прогноз, отчёт.
* **Поиск** — по правовому корпусу (полный текст, точная ссылка, применимость на дату) и документ.
* **Правовые данные** — источники с издателем, лицензией, условиями и правом распространения; загрузка из сети
  только после явного согласия (загружает DKP OS с одобренных адресов), импорт файлов, полученных
  пользователем, откат версии, проверка целостности, сборка корпуса.
* **Валидация** (S-25 §8.5) — импорт обезличенных дел, слепые прогнозы, пакеты для независимых юристов и их
  оценки, сравнение с решениями судов (точность вместе с долей прогнозов, интервалы, калибровка), повтор прогноза.

До завершения юридической валидации (S-25 §8.5) Court — экспериментальный инструмент: панель говорит об
этом постоянно; результаты — исследовательский анализ, не юридическая консультация.
"""
from __future__ import annotations

import base64
import json
import os

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
                               QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from PySide6.QtCore import Qt

from ..core.commands import USER, CommandError
from ..i18n import _t
from ..utils import APP_NAME

CASE_ACTIONS = (("court.case_analyze", "Анализ"), ("court.case_simulate", "Моделирование"),
                ("court.case_strategy", "Стратегия"), ("court.case_settlement", "Мировое соглашение"),
                ("court.case_forecast", "Прогноз"), ("court.case_report", "Отчёт"),
                ("court.ai_propose", "Предложения ИИ"))
SEARCH_MODES = (("fts", "Полный текст"), ("reference", "Точная ссылка"), ("temporal", "Применимость на дату"))
MAX_IMPORT_BYTES = 200 * 1024 * 1024


def pretty(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1, default=str)


class NewCaseDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(_t("Новое дело"))
        lay = QFormLayout(self)
        self.title = QLineEdit()
        self.title.setMaxLength(300)
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText(_t("Опишите обстоятельства: что произошло, когда, суммы, стороны"))
        lay.addRow(_t("Название"), self.title)
        lay.addRow(_t("Описание"), self.description)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addRow(box)
        self.resize(560, 360)

    def values(self) -> dict:
        return {"title": self.title.text().strip(), "description": self.description.toPlainText().strip()}


class CourtPanel(QWidget):
    """Панель модуля ``dkp-court``. ``registry`` — реестр команд DKP OS; вызовы — от имени пользователя."""

    def __init__(self, parent, registry):
        super().__init__(parent)
        self.registry = registry
        self.setObjectName("dkp-court-panel")
        lay = QVBoxLayout(self)
        note = QLabel(_t("Экспериментальный инструмент: юридическая валидация не завершена. Результаты — "
                         "исследовательский анализ, не юридическая консультация и не основание для судебных "
                         "решений. DKP Court работает в отдельном процессе песочницы (изолированная среда, "
                         "без сети)."))
        note.setWordWrap(True)
        lay.addWidget(note)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._cases_tab(), _t("Дела"))
        self.tabs.addTab(self._search_tab(), _t("Поиск"))
        self.tabs.addTab(self._data_tab(), _t("Правовые данные"))
        self.tabs.addTab(self._validation_tab(), _t("Валидация"))
        lay.addWidget(self.tabs, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self._pending = 0
        self.refresh_cases()
        self.refresh_data()

    # ------------------------------------------------------------------ вызов команд
    def call(self, cid: str, params: dict | None, done, what: str = ""):
        """Команда модуля без блокировки интерфейса; итог — ``done(результат)`` или сообщение об ошибке."""
        self._pending += 1
        self.status.setText(_t("Выполняется: ") + (what or cid))

        def on_done(ok, value):
            self._pending -= 1
            if ok:
                self.status.setText(_t("Готово: ") + (what or cid))
                done(value)
            else:
                msg = value.message if isinstance(value, CommandError) else str(value)
                self.status.setText(_t("Ошибка: ") + msg)
        try:
            self.registry.submit(cid, params or {}, USER, on_done=on_done)
        except CommandError as e:
            on_done(False, e)

    # ------------------------------------------------------------------ дела
    def _cases_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        for title, fn in ((_t("Обновить"), self.refresh_cases), (_t("Новое дело…"), self.new_case)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        split = QSplitter(Qt.Horizontal)
        self.cases = QListWidget()
        self.cases.currentItemChanged.connect(lambda *_: self.show_case())
        split.addWidget(self.cases)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        actions = QHBoxLayout()
        self.case_buttons = []
        for cid, title in CASE_ACTIONS:
            b = QPushButton(_t(title))
            b.clicked.connect(lambda _=False, cid=cid, title=title: self.case_action(cid, title))
            actions.addWidget(b)
            self.case_buttons.append(b)
        actions.addStretch(1)
        rl.addLayout(actions)
        self.case_view = QPlainTextEdit()
        self.case_view.setReadOnly(True)
        rl.addWidget(self.case_view, 1)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        lay.addWidget(split, 1)
        return w

    def current_case(self) -> str | None:
        item = self.cases.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def refresh_cases(self):
        def done(res):
            cur = self.current_case()
            self.cases.clear()
            for c in res.get("cases", []):
                item = QListWidgetItem(f"{c['title']} — {c['case_id']}")
                item.setData(Qt.UserRole, c["case_id"])
                self.cases.addItem(item)
                if c["case_id"] == cur:
                    self.cases.setCurrentItem(item)
        self.call("court.case_list", {}, done, _t("список дел"))

    def new_case(self):
        dlg = NewCaseDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        v = dlg.values()
        if not v["title"] or not v["description"]:
            QMessageBox.warning(self, APP_NAME, _t("Нужны название и описание дела"))
            return

        def done(res):
            self.case_view.setPlainText(pretty(res))
            self.refresh_cases()
        self.call("court.case_create", v, done, _t("новое дело"))

    def show_case(self):
        cid = self.current_case()
        if cid:
            self.call("court.case_get", {"case_id": cid}, lambda r: self.case_view.setPlainText(pretty(r)),
                      _t("сводка дела"))

    def case_action(self, command: str, title: str):
        cid = self.current_case()
        if not cid:
            QMessageBox.information(self, APP_NAME, _t("Выберите дело"))
            return
        self.call(command, {"case_id": cid}, lambda r: self.case_view.setPlainText(pretty(r)), _t(title))

    # ------------------------------------------------------------------ поиск
    def _search_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText(_t("Запрос: слова, ссылка на статью или дата"))
        self.query.returnPressed.connect(self.search)
        self.mode = QComboBox()
        for key, title in SEARCH_MODES:
            self.mode.addItem(_t(title), key)
        b = QPushButton(_t("Найти"))
        b.clicked.connect(self.search)
        row.addWidget(self.query, 1)
        row.addWidget(self.mode)
        row.addWidget(b)
        lay.addLayout(row)
        split = QSplitter(Qt.Vertical)
        self.hits = QListWidget()
        self.hits.currentItemChanged.connect(lambda *_: self.show_document())
        split.addWidget(self.hits)
        self.doc_view = QPlainTextEdit()
        self.doc_view.setReadOnly(True)
        split.addWidget(self.doc_view)
        lay.addWidget(split, 1)
        return w

    def search(self):
        q = self.query.text().strip()
        if not q:
            return

        def done(res):
            self.hits.clear()
            for h in res.get("hits", []):
                label = h.get("title") or h.get("doc_uid") or "?"
                snippet = (h.get("snippet") or "").replace("\n", " ")[:160]
                item = QListWidgetItem(f"{label} — {snippet}" if snippet else label)
                item.setData(Qt.UserRole, h.get("doc_uid"))
                self.hits.addItem(item)
            if res.get("note"):
                self.status.setText(res["note"])
        self.call("court.search", {"query": q, "mode": self.mode.currentData()}, done, _t("поиск"))

    def show_document(self):
        item = self.hits.currentItem()
        uid = item.data(Qt.UserRole) if item is not None else None
        if uid:
            self.call("court.document", {"doc_uid": uid}, lambda r: self.doc_view.setPlainText(pretty(r)),
                      _t("документ"))

    # ------------------------------------------------------------------ правовые данные
    def _data_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.sources = QTableWidget(0, 5)
        self.sources.setHorizontalHeaderLabels([_t("Источник"), _t("Издатель"), _t("Лицензия"),
                                                _t("Распространение"), _t("Активная версия")])
        self.sources.setSelectionBehavior(QTableWidget.SelectRows)
        self.sources.setEditTriggers(QTableWidget.NoEditTriggers)
        self.sources.verticalHeader().setVisible(False)
        lay.addWidget(self.sources, 1)
        row = QHBoxLayout()
        for title, fn in ((_t("Обновить"), self.refresh_data), (_t("Получить из источника…"), self.acquire),
                          (_t("Импорт файлов…"), self.import_files), (_t("Откатить версию"), self.rollback),
                          (_t("Проверить целостность"), self.verify), (_t("Собрать корпус"), self.refresh_corpus)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.data_view = QPlainTextEdit()
        self.data_view.setReadOnly(True)
        self.data_view.setMaximumHeight(200)
        lay.addWidget(self.data_view)
        self._sources: list[dict] = []
        return w

    def refresh_data(self):
        def got_sources(res):
            self._sources = res.get("sources", [])
            self.call("court.legal_status", {}, got_status, _t("версии данных"))

        def got_status(res):
            active = {s.get("id") or s.get("source"): s for s in res.get("sources", []) if isinstance(s, dict)}
            self.sources.setRowCount(len(self._sources))
            for r, s in enumerate(self._sources):
                st = active.get(s["id"]) or {}
                version = st.get("active") or st.get("version") or "—"
                if isinstance(version, dict):
                    version = version.get("version", "—")
                for c, v in enumerate((s["title"], s["publisher"], s["license"], s["redistribution"], str(version))):
                    item = QTableWidgetItem(v)
                    item.setToolTip(v)
                    self.sources.setItem(r, c, item)
            self.sources.resizeColumnsToContents()
        self.call("court.legal_sources", {}, got_sources, _t("источники данных"))
        self.call("court.status", {}, lambda r: self.data_view.setPlainText(pretty(r)), _t("состояние"))

    def current_source(self) -> dict | None:
        r = self.sources.currentRow()
        return self._sources[r] if 0 <= r < len(self._sources) else None

    def acquire(self):
        s = self.current_source()
        if s is None:
            QMessageBox.information(self, APP_NAME, _t("Выберите источник"))
            return
        if not s.get("network"):
            QMessageBox.information(self, APP_NAME, _t("Этот источник не загружается по сети — используйте импорт "
                                                       "файлов, полученных вами"))
            return
        text = "\n".join([_t("Загрузить правовые данные из официального источника?"), "", s["title"],
                          _t("Издатель: ") + s["publisher"], _t("Адрес: ") + s["url"],
                          _t("Лицензия: ") + s["license"], _t("Условия: ") + (s["terms_url"] or "—"),
                          _t("Распространение: ") + s["redistribution"], "",
                          _t("Загружает DKP OS (модуль сети не имеет); данные остаются на этом компьютере.")])
        if QMessageBox.question(self, APP_NAME, text) != QMessageBox.Yes:
            return
        self.call("court.legal_acquire", {"source_id": s["id"], "consent": True},
                  lambda r: (self.data_view.setPlainText(pretty(r)), self.refresh_data()), _t("загрузка данных"))

    def import_files(self):
        s = self.current_source()
        if s is None:
            QMessageBox.information(self, APP_NAME, _t("Выберите источник"))
            return
        paths, _ = QFileDialog.getOpenFileNames(self, _t("Файлы источника"), "",
                                                _t("Официальные публикации (*.pdf);;Все файлы (*)"))
        if not paths:
            return
        files, total = [], 0
        for p in paths:
            total += os.path.getsize(p)
            if total > MAX_IMPORT_BYTES:
                QMessageBox.warning(self, APP_NAME, _t("Файлы больше допустимого объёма (200 МБ)"))
                return
            with open(p, "rb") as f:
                files.append({"name": os.path.basename(p), "data": base64.b64encode(f.read()).decode("ascii")})
        self.call("court.legal_import", {"source_id": s["id"], "files": files},
                  lambda r: (self.data_view.setPlainText(pretty(r)), self.refresh_data()), _t("импорт файлов"))

    def rollback(self):
        s = self.current_source()
        if s is not None and QMessageBox.question(self, APP_NAME, _t("Вернуть предыдущую версию источника?")) \
                == QMessageBox.Yes:
            self.call("court.legal_rollback", {"source_id": s["id"]},
                      lambda r: (self.data_view.setPlainText(pretty(r)), self.refresh_data()), _t("откат версии"))

    def verify(self):
        self.call("court.legal_verify", {}, lambda r: self.data_view.setPlainText(pretty(r)), _t("проверка"))

    def refresh_corpus(self):
        self.call("court.corpus_refresh", {}, lambda r: (self.data_view.setPlainText(pretty(r)), self.refresh_data()),
                  _t("сборка корпуса"))

    # ------------------------------------------------------------------ юридическая валидация
    def _validation_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        info = QLabel(_t("Программа валидации: обезличенные дела (JSON), слепые прогнозы до раскрытия решения суда, "
                         "оценки независимых юристов. Показатели не подтверждают юридическую достоверность."))
        info.setWordWrap(True)
        lay.addWidget(info)
        row = QHBoxLayout()
        for title, fn in ((_t("Состояние"), self.validation_status), (_t("Импорт дел…"), self.validation_import),
                          (_t("Слепые прогнозы"), self.validation_predict),
                          (_t("Пакет для юриста…"), self.validation_packet),
                          (_t("Оценки юристов…"), self.validation_reviews),
                          (_t("Сравнение с решениями"), self.validation_report),
                          (_t("Повторить прогноз"), self.validation_reproduce)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        form = QHBoxLayout()
        self.validation_case = QLineEdit()
        self.validation_case.setPlaceholderText(_t("Псевдоним дела (для пакета и повтора)"))
        form.addWidget(self.validation_case, 1)
        lay.addLayout(form)
        self.validation_view = QPlainTextEdit()
        self.validation_view.setReadOnly(True)
        lay.addWidget(self.validation_view, 1)
        return w

    def _show_validation(self, res):
        self.validation_view.setPlainText(pretty(res))

    def _read_json_file(self, title: str):
        path, _ = QFileDialog.getOpenFileName(self, title, "", _t("JSON (*.json);;Все файлы (*)"))
        if not path:
            return None
        if os.path.getsize(path) > 50 * 1024 * 1024:
            QMessageBox.warning(self, APP_NAME, _t("Файл больше 50 МБ"))
            return None
        with open(path, "rb") as f:
            return f.read()

    def validation_status(self):
        self.call("court.validation_status", {}, self._show_validation, _t("состояние валидации"))

    def validation_import(self):
        raw = self._read_json_file(_t("Обезличенные дела"))
        if raw is not None:
            self.call("court.validation_import", {"data": base64.b64encode(raw).decode("ascii")},
                      self._show_validation, _t("импорт дел валидации"))

    def validation_predict(self):
        self.call("court.validation_predict", {}, self._show_validation, _t("слепые прогнозы"))

    def _validation_case_id(self) -> str | None:
        cid = self.validation_case.text().strip()
        if not cid:
            QMessageBox.information(self, APP_NAME, _t("Укажите псевдоним дела валидации"))
            return None
        return cid

    def validation_packet(self):
        cid = self._validation_case_id()
        if not cid:
            return

        def done(res):
            self._show_validation(res)
            path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить пакет для юриста"), f"{cid}-review.json",
                                                  "JSON (*.json)")
            if path:
                from ..core import safefile
                safefile.write_text(path, pretty(res))
        self.call("court.validation_packet", {"case_id": cid}, done, _t("пакет для юриста"))

    def validation_reviews(self):
        raw = self._read_json_file(_t("Оценки юристов"))
        if raw is None:
            return
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            QMessageBox.warning(self, APP_NAME, _t("Файл — не JSON в UTF-8"))
            return
        reviews = data.get("reviews") if isinstance(data, dict) else data
        if not isinstance(reviews, list):
            QMessageBox.warning(self, APP_NAME, _t("Ожидается список оценок или объект {\"reviews\": [...]}"))
            return
        self.call("court.validation_reviews_add", {"reviews": reviews}, self._show_validation, _t("оценки юристов"))

    def validation_report(self):
        if QMessageBox.question(self, APP_NAME, _t("Сравнение раскрывает решения судов по делам с прогнозом. "
                                                   "Прогнозы, сделанные после раскрытия, в показатели не входят. "
                                                   "Продолжить?")) != QMessageBox.Yes:
            return
        self.call("court.validation_report", {}, self._show_validation, _t("сравнение с решениями"))

    def validation_reproduce(self):
        cid = self._validation_case_id()
        if cid:
            self.call("court.validation_reproduce", {"case_id": cid}, self._show_validation, _t("повтор прогноза"))


def create(services, parent):
    """Фабрика панели для ``ModuleManager(host_panels=...)``: панель работает с реестром команд DKP OS."""
    from ..core.commands import REGISTRY
    return CourtPanel(parent, REGISTRY)
