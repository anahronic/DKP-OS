# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Подключение служб ядра (подфаза 2M, A1–A9) к приложению.

* ``ui_dispatcher()`` — доставка вызовов из фоновых потоков в поток интерфейса (очередь Qt): её
  получают шина событий (события из фоновых потоков) и планировщик задач (результаты, ``task.*``).
* ``init_core_services()`` — один раз на процесс: хранилище с пространствами имён, журнал аудита,
  рабочие области, менеджер прав, файл учёта процессов. Перед этим завершаются процессы, оставшиеся
  от аварийно завершённого прошлого сеанса (``ProcessRegistry.recover``), — с записью в аудит.
* ``adopt_qprocess`` — учёт процесса ``QProcess`` (агенты, языковые серверы, отладчик) в реестре
  процессов: на Windows он помещается в объект задания (потомки завершаются вместе с ним, в том числе
  при аварии DKP OS), на POSIX — в новую сессию (группа процессов).
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, QProcess, Qt, Signal, Slot

from .. import utils
from ..core.audit import AuditService
from ..core.commands import REGISTRY
from ..core.events import BUS
from ..core.grants import MANAGER
from ..core.processes import REGISTRY as PROCESSES
from ..core.processes import ProcessRegistry
from ..core.sandbox import SandboxManager
from ..core.secrets import SecretStore
from ..core.signing import TrustStore
from ..core.storage import StorageService
from ..core.tasks import TASKS
from ..core.workspaces import WorkspaceManager

log = logging.getLogger("dkp.host")


class UiDispatcher(QObject):
    _posted = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._posted.connect(self._run, Qt.QueuedConnection)

    def post(self, fn):
        # KL-035: фоновый поток может закончить работу, когда приложение уже закрывается; сигнал удалённому
        # объекту Qt — аварийное завершение, поэтому доставка в этом случае отбрасывается
        try:
            if not shiboken6.isValid(self) or QCoreApplication.instance() is None:
                return
            self._posted.emit(fn)
        except RuntimeError:
            pass

    @Slot(object)
    def _run(self, fn):
        try:
            fn()
        except Exception:   # ошибка доставки не роняет цикл событий
            log.exception("Ошибка при доставке в поток интерфейса")


_DISPATCHER: UiDispatcher | None = None


def ui_dispatcher() -> UiDispatcher:
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = UiDispatcher(QCoreApplication.instance())
    return _DISPATCHER


@dataclass
class CoreServices:
    root: Path
    storage: StorageService
    audit: AuditService
    workspaces: WorkspaceManager
    recovered: list
    secrets: SecretStore
    sandbox: SandboxManager
    trust: TrustStore | None = None
    restore: dict | None = None      # итог восстановления данных из копии при этом запуске


_SERVICES: CoreServices | None = None


def init_core_services() -> CoreServices:
    global _SERVICES
    root = utils.data_dir()
    if _SERVICES is not None and _SERVICES.root == root:
        return _SERVICES
    storage = StorageService(root)
    # восстановление данных из копии (storage 1.1): до того, как службы и подсистемы откроют свои файлы
    restore = None
    try:
        restore = storage.apply_pending_restore()
    except Exception as e:
        log.exception("Восстановление данных из резервной копии")
        restore = {"applied": False, "namespaces": [], "error": f"{type(e).__name__}: {e}"}
    audit = AuditService(storage.data_dir("audit"))
    if restore is not None:
        try:
            audit.record("host:dkp-os", "data.restore", "storage", "done" if restore.get("applied") else "failed",
                         namespaces=list(restore.get("namespaces", [])), error=restore.get("error", ""))
        except Exception:
            pass
    workspaces = WorkspaceManager(storage.data_dir("workspaces"))
    secrets = SecretStore(storage.data_dir("secrets"), audit=audit)   # только системное хранилище ОС
    MANAGER.audit, MANAGER.workspaces = audit, workspaces
    REGISTRY.audit = audit
    disp = ui_dispatcher()
    BUS.set_dispatcher(disp.post, threading.main_thread().ident)
    TASKS.dispatcher = disp.post
    ledger = Path(storage.data_dir("tasks")) / "processes.json"
    recovered = []
    try:
        recovered = ProcessRegistry.recover(ledger)
    except Exception:
        log.exception("Восстановление процессов прошлого сеанса")
    PROCESSES.set_ledger(ledger)
    if recovered:
        try:
            audit.record("host:dkp-os", "process.recovered", "processes", "done", count=len(recovered),
                         items=[{"owner": r.get("owner", ""), "title": r.get("title", "")} for r in recovered])
        except Exception:
            pass
    # Sandbox Manager (2N): обнаружение возможностей — лениво (пробный запуск занимает секунды); здесь
    # только уборка каталогов и профилей AppContainer, оставшихся после аварийного завершения
    sandbox = SandboxManager(storage.data_dir("sandbox"), audit=audit, registry=PROCESSES)
    try:
        sandbox.recover()
    except Exception:
        log.exception("Уборка сеансов песочницы прошлого запуска")
    REGISTRY.services.update(storage=storage, audit=audit, workspaces=workspaces, tasks=TASKS, processes=PROCESSES,
                             permissions=MANAGER, secrets=secrets, sandbox=sandbox)
    # доверенные издатели пакетов (D-083): список ведёт только пользователь, подсистемы его читают
    trust = TrustStore(Path(storage.data_dir("signing")) / "trusted_publishers.json", audit=audit)
    REGISTRY.services.update(signing=trust)
    _SERVICES = CoreServices(root, storage, audit, workspaces, recovered, secrets, sandbox, trust, restore)
    return _SERVICES


def shutdown_core_services(timeout: float = 5.0):
    """Перед разрушением Qt (выход из программы, конец тестов): остановить фоновые задачи и снять
    диспетчеры, чтобы фоновые потоки не обращались к удалённым объектам Qt (KL-035)."""
    TASKS.shutdown(timeout=timeout)
    TASKS.dispatcher = None
    BUS.set_dispatcher(None)


def new_session(proc: QProcess) -> bool:
    """POSIX: запускать процесс в новой сессии (своя группа процессов) — чтобы завершать его потомков."""
    flags = getattr(QProcess, "UnixProcessFlag", None)
    flag = getattr(flags, "CreateNewSession", None) if flags is not None else None
    if flag is None or not hasattr(proc, "setUnixProcessParameters"):
        return False
    try:
        proc.setUnixProcessParameters(flag)
        return True
    except Exception:
        return False


def adopt_qprocess(proc: QProcess, *, owner: str, title: str, ai: bool, stop=None, session: bool = False):
    """Учесть запущенный ``QProcess`` в реестре процессов; запись снимается по его завершении.
    ``session`` — процесс был запущен с ``new_session`` (POSIX: группа процессов = его PID)."""
    try:
        pid = int(proc.processId())
    except RuntimeError:
        return None
    if not pid:
        return None
    entry = PROCESSES.adopt(pid, owner=owner, title=title, ai=ai, stop=stop,
                            pgid=pid if (session and os.name != "nt") else None)

    def forget(*_a, entry_id=entry.id):
        PROCESSES.forget(entry_id)
    proc.finished.connect(forget)
    return entry


def adopt_pid(pid: int, *, owner: str, title: str, ai: bool, stop=None, pgid: int | None = None):
    if not pid:
        return None
    return PROCESSES.adopt(int(pid), owner=owner, title=title, ai=ai, stop=stop, pgid=pgid)
