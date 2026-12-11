# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Резервная копия данных DKP OS и восстановление из неё (S-25 §14; storage 1.1, D-086).

* **Копия** — ZIP всех пространств данных (подсистемы, черновики, настройки служб) с манифестом: размер и SHA-256
  каждого файла. На время копирования активные подсистемы останавливаются — их базы данных копируются в
  согласованном состоянии — и затем запускаются снова. Работа идёт задачей общего планировщика.
* **Восстановление** готовится в фоне (архив проверяется как недоверенный вход) и применяется при следующем
  запуске DKP OS, до открытия служб. Текущие данные не удаляются — они переносятся в ``.before-restore-<время>``.
  Права подсистем, доверенные издатели, рабочие области агентов и журнал аудита из копии не берутся.
* **Секретов в копии нет**: они только в системном хранилище этого компьютера.
"""
from __future__ import annotations

import os
import time

from PySide6.QtWidgets import QFileDialog, QMessageBox

from ..core.tasks import TASKS, TaskSpec
from ..i18n import _t
from ..utils import APP_NAME

OWNER = "host:dkp-os"
SECRETS_NOTE = ("Секреты (ключи и токены) в копию не входят: они хранятся только в системном хранилище этого "
                "компьютера. Зашифрованные материалы дел DKP Court открываются только с ключом из хранилища секретов.")
RESTORE_WARNING = ("Данные подсистем (DKP-CE, DKP-ACE, DKP Court и других) и черновики будут заменены данными копии "
                   "при следующем запуске DKP OS. Текущие данные не удаляются: они сохранятся в папке "
                   "«.before-restore-…» в каталоге данных. Права подсистем, доверенные издатели, рабочие области "
                   "агентов и журнал аудита из копии не берутся. Ключи в копии нет: если копия сделана на другом "
                   "компьютере, зашифрованные дела DKP Court не откроются, пока ключ не перенесён, — новый ключ "
                   "поверх них DKP OS не создаёт. Продолжить?")


def _active_modules(mw) -> list:
    mm = getattr(mw, "modules", None)
    if mm is None:
        return []
    return [m["id"] for m in mm.list() if m.get("state") == "active"]


def run_backup(mw, path: str, on_finished=None) -> str:
    """Копия данных в ``path`` задачей планировщика; активные подсистемы на это время останавливаются."""
    storage = mw.core.storage
    stopped = _active_modules(mw)
    for mid in stopped:
        mw.modules.deactivate(mid)

    def done(status, result):
        for mid in stopped:
            try:
                mw.modules.activate(mid)
            except Exception:  # noqa: BLE001 — сбой подсистемы виден в окне «Подсистемы»
                pass
        if status.state == "done":
            files = sum((result or {}).values())
            QMessageBox.information(mw, APP_NAME, _t(f"Резервная копия данных создана: {path}\nФайлов: {files}.")
                                    + "\n\n" + _t(SECRETS_NOTE))
        else:
            QMessageBox.warning(mw, APP_NAME, _t(f"Резервная копия не создана: {status.error or status.state}"))
        if on_finished is not None:
            on_finished(status, result)

    return TASKS.submit(TaskSpec("data.backup", OWNER, _t("Резервная копия данных DKP OS")),
                        lambda ctx: storage.export_backup(path), on_done=done)


def backup_data(mw):
    """Инструменты → «Резервная копия данных…»."""
    default = os.path.join(os.path.expanduser("~"), time.strftime("DKP-OS-data-%Y%m%d-%H%M.zip"))
    path, _ = QFileDialog.getSaveFileName(mw, _t("Резервная копия данных DKP OS"), default, "ZIP (*.zip)")
    if not path:
        return None
    if not path.lower().endswith(".zip"):
        path += ".zip"
    if os.path.exists(path):
        QMessageBox.warning(mw, APP_NAME, _t("Файл уже существует. Выберите другое имя: копия не перезаписывает "
                                             "существующие файлы."))
        return None
    stopped = _active_modules(mw)
    if stopped:
        names = ", ".join(stopped)
        ask = _t(f"На время копирования будут остановлены подсистемы: {names}. После копирования они запустятся "
                 f"снова. Продолжить?")
        if QMessageBox.question(mw, APP_NAME, ask) != QMessageBox.Yes:
            return None
    return run_backup(mw, path)


def run_stage_restore(mw, path: str, on_finished=None) -> str:
    """Проверка копии и подготовка восстановления задачей планировщика."""
    storage = mw.core.storage

    def done(status, result):
        if status.state == "done":
            names = ", ".join(sorted((result or {}).get("namespaces", {}))) or "—"
            QMessageBox.information(mw, APP_NAME, _t(f"Восстановление подготовлено: {names}. Перезапустите DKP OS — "
                                                     f"данные будут восстановлены при запуске."))
        else:
            QMessageBox.warning(mw, APP_NAME, _t(f"Копия не принята: {status.error or status.state}"))
        if on_finished is not None:
            on_finished(status, result)

    return TASKS.submit(TaskSpec("data.restore", OWNER, _t("Восстановление данных DKP OS из копии")),
                        lambda ctx: storage.stage_restore(path), on_done=done)


def restore_data(mw):
    """Инструменты → «Восстановить данные из копии…». Уже подготовленное восстановление можно отменить."""
    storage = mw.core.storage
    if storage.pending_restore() is not None:
        ask = _t("Восстановление из копии уже подготовлено и будет применено при следующем запуске DKP OS. "
                 "Отменить его?")
        if QMessageBox.question(mw, APP_NAME, ask) == QMessageBox.Yes:
            storage.cancel_pending_restore()
            QMessageBox.information(mw, APP_NAME, _t("Подготовленное восстановление отменено."))
        return None
    path, _ = QFileDialog.getOpenFileName(mw, _t("Восстановить данные DKP OS из копии"), os.path.expanduser("~"),
                                          "ZIP (*.zip)")
    if not path:
        return None
    if QMessageBox.question(mw, APP_NAME, _t(RESTORE_WARNING)) != QMessageBox.Yes:
        return None
    return run_stage_restore(mw, path)


def report_restore(mw) -> str:
    """Итог восстановления при этом запуске — в строке состояния, один раз (без модального окна)."""
    result = getattr(mw.core, "restore", None)
    if not result:
        return ""
    mw.core.restore = None
    names = ", ".join(result.get("namespaces", [])) or "—"
    if result.get("applied"):
        text = _t(f"Данные восстановлены из резервной копии: {names}. Прежние данные сохранены: "
                  f"{result.get('previous', '')}")
    else:
        text = _t(f"Восстановление данных из копии не выполнено: {result.get('error', '')}. Копия ждёт следующего "
                  f"запуска; отменить — Инструменты → «Восстановить данные из копии…».")
    mw.statusBar().showMessage(text, 30000)
    return text
