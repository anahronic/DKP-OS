# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Подключить модель…» (S-28 §3.1): профили внешних моделей.

Сохранение профиля ничего не отправляет поставщику. «Получить список моделей» и «Проверить подключение»
обращаются только к списку моделей (без генерации). «Тестовый запрос…» — одна короткая генерация после
подтверждения: её стоимость зависит от тарифа поставщика. Ключ вводится здесь и сохраняется только в
хранилище секретов DKP OS; в настройках, журналах и сообщениях его нет.
"""
from __future__ import annotations

import dataclasses
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
                               QSpinBox, QVBoxLayout, QWidget)

from ...core import egress
from ...core.api import ContractError
from ...i18n import _t
from ...utils import APP_NAME
from . import profiles
from .adapters import ADAPTERS, ApiError, ListingUnsupported

AUTH_TITLES = {"bearer": "Authorization: Bearer", "x-api-key": "x-api-key", "x-goog-api-key": "x-goog-api-key",
               "none": "без ключа"}


class ModelProfilesDialog(QDialog):
    finished_op = Signal(object)

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setWindowTitle(_t("Подключить модель"))
        self.resize(900, 620)
        self.busy = False
        self.models_found = []
        self.finished_op.connect(self._op_done, Qt.QueuedConnection)
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._load_row)
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.new_btn = QPushButton(_t("Новый профиль"))
        self.new_btn.clicked.connect(self.new_profile)
        self.del_btn = QPushButton(_t("Удалить"))
        self.del_btn.clicked.connect(self.delete_profile)
        row.addWidget(self.new_btn)
        row.addWidget(self.del_btn)
        left.addLayout(row)
        lay.addLayout(left, 1)

        right = QVBoxLayout()
        form = QFormLayout()
        self.name = QLineEdit()
        self.adapter = QComboBox()
        for aid, a in ADAPTERS.items():
            self.adapter.addItem(_t(a.NAME), aid)
        self.adapter.activated.connect(self._adapter_changed)
        self.base_url = QLineEdit()
        self.auth = QComboBox()
        for k, title in AUTH_TITLES.items():
            self.auth.addItem(_t(title), k)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText(_t("ключ API (сохраняется в хранилище секретов DKP OS)"))
        self.key_state = QLabel()
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.lineEdit().setPlaceholderText(_t("Model ID — любой, который поддерживает поставщик"))
        self.temp_on = QCheckBox(_t("задать"))
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 2)
        self.temperature.setSingleStep(0.1)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(16, 1_000_000)
        self.reasoning = QComboBox()
        for v, title in (("", "не задавать"), ("low", "low"), ("medium", "medium"), ("high", "high")):
            self.reasoning.addItem(_t(title), v)
        self.api_version = QLineEdit()
        self.api_version.setPlaceholderText(_t("версия API (только Anthropic; пусто — по умолчанию)"))
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 1800)
        self.max_requests = QSpinBox()
        self.max_requests.setRange(1, 50)
        self.budget_on = QCheckBox(_t("бюджет хода, USD"))
        self.budget = QDoubleSpinBox()
        self.budget.setRange(0, 10_000)
        self.budget.setDecimals(4)
        self.price_on = QCheckBox(_t("цена известна (USD за 1 млн токенов: вход / выход)"))
        self.price_in = QDoubleSpinBox()
        self.price_out = QDoubleSpinBox()
        for w in (self.price_in, self.price_out):
            w.setRange(0, 10_000)
            w.setDecimals(4)
        self.tools = QCheckBox(_t("модель поддерживает вызов инструментов (агент); иначе — только чат"))
        self.allow_private = QCheckBox(_t("локальная или частная сеть (сервер моделей на этом компьютере или в "
                                          "локальной сети)"))
        temp_row, budget_row, price_row = QWidget(), QWidget(), QWidget()
        for w, items in ((temp_row, (self.temp_on, self.temperature)), (budget_row, (self.budget_on, self.budget)),
                         (price_row, (self.price_on, self.price_in, self.price_out))):
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            for i in items:
                h.addWidget(i)
        key_row = QWidget()
        h = QHBoxLayout(key_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.key, 1)
        h.addWidget(self.key_state)
        for label, w in ((_t("Название"), self.name), (_t("Тип API"), self.adapter), (_t("Базовый URL"), self.base_url),
                         (_t("Аутентификация"), self.auth), (_t("Ключ"), key_row), (_t("Model ID"), self.model),
                         (_t("Температура"), temp_row), (_t("Токенов ответа"), self.max_tokens),
                         (_t("Рассуждение"), self.reasoning), (_t("Версия API"), self.api_version),
                         (_t("Таймаут, с"), self.timeout), (_t("Запросов за ход"), self.max_requests),
                         (_t("Бюджет"), budget_row), (_t("Цена"), price_row), ("", self.tools), ("", self.allow_private)):
            form.addRow(label, w)
        right.addLayout(form)
        self.caps = QLabel()
        self.caps.setWordWrap(True)
        right.addWidget(self.caps)
        row = QHBoxLayout()
        self.list_btn = QPushButton(_t("Получить список моделей"))
        self.list_btn.clicked.connect(self.fetch_models)
        self.check_btn = QPushButton(_t("Проверить подключение"))
        self.check_btn.clicked.connect(self.check_connection)
        self.test_btn = QPushButton(_t("Тестовый запрос…"))
        self.test_btn.clicked.connect(self.test_request)
        for b in (self.list_btn, self.check_btn, self.test_btn):
            row.addWidget(b)
        right.addLayout(row)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        right.addWidget(self.output, 1)
        row = QHBoxLayout()
        self.save_btn = QPushButton(_t("Сохранить"))
        self.save_btn.clicked.connect(self.save)
        self.select_btn = QPushButton(_t("Выбрать модель"))
        self.select_btn.setToolTip(_t("Сохранить и выбрать этот профиль в панели агента"))
        self.select_btn.clicked.connect(self.select)
        close = QPushButton(_t("Закрыть"))
        close.clicked.connect(self.close)
        row.addStretch(1)
        for b in (self.save_btn, self.select_btn, close):
            row.addWidget(b)
        right.addLayout(row)
        lay.addLayout(right, 3)
        self.current_id = None
        self._reload()
        if self.list.count() == 0:
            self.new_profile()

    # ------------------------------------------------------------------ хранилище секретов
    def _store(self):
        return getattr(getattr(self.panel.studio.win, "core", None), "secrets", None)

    def _key_saved(self, profile_id) -> bool:
        store = self._store()
        if store is None:
            return False
        key = f"{profiles.SECRET_NS}.{profile_id}"
        return any(r.get("key") == key and not r.get("revoked") for r in store.list(profiles.SECRET_NS))

    def _key_for(self, p) -> str:
        typed = self.key.text().strip()
        if typed or p.auth == "none":
            return typed
        store = self._store()
        if store is None:
            raise ApiError("secret_unavailable", _t("хранилище секретов DKP OS недоступно"))
        try:
            return store.get(p.secret_key) or ""
        except ContractError as e:
            raise ApiError("secret_unavailable", e.message) from None

    # ------------------------------------------------------------------ форма
    def _reload(self, select=None):
        self.list.blockSignals(True)
        self.list.clear()
        for p in profiles.load():
            it = QListWidgetItem(p.name)
            it.setData(Qt.UserRole, p.id)
            self.list.addItem(it)
        self.list.blockSignals(False)
        ids = [self.list.item(k).data(Qt.UserRole) for k in range(self.list.count())]
        if select in ids:
            self.list.setCurrentRow(ids.index(select))
        elif ids:
            self.list.setCurrentRow(0)

    def _load_row(self, row):
        it = self.list.item(row)
        p = profiles.get(it.data(Qt.UserRole)) if it is not None else None
        if p is not None:
            self.fill(p)

    def fill(self, p: profiles.ModelProfile):
        self.current_id = p.id
        self.name.setText(p.name)
        self.adapter.setCurrentIndex(max(self.adapter.findData(p.adapter), 0))
        self.base_url.setText(p.base_url)
        self.auth.setCurrentIndex(max(self.auth.findData(p.auth), 0))
        self.key.clear()
        self.key_state.setText(_t("ключ сохранён") if self._key_saved(p.id) else _t("ключ не сохранён"))
        self.model.setEditText(p.model)
        self.temp_on.setChecked(p.temperature is not None)
        self.temperature.setValue(p.temperature or 0.0)
        self.max_tokens.setValue(int(p.max_output_tokens))
        self.reasoning.setCurrentIndex(max(self.reasoning.findData(p.reasoning), 0))
        self.api_version.setText(p.api_version)
        self.timeout.setValue(int(p.timeout))
        self.max_requests.setValue(int(p.max_requests))
        self.budget_on.setChecked(p.budget_usd is not None)
        self.budget.setValue(p.budget_usd or 0.0)
        self.price_on.setChecked(p.price_in is not None and p.price_out is not None)
        self.price_in.setValue(p.price_in or 0.0)
        self.price_out.setValue(p.price_out or 0.0)
        self.tools.setChecked(p.tools)
        self.allow_private.setChecked(p.allow_private)
        self._show_caps()

    def new_profile(self):
        a = next(iter(ADAPTERS.values()))
        taken = [p.id for p in profiles.load()]
        p = profiles.ModelProfile(id=profiles.slug("model", taken), name=_t("Новая модель"), adapter=a.ID,
                                  base_url=a.DEFAULT_URL, auth=a.DEFAULT_AUTH)
        self.list.clearSelection()
        self.fill(p)
        self.current_id = None

    def _adapter_changed(self, _i):
        a = ADAPTERS[self.adapter.currentData()]
        defaults = {x.DEFAULT_URL for x in ADAPTERS.values()}
        if not self.base_url.text().strip() or self.base_url.text().strip() in defaults:
            self.base_url.setText(a.DEFAULT_URL)
        self.auth.setCurrentIndex(max(self.auth.findData(a.DEFAULT_AUTH), 0))
        self._show_caps()

    def _show_caps(self):
        a = ADAPTERS.get(self.adapter.currentData())
        if a is None:
            return
        c = a.capabilities(dataclasses.replace(self.profile(validate=False), tools=self.tools.isChecked()))
        yes, no = _t("есть"), _t("нет")
        self.caps.setText(_t("Возможности адаптера: ") + ", ".join(
            f"{_t(k)}: {yes if v else no}" for k, v in (("список моделей", c["list_models"]), ("поток", c["stream"]),
                                                        ("инструменты", c["tools"]), ("рассуждение", c["reasoning"]))))

    def profile(self, validate=True) -> profiles.ModelProfile:
        taken = [p.id for p in profiles.load() if p.id != self.current_id]
        pid = self.current_id or profiles.slug(self.name.text() or "model", taken)
        p = profiles.ModelProfile(
            id=pid, name=self.name.text().strip(), adapter=self.adapter.currentData(),
            base_url=self.base_url.text().strip(), model=self.model.currentText().strip(), auth=self.auth.currentData(),
            temperature=self.temperature.value() if self.temp_on.isChecked() else None,
            max_output_tokens=self.max_tokens.value(), reasoning=self.reasoning.currentData(),
            api_version=self.api_version.text().strip(), timeout=float(self.timeout.value()),
            max_requests=self.max_requests.value(), budget_usd=self.budget.value() if self.budget_on.isChecked() else None,
            price_in=self.price_in.value() if self.price_on.isChecked() else None,
            price_out=self.price_out.value() if self.price_on.isChecked() else None,
            tools=self.tools.isChecked(), allow_private=self.allow_private.isChecked())
        if validate:
            problem = p.validate()
            if problem:
                raise ValueError(problem)
        return p

    # ------------------------------------------------------------------ сохранение
    def save(self):
        """Сохранить профиль (и ключ — в хранилище секретов). Поставщику ничего не отправляется."""
        try:
            p = self.profile()
        except ValueError as e:
            QMessageBox.warning(self, APP_NAME, _t("Профиль не сохранён: ") + str(e))
            return None
        typed = self.key.text().strip()
        if typed:
            store = self._store()
            if store is None:
                QMessageBox.warning(self, APP_NAME, _t("Хранилище секретов DKP OS недоступно: ключ не сохранён."))
                return None
            try:
                store.set(p.secret_key, typed)
            except ContractError as e:
                QMessageBox.warning(self, APP_NAME, _t("Ключ не сохранён: ") + e.message)
                return None
            self.key.clear()
        profiles.upsert(p)
        self.current_id = p.id
        self._reload(select=p.id)
        self.panel.reload_providers()
        self.log(_t("Профиль сохранён: ") + p.name + (" · " + _t("ключ сохранён") if self._key_saved(p.id) else ""))
        return p

    def select(self):
        p = self.save()
        if p is None:
            return None
        if self.panel.running:
            self.log(_t("Агент работает: профиль будет доступен после завершения хода (текущий запрос не меняется)."))
            return p
        self.panel.reload_providers(select=f"api:{p.id}")
        return p

    def delete_profile(self):
        if not self.current_id:
            return False
        p = profiles.get(self.current_id)
        if p is None or QMessageBox.question(self, APP_NAME, _t(f"Удалить профиль «{p.name}» и его ключ?")) \
                != QMessageBox.Yes:
            return False
        store = self._store()
        if store is not None and self._key_saved(p.id):
            try:
                store.delete(p.secret_key)
            except ContractError as e:
                self.log(_t("Ключ не удалён: ") + e.message)
        profiles.remove(p.id)
        self.current_id = None
        self._reload()
        self.panel.reload_providers()
        return True

    # ------------------------------------------------------------------ сетевые операции (в фоне)
    def log(self, text):
        self.output.appendPlainText(text)

    def _start(self, title, fn):
        if self.busy:
            return False
        try:
            p = self.profile()
            key = self._key_for(p)
        except (ValueError, ApiError) as e:
            self.log(_t("Ошибка: ") + str(getattr(e, "message", e)))
            return False
        self.busy = True
        for b in (self.list_btn, self.check_btn, self.test_btn):
            b.setEnabled(False)
        self.log(f"{title}: {p.base_url}")

        def work():
            try:
                res = ("ok", fn(p, key))
            except ApiError as e:
                res = ("error", f"{e.code}: {e.message}")
            except egress.EgressError as e:
                res = ("error", f"{e.code}: {e.message}")
            except Exception as e:     # noqa: BLE001 — показать, а не уронить окно
                res = ("error", f"{type(e).__name__}: {e}")
            self.finished_op.emit((title, res))
        threading.Thread(target=work, daemon=True).start()
        return True

    def _op_done(self, payload):
        title, (status, value) = payload
        self.busy = False
        for b in (self.list_btn, self.check_btn, self.test_btn):
            b.setEnabled(True)
        if status == "error":
            self.log(f"✖ {title}: {value}")
        elif callable(value):
            value()
        else:
            self.log(f"✔ {title}: {value}")

    def fetch_models(self):
        def fn(p, key):
            try:
                models = ADAPTERS[p.adapter].list_models(p, key)
            except ListingUnsupported as e:
                return lambda: self.log("ℹ " + e.message)

            def show():
                self.models_found = models
                cur = self.model.currentText()
                self.model.clear()
                for m in models:
                    self.model.addItem(m["id"], m["id"])
                self.model.setEditText(cur)
                self.log(_t(f"Моделей получено: {len(models)}"))
            return show
        return self._start(_t("Список моделей"), fn)

    def check_connection(self):
        """Проверка без генерации: точка доступа, ключ, наличие Model ID в списке (если список есть)."""
        def fn(p, key):
            ep = egress.endpoint(p.base_url, p.allow_private)
            try:
                models = ADAPTERS[p.adapter].list_models(p, key)
            except ListingUnsupported:
                return (_t(f"точка доступа {ep.origin} отвечает, но не отдаёт список моделей; Model ID «{p.model}» "
                           "можно проверить только тестовым запросом"))
            ids = {m["id"] for m in models}
            if p.model in ids:
                return _t(f"точка доступа {ep.origin}, ключ принят, модель «{p.model}» есть в списке")
            return (_t(f"точка доступа {ep.origin}, ключ принят, но модели «{p.model}» нет в списке "
                       f"({len(ids)} моделей). Другая модель не подставляется."))
        return self._start(_t("Проверка подключения"), fn)

    def test_request(self, confirmed=None):
        try:
            p = self.profile()
        except ValueError as e:
            self.log(_t("Ошибка: ") + str(e))
            return False
        if confirmed is None:
            confirmed = QMessageBox.question(
                self, APP_NAME, _t(f"Будет выполнен один запрос генерации к модели «{p.model}» ({p.base_url}): "
                                   "короткий ответ, до 16 токенов. Стоимость зависит от тарифа поставщика и может "
                                   "быть ненулевой. Выполнить?")) == QMessageBox.Yes
        if not confirmed:
            self.log(_t("Тестовый запрос отменён."))
            return False

        def fn(p, key):
            tiny = dataclasses.replace(p, max_output_tokens=16, reasoning="")
            text, model, usage = "", "", {}
            for kind, value in ADAPTERS[p.adapter].stream(tiny, key, "", [{"role": "user", "text": "Reply with: OK"}],
                                                          []):
                if kind == "text":
                    text += value
                elif kind == "model":
                    model = value
                elif kind == "usage":
                    usage = value
            return (_t(f"ответ: «{text.strip()[:80]}» · модель {model or p.model} · токены "
                       f"{usage.get('input_tokens')}/{usage.get('output_tokens')}"))
        return self._start(_t("Тестовый запрос"), fn)
