# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экраны «Оборудование», «Ресурсы», «Память» (ACE-R14).

Оборудование: только реальные датчики; недоступное — unknown с причиной
(ACE-R05). Ресурсы: детерминированные профили и журнал решений (R06).
Память: пять слоёв, происхождение, верификация, scope-изоляция (R07)."""
from __future__ import annotations

import json

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox,
                               QTabWidget, QTextBrowser, QVBoxLayout,
                               QWidget)
from PySide6.QtCore import Qt

from dkp_ace.domain import MemoryKind, MemoryRecord
from dkp_ace.i18n import _t
from dkp_ace.ui.widgets.common import StateView


class HardwareScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("hw.title"))
        title.setObjectName("h1")
        root.addWidget(title)
        note = QLabel(_t("hw.honest") + ". " + _t("hw.storage_only"))
        note.setWordWrap(True)
        root.addWidget(note)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_inventory(), _t("hw.snapshot"))
        self._tabs.addTab(self._build_monitor(), _t("hw.monitor"))
        root.addWidget(self._tabs, 1)

    def _build_inventory(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        btn = QPushButton(_t("hw.snapshot"))
        btn.setObjectName("primary")
        btn.clicked.connect(self.reload)
        layout.addWidget(btn)
        self._inventory = QTextBrowser()
        self._state = StateView(self._inventory)
        layout.addWidget(self._state, 1)
        self._inventory.setPlainText(_t("common.empty"))
        return wrap

    def _build_monitor(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        self._monitor_view = QTextBrowser()
        layout.addWidget(self._monitor_view)
        hint = QLabel(_t("home.start") + " → " + _t("nav.home"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return wrap

    def reload(self) -> None:
        try:
            snapshot = self._svc.resources.hardware_snapshot()
            self._inventory.setPlainText(
                json.dumps(snapshot, ensure_ascii=False, indent=1))
            self._state.show_content()
        except Exception as exc:  # noqa: BLE001
            self._state.show_empty(f"{_t('common.error')}: {exc}")
        try:
            latest = self._svc.ctx.hw.latest or {}
            if latest:
                self._monitor_view.setPlainText(json.dumps(
                    latest, ensure_ascii=False, indent=1))
            else:
                self._monitor_view.setPlainText(_t("common.empty"))
        except Exception:  # noqa: BLE001
            pass


class ResourcesScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("res.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        row = QHBoxLayout()
        self._profile = QComboBox()
        for name in self._svc.resources.profiles():
            self._profile.addItem(name)
        apply_btn = QPushButton(_t("res.set"))
        apply_btn.setObjectName("primary")
        apply_btn.clicked.connect(self._apply_profile)
        decide_btn = QPushButton(_t("res.decide"))
        decide_btn.clicked.connect(self._decide)
        row.addWidget(QLabel(_t("res.profile") + ":"))
        row.addWidget(self._profile, 1)
        row.addWidget(apply_btn)
        row.addWidget(decide_btn)
        root.addLayout(row)

        self._decision = QLabel("")
        self._decision.setWordWrap(True)
        root.addWidget(self._decision)
        self._guards = QLabel("")
        self._guards.setWordWrap(True)
        root.addWidget(self._guards)

        # фактическое исполнение (§8): запрошенный профиль ОТДЕЛЬНО от
        # применённого плана (план = реальные флаги процесса бэкенда)
        self._runtime_view = QTextBrowser()
        self._runtime_view.setMaximumHeight(170)
        root.addWidget(QLabel(_t("res.runtime") + " (" +
                              _t("res.requested") + " / " +
                              _t("res.applied") + "):"))
        root.addWidget(self._runtime_view)

        self._log_view = QTextBrowser()
        root.addWidget(QLabel(_t("res.log") + ":"))
        root.addWidget(self._log_view, 1)

    def _reload_runtime(self) -> None:
        """Отобразить фактическое состояние (никаких демонстрационных
        значений: план применён или честно не применён — §8)."""
        import json
        runtime = self._svc.resources.runtime.to_dict()
        if runtime.get("applied_plan"):
            plan = runtime["applied_plan"]
            text = (f"{_t('res.requested')}: "
                    f"{runtime['requested_profile']}\n"
                    f"{_t('res.applied')}: {plan['engine']}, "
                    f"{_t('res.device')}={plan['device']}, "
                    f"threads={plan['threads']}, "
                    f"gpu_layers={plan['gpu_layers']}, "
                    f"ctx={plan['ctx_size']}\n"
                    f"{_t('res.engine_actual')}: "
                    f"{runtime['backend_engine']} "
                    f"({runtime['backend_device']})\n"
                    f"{_t('res.cmdline')}: "
                    f"{' '.join(runtime['backend_cmdline'])[:160]}")
        else:
            text = (f"{_t('res.requested')}: "
                    f"{runtime['requested_profile']}\n"
                    f"{_t('res.applied')}: {_t('res.not_applied')}")
        self._runtime_view.setPlainText(text)

    def _apply_profile(self) -> None:
        name = self._profile.currentText()
        try:
            if not self._svc.resources.can_switch():
                self._decision.setText(_t("res.cooldown"))
                return
            profile = self._svc.resources.set_profile(name)
            self._decision.setText(
                f"{profile.name}: {profile.notes}")
        except Exception as exc:  # noqa: BLE001
            self._decision.setText(f"{_t('common.error')}: {exc}")
        self._decide()

    def _decide(self) -> None:
        try:
            decision = self._svc.resources.decide()
            self._decision.setText(
                f"{_t('res.decide')}: engine={decision.engine}, "
                f"threads={decision.threads} — {decision.reason}")
            if decision.guards:
                self._guards.setText(
                    f"⚠ {_t('res.guards')}: {decision.guards}")
        except Exception as exc:  # noqa: BLE001
            self._decision.setText(f"{_t('common.error')}: {exc}")
        self.reload()

    def reload(self) -> None:
        entries = self._svc.resources.decision_log(30)
        lines = [f"[{e['at']}] {e['profile']} → {e['decision']}: "
                 f"{e['reason']}" for e in entries]
        self._log_view.setPlainText("\n".join(lines) or _t("common.empty"))
        self._reload_runtime()


class MemoryScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("mem.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        space_row = QHBoxLayout()
        self._space = QComboBox()
        self._space.setEditable(True)
        space_row.addWidget(QLabel(_t("mem.space") + ":"))
        space_row.addWidget(self._space, 1)
        add_space_btn = QPushButton("+")
        add_space_btn.clicked.connect(self._add_space)
        space_row.addWidget(add_space_btn)
        root.addLayout(space_row)

        search_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText(_t("common.search"))
        self._search_mode = QComboBox()
        for key, label in (("hybrid", _t("mem.hybrid")),
                           ("semantic", _t("mem.semantic")),
                           ("lexical", _t("mem.lexical"))):
            self._search_mode.addItem(label, key)
        search_btn = QPushButton(_t("common.search"))
        search_btn.clicked.connect(self._search_records)
        put_btn = QPushButton(_t("mem.put"))
        put_btn.clicked.connect(self._put_record)
        health_btn = QPushButton(_t("mem.health"))
        health_btn.clicked.connect(self._show_health)
        reindex_btn = QPushButton(_t("mem.reindex"))
        reindex_btn.clicked.connect(self._reindex)
        search_row.addWidget(self._search, 2)
        search_row.addWidget(self._search_mode)
        search_row.addWidget(search_btn)
        search_row.addWidget(put_btn)
        search_row.addWidget(health_btn)
        search_row.addWidget(reindex_btn)
        root.addLayout(search_row)
        self._index_status = QLabel("")
        self._index_status.setWordWrap(True)
        root.addWidget(self._index_status)

        self._list = QListWidget()
        self._list.itemClicked.connect(self._show_record)
        root.addWidget(self._list, 1)

        btn_row = QHBoxLayout()
        self._verify_btn = QPushButton(_t("mem.verify"))
        self._verify_btn.clicked.connect(self._verify_record)
        self._delete_btn = QPushButton(_t("common.delete"))
        self._delete_btn.clicked.connect(self._delete_record)
        self._export_btn = QPushButton(_t("mem.export"))
        self._export_btn.clicked.connect(self._export_space)
        btn_row.addWidget(self._verify_btn)
        btn_row.addWidget(self._delete_btn)
        btn_row.addWidget(self._export_btn)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        self._details = QTextBrowser()
        root.addWidget(self._details, 1)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

    def _add_space(self) -> None:
        text = self._space.currentText().strip()
        if text:
            self._space.addItem(text)
            self._space.setCurrentText(text)

    def _show_health(self) -> None:
        """Здоровье знаний: противоречия/устаревание — честный отчёт."""
        import json
        space = self._space.currentText().strip() or None
        try:
            health = self._svc.memory.knowledge_health(space)
            self._details.setPlainText(json.dumps(
                health, ensure_ascii=False, indent=1))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _reindex(self) -> None:
        """Переиндексация векторного индекса текущей embedding-моделью."""
        try:
            result = self._svc.memory.reindex_memory()
            self._status.setText(f"{_t('mem.reindex')}: "
                                  f"{result.get('reindexed', 0)}")
            self.reload()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def reload(self) -> None:
        if self._space.count() == 0:
            self._space.addItem(self._svc.ctx.user_space)
        try:
            status = self._svc.memory.memory_index_status()
            provider = status.get("provider") or _t("mem.lexical")
            self._index_status.setText(
                f"{_t('mem.index_status')}: {provider} "
                f"({status.get('vectors', 0)} векторов)")
        except Exception:  # noqa: BLE001
            self._index_status.setText("")
        space = self._space.currentText().strip()
        self._list.clear()
        self._records: dict[str, MemoryRecord] = {}
        try:
            for record in self._svc.memory.list_records(space, limit=300):
                label = (f"[{record.kind.value}/{record.verification.value}] "
                         f"{record.subject or '—'}: {record.content[:60]}")
                if record.verification.value == "synthetic":
                    label = "🌀 " + label
                item = QListWidgetItem(label)
                self._records[record.record_id] = record
                item.setData(Qt.ItemDataRole.UserRole, record.record_id)
                self._list.addItem(item)
            if not self._list.count():
                self._status.setText(_t("common.empty"))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _search_records(self) -> None:
        space = self._space.currentText().strip()
        query = self._search.text().strip()
        if not query:
            self.reload()
            return
        mode = self._search_mode.currentData() or "hybrid"
        self._list.clear()
        self._records = {}
        try:
            for item in self._svc.memory.search(space, query, limit=50,
                                                 mode=mode):
                record = self._svc.memory.get(item["record_id"], space)
                label = (f"[{record.kind.value}/{record.verification.value}] "
                         f"{record.subject or '—'}: "
                         f"{item['excerpt'][:60]}")
                self._records[record.record_id] = record
                list_item = QListWidgetItem(label)
                list_item.setData(Qt.ItemDataRole.UserRole,
                                   record.record_id)
                self._list.addItem(list_item)
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _selected_record(self) -> MemoryRecord | None:
        item = self._list.currentItem()
        if item is None:
            return None
        return self._records.get(item.data(Qt.ItemDataRole.UserRole))

    def _show_record(self, item) -> None:
        record = self._records.get(item.data(Qt.ItemDataRole.UserRole))
        if record:
            self._details.setPlainText(
                json.dumps(record.to_dict(), ensure_ascii=False, indent=1))

    def _put_record(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("mem.put"))
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        content = QPlainTextEdit()
        subject = QLineEdit()
        kind = QComboBox()
        kind.addItems([k.value for k in MemoryKind
                       if k != MemoryKind.PARAMETRIC])
        form.addRow(_t("mem.content"), content)
        form.addRow(_t("mem.subject"), subject)
        form.addRow(_t("mem.kind"), kind)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        space = self._space.currentText().strip()
        try:
            record = self._svc.memory.observe(
                space, content.toPlainText().strip(),
                subject=subject.text().strip(),
                kind=MemoryKind(kind.currentText()))
            self._status.setText(f"OK: {record.record_id[:10]}…")
            self.reload()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _verify_record(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("mem.verify"))
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        evidence = QLineEdit()
        evidence.setPlaceholderText("evidence ref (source/факт)")
        form.addRow(_t("mem.verify"), evidence)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            verified = self._svc.memory.verify(
                record.record_id, evidence.text().strip() or "manual")
            self._status.setText(_t("mem.verified"))
            self.reload()
            self._details.setPlainText(json.dumps(
                verified.to_dict(), ensure_ascii=False, indent=1))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _delete_record(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        space = self._space.currentText().strip()
        answer = QMessageBox.question(
            self, _t("common.delete"),
            f"{record.record_id[:12]}… — " + _t("mem.deleted") + "?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            if self._svc.memory.delete(record.record_id, space):
                self._status.setText(_t("mem.deleted"))
                self.reload()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _export_space(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        space = self._space.currentText().strip()
        path, _ = QFileDialog.getSaveFileName(
            self, _t("mem.export"), f"ace-memory-{space.split(':')[-1]}.json")
        if not path:
            return
        try:
            data = self._svc.memory.export_space(space)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            self._status.setText(f"{_t('common.export')}: {path}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
