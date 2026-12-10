# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""EmbeddedHostAdapter: подключение DKP-ACE к хосту (ACE-R02; контракты 14/15).

Правила:
* права, ресурсы, хранилище, события, секреты, аудит, сеть, workspace,
  scheduler принадлежат ХОСТУ: ACE использует их через порты и никогда
  не создаёт вторую систему прав;
* отсутствующая служба (None) => зависящая функция честно отключается
  («unavailable», не обход — контракт 0.2);
* встроенный режим не повышает права: проверка идёт через Permission
  Manager хоста (default deny);
* никакой прямой импорт внутренних модулей DKP-OS, никакого глобального
  QApplication, никакой записи в чужие профили;
* снятие (deactivate) останавливает задачи, дочерние процессы и снимает
  все подписки/команды — без сирот (контракт 14).

Функции активации/деактивации (activate/deactivate) — единственная
точка входа для хоста по dkp-plugin.json (манифест контракта 14);
в standalone они не используются.
"""
from __future__ import annotations

from typing import Any, Optional

import dkp_ace.ports.host_services as hs
from dkp_ace.domain.errors import Error, ErrorCode


class EmbeddedHostAdapter:
    """Обёртка HostServices хоста с проверками контрактов.

    Не реализует ничего сам: передаёт службы хоста, проверяет версии
    (require) и фиксирует отсутствующие службы как unavailable.
    """

    def __init__(self, services: hs.HostServices):
        self._host = services
        self._registered_commands: list[str] = []
        self._unsubscribers: list[Any] = []

    @property
    def host(self) -> hs.HostServices:
        return self._host

    # -- проверка контрактов ---------------------------------------------------

    def require(self, contract: str, min_version: str) -> None:
        self._host.require(contract, min_version)

    def unavailable_reason(self, service: str) -> Optional[str]:
        """Причина недоступности службы хоста (или None, если есть)."""
        attr = getattr(self._host, service, None)
        if attr is None:
            return (f"Служба хоста {service!r} не предоставлена "
                    "(HostServices=None); функция отключена")
        return None

    # -- регистрация команд (контракт 1; пространство ace.*) ----------------------

    def register_command(self, command_id: str, title: str, handler,
                         description: str = "", params: dict | None = None,
                         category: str = "", permissions=("read",),
                         with_caller: bool = False) -> None:
        """DKP OS (ACE-C06): команда — тип ``Command`` хоста (контракт 1), обработчик ``(ctx, params)``,
        права из словаря хоста (read, write, exec, net, ui, dangerous). ``with_caller`` — обработчику передаётся
        владелец вызова (``owner_of``): задачи и их результаты принадлежат тому, кто их поставил."""
        from dkpreadeditor.core.commands import Command
        from dkpreadeditor.core.schema import object_schema
        if with_caller:
            run = lambda ctx, p: handler(p or {}, owner_of(ctx.caller))  # noqa: E731
        else:
            run = lambda ctx, p: handler(p or {})  # noqa: E731
        command = Command(command_id, title, run, description=description,
                          params=params or object_schema({}), permissions=frozenset(permissions),
                          category=category or "DKP-ACE")
        self._host.commands.register(command)
        self._registered_commands.append(command_id)

    def _bridge_events(self) -> None:
        """Мост внутренних событий ace.* на шину хоста (контракт 2:
        наружу — только идентификаторы и метаданные)."""

        def forward(event):
            try:   # DKP OS (ACE-C05): источник события ставит хост — параметра source нет
                self._host.events.publish(event.name, event.data,
                                          correlation_id=event.correlation_id,
                                          schema=event.schema)
            except Exception:  # noqa: BLE001 — сбой моста не ломает шину
                pass

        if getattr(self._host, "events", None) is None:
            return
        from dkp_ace.application.context import global_event_bus
        self._unsubscribers.append(            # DKP OS (ACE-C02): global_event_bus — функция
            global_event_bus().subscribe("ace.*", forward))

    def _dispose(self) -> None:
        """Снятие: команды, подписки (контракт 14)."""
        for command_id in self._registered_commands:
            try:
                self._host.commands.unregister(command_id)
            except Exception:  # noqa: BLE001 — снятие не падает
                pass
        self._registered_commands.clear()
        for unsubscribe in self._unsubscribers:
            try:
                unsubscribe()
            except Exception:  # noqa: BLE001
                pass
        self._unsubscribers.clear()


class PluginHandle:
    """Хэндл плагина (контракт 14): deactivate останавливает всё."""

    def __init__(self, adapter: EmbeddedHostAdapter, services):
        self._adapter = adapter
        self._services = services

    def deactivate(self) -> None:
        # 1) остановить задания и дочерние процессы (LLM backend)
        try:
            self._services.stop_all("plugin_deactivate")
        except Exception:  # noqa: BLE001
            pass
        # 2) снять команды и подписки
        self._adapter._dispose()


def activate(services: hs.HostServices) -> PluginHandle:
    """Точка входа плагина (dkp-plugin.json → entry). Никаких прав
    сверх хостовых; сбой активации не должен мешать хосту."""
    adapter = EmbeddedHostAdapter(services)
    # DKP OS (ACE-C01): require() принимает минимальную версию; диапазоны проверяет хост по манифесту
    adapter.require("commands", "1.0")
    adapter.require("storage", "1.0")
    # отложенная сборка сервисов: application.build_services(adapter)
    from dkp_ace.application.context import build_services
    app_services = build_services(embedded=adapter)
    app_services.ctx.isolated_runner = isolated_runner(services)        # ACE-P02: стенд — в песочнице DKP OS
    app_services.ctx.signature_checker = signature_checker(services)    # ACE-S02: подпись проверяет DKP OS
    app_services.lab.llm_frozen = 'Локальный кодовый агент заморожен по решению владельца DKP OS (S-28 §3.3): LLM-анализ кода и предложения изменений не запускаются. Сравнение подготовленных кандидатов и остальные службы DKP-ACE работают.'   # S-28 §3.3, D-092
    adapter._bridge_events()
    adapter.register_command("ace.status", "Состояние DKP-ACE", lambda p: status(app_services),
                             description="Ресурсы, модель, память, сон, задания DKP-ACE (без содержимого)")
    adapter.register_command("ace.stop_all", "Остановить всю активность DKP-ACE",
                             lambda p: app_services.stop_all("host"), permissions=("exec",),
                             description="Задания, сон, переоценка ресурсов, локальные LLM-серверы")
    adapter.register_command("ace.generate", "Локальная генерация DKP-ACE для подсистем",
                             lambda p: generate(app_services, p), params=GENERATE_PARAMS, permissions=(),
                             description="Служба DKP OS ai.generate (S-25 §8.4): только движки этого компьютера; "
                                         "запрос и ответ не сохраняются, память ACE не подмешивается")
    register_task_commands(adapter, app_services)
    app_services.tasks.reconcile()        # задачи, прерванные перезапуском DKP OS, не остаются «в работе»
    events = getattr(services, "events", None)
    if events is not None:               # «Остановить всю ИИ-активность» DKP OS останавливает и ACE (сценарий F)
        sub = events.subscribe("agent.stop_all", lambda e: app_services.stop_all("agent.stop_all"))
        adapter._unsubscribers.append(sub.cancel)
    _ACTIVE["services"] = app_services
    return PluginHandle(adapter, app_services)


_ACTIVE: dict = {}


USER_KINDS = frozenset({"ui", "shortcut", "palette", "system", "test"})


def owner_of(caller) -> str:
    """Владелец задачи: «user» — действие пользователя DKP OS; «plugin:<id>» — другая подсистема;
    «agent:<имя>» — агент."""
    kind, name = getattr(caller, "kind", ""), getattr(caller, "name", "")
    if kind in USER_KINDS:
        return "user"
    return f"{kind}:{name}" if kind and name else "unknown"


TASK_PARAMS = {
    "type": "object", "additionalProperties": False, "required": ["prompt"],
    "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 20_000},
        "system": {"type": "string", "maxLength": 4000, "default": ""},
        "max_tokens": {"type": "integer", "minimum": 1, "maximum": 2048, "default": 256},
        "temperature": {"type": "number", "minimum": 0, "maximum": 2, "default": 0.2},
        "seed": {"type": ["integer", "null"], "default": None},
        "wall_seconds": {"type": "number", "minimum": 1, "maximum": 3600, "default": 600},
        "use_memory": {"type": "boolean", "default": False},
    },
}
JOB_PARAMS = {"type": "object", "additionalProperties": False, "required": ["job_id"],
              "properties": {"job_id": {"type": "string", "minLength": 1, "maxLength": 64},
                             "consume": {"type": "boolean", "default": False}}}


def register_task_commands(adapter, app_services) -> None:
    """Задачи DKP-ACE в общем планировщике DKP OS (S-25 §9, §10 A/B/E/F): постановка сразу возвращает
    идентификатор, вычисление идёт задачей планировщика с признаком ИИ, результат хранится у ACE и выдаётся
    только владельцу."""
    tasks = app_services.tasks
    adapter.register_command("ace.task", "Задача DKP-ACE", tasks.submit_params, params=TASK_PARAMS,
                             permissions=("exec",), with_caller=True,
                             description="Вычисление на движках этого компьютера задачей планировщика DKP OS; "
                                         "результат сохраняется и выдаётся только поставившему задачу")
    adapter.register_command("ace.task_status", "Результат задачи DKP-ACE",
                             lambda p, owner: tasks.status(owner, p["job_id"], bool(p.get("consume"))),
                             params=JOB_PARAMS, permissions=("read",), with_caller=True,
                             description="Состояние и результат своей задачи DKP-ACE")
    adapter.register_command("ace.task_cancel", "Отменить задачу DKP-ACE",
                             lambda p, owner: tasks.cancel(owner, p["job_id"]),
                             params=JOB_PARAMS, permissions=("exec",), with_caller=True,
                             description="Отмена своей задачи DKP-ACE (запись получает статус cancelled)")


def signature_checker(host):
    """Проверка подписи пакетов навыков службой ``signing`` DKP OS (D-083; ACE-S02).

    Статус вычисляет DKP OS по ключам издателей, которым доверяет пользователь; ACE его только читает.
    ``trusted`` — доверие ключу сейчас: снятое после импорта доверие запрещает активацию. Без порта — None."""
    port = getattr(host, "signing", None)
    if port is None:
        return None
    from types import SimpleNamespace

    from dkp_ace.application.skill_service import SIGNATURE_SCOPE
    return SimpleNamespace(verify=lambda path: port.verify_package(path, SIGNATURE_SCOPE),
                           trusted=lambda key_id: bool(key_id) and port.trusted(key_id, SIGNATURE_SCOPE))


def isolated_runner(host):
    """Запуск скрипта стенда лаборатории в песочнице DKP OS уровня isolated (ACE-P02; контракт 6).

    Порт хоста ``sandbox`` выдаётся при одобренном праве ``sandbox.run:isolated``; ввод — только каталог данных
    ACE (каталог этапа копируется в сеанс), сети нет, окружение с нуля, понижения уровня нет. Без порта — None:
    недоверенный кандидат не исполняется. Возврат функции — статус, код, вывод, уровень и бэкенд сеанса."""
    port = getattr(host, "sandbox", None)
    if port is None:
        return None

    def run(stage_dir: str, args: list, wall_seconds: float) -> dict:
        from dkpreadeditor.core import sandbox as S
        if not (port.levels() or {}).get(S.ISOLATED):
            raise Error(ErrorCode.LAB_SANDBOX_REQUIRED,
                        "На этом компьютере нет изолированной среды DKP OS: исполнение кандидата запрещено")
        limits = S.Limits(wall_seconds=float(wall_seconds), memory_mb=512, processes=16, network=False)
        profile = S.Profile("ace-lab", S.ISOLATED, limits, runtime=S.python_runtime(), inputs=((stage_dir, "."),))
        r = port.run(profile, [S.python_executable(), *args], title="стенд лаборатории DKP-ACE")
        return {"status": r.status, "exit_code": r.exit_code, "stdout": r.stdout, "stderr": r.stderr,
                "level": r.level, "backend": r.backend}
    return run

GENERATE_PARAMS = {
    "type": "object", "additionalProperties": False, "required": ["prompt"],
    "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 200_000},
        "system": {"type": "string", "maxLength": 20_000, "default": ""},
        "max_tokens": {"type": "integer", "minimum": 1, "maximum": 4096, "default": 512},
        "temperature": {"type": "number", "minimum": 0, "maximum": 2, "default": 0.2},
        "seed": {"type": ["integer", "null"], "default": None},
        "allow_external": {"type": "boolean", "default": False},
    },
}


def generate(services, params: dict) -> dict:
    """Генерация для другой подсистемы по запросу DKP OS (служба ``ai.generate``; COURT-F15, S-25 §8.4).

    Движки ACE работают только на этом компьютере (n-gram, llama.cpp и colibri на 127.0.0.1), поэтому данные его
    не покидают (``external: False``) и ``allow_external`` ничего не расширяет. Память ACE в запрос не
    подмешивается, запрос и ответ не сохраняются ни в памяти, ни в событиях: материалы подсистемы (например,
    дела DKP Court) другим подсистемам не открываются (S-25 §8.1). Происхождение — поставщик, модель, seed."""
    result = services.chat.chat(params["prompt"], system=params.get("system", ""), use_memory=False,
                                max_tokens=int(params.get("max_tokens", 512)),
                                temperature=float(params.get("temperature", 0.2)), seed=params.get("seed"))
    provenance = dict(result.get("provenance") or {})
    provenance.update({"external": False, "seed": params.get("seed"), "source": "dkp-ace"})
    return {"answer": result["answer"], "provenance": provenance, "cancelled": bool(result.get("cancelled"))}


def status(services) -> dict:
    """Сводка состояния ACE для хоста и агентов: только метаданные, без содержимого памяти и диалогов."""
    fields = {"engine": lambda: services.models.active_engine(),
              "models": lambda: len(services.models.models()),
              "resource_profile": lambda: services.resources.current_profile(),
              "sleep_phase": lambda: str(getattr(services.sleep.phase(), "value", services.sleep.phase())),
              "memory_index": lambda: services.memory.memory_index_status()}
    out = {}
    for key, fn in fields.items():
        try:
            out[key] = fn()
        except Exception as exc:  # noqa: BLE001 — сводка не падает из-за одной службы
            out[key] = f"недоступно: {type(exc).__name__}"
    return out


def create_embedded_widget(host: hs.HostServices,
                           parent: Optional[Any] = None):
    """Фабрика встраиваемого виджета ACE (ACE-R02).

    Хост предоставляет parent; ACE НЕ создаёт QApplication и не владеет
    event loop. Возврат — QWidget главного окна ACE.
    """
    from dkp_ace.ui.main_window import ACEWindow
    # DKP OS: окно работает с уже активированными службами модуля (а не со вторым экземпляром); у поставщика
    # здесь был NameError (build_services не импортирован) — встроенное окно не открывалось
    services = _ACTIVE.get("services")
    if services is None:
        from dkp_ace.application.context import build_services
        services = build_services(embedded=EmbeddedHostAdapter(host))
    ui = getattr(host, "ui", None)
    language = ui.locale() if ui is not None else None
    return ACEWindow(services, parent=parent, language=language, host_theme=True)
