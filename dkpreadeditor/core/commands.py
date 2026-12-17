# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реестр команд — единственный путь выполнения действий (ADR-0003, DKP-DEV-001.02).

Интерфейс (меню, кнопки, горячие клавиши, палитра), скрипты, ИИ-агенты и плагины выполняют
действия только через ``CommandRegistry.execute(id, params, caller)``. Отдельных реализаций одного
действия для разных вызывающих нет.

Каждое выполнение:
1. Поиск команды. Неизвестная — ``CommandError("unknown_command")``.
2. Проверка параметров по схеме (подстановка значений по умолчанию) — ``invalid_params``.
3. Проверка контекста: все предикаты ``command.context`` истинны — ``context_unavailable``.
4. Проверка разрешений вызывающего: ``caller.permissions`` должно включать все
   ``command.permissions``; ``None`` — пользователь (полные права) — ``permission_denied``.
5. Вызов обработчика с ``CommandContext`` (токен отмены, сервисы, вызывающий).
   ``Cancelled`` — ``cancelled``, прочие исключения — ``failed``.
6. Проверка результата по схеме ``result`` (если задана).
7. Запись в журнал и событие ``command.executed`` / ``command.failed`` на шине.

Версия 1.1 (контракт 1, A6):
* ``correlation_id`` — связь вызова с событиями, задачами и аудитом (по умолчанию — из контекста
  ``events.correlation()`` или новый);
* обработчик может вернуть ``Work``: ``run(ctx)`` — длительная часть без Qt, ``then(value)`` — итог в
  потоке интерфейса. ``execute`` выполняет её сразу в текущем потоке, ``submit`` — в общем
  планировщике задач (``core/tasks``) без блокировки интерфейса; так выполняются вызовы MCP;
* вызовы агентов и подключаемых модулей записываются в журнал аудита (``registry.audit``) до и после
  исполнения; если аудит недоступен, вызов отклоняется (fail-closed, контракт 12).

Журнал не хранит содержимое параметров (документы, пароли): только имена параметров и типы
значений (SECURITY_MODEL.md).
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .events import BUS, EventBus, correlation, current_correlation
from .schema import SchemaError, check_schema, freeze, object_schema, thaw, validate

CONTRACT_VERSION = "1.2"
COMMAND_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")

PERMISSIONS = {
    "read": "читает документы и файлы",
    "write": "изменяет документы или файлы",
    "exec": "запускает внешние процессы",
    "net": "обращается к сети",
    "ui": "открывает окна и диалоги (нужен пользователь)",
    "dangerous": "необратимое или опасное действие (требует подтверждения)",
}

CALLER_KINDS = {"ui", "shortcut", "palette", "script", "agent", "plugin", "test", "system"}
AUDITED_CALLERS = frozenset({"agent", "plugin"})
ALL_PERMISSIONS = frozenset(PERMISSIONS)


class CommandError(Exception):
    CODES = {"unknown_command", "invalid_params", "context_unavailable", "permission_denied", "cancelled",
             "failed", "invalid_result", "budget_exceeded"}

    def __init__(self, code: str, message: str, command_id: str = "", details: Any = None):
        assert code in self.CODES, code
        super().__init__(f"[{code}] {command_id}: {message}" if command_id else f"[{code}] {message}")
        self.code, self.message, self.command_id, self.details = code, message, command_id, details


class Cancelled(Exception):
    """Поднимается обработчиком (обычно через ``token.raise_if_cancelled()``) при отмене."""


class CancelToken:
    def __init__(self):
        self._ev = threading.Event()

    def cancel(self):
        self._ev.set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()

    def raise_if_cancelled(self):
        if self._ev.is_set():
            raise Cancelled()


@dataclass(frozen=True)
class Caller:
    """Кто вызывает команду. **Fail-closed** (QA-001-002): права есть только те, что переданы явно;
    тип вызывающего (``kind``) сам по себе прав не даёт. ``permissions=None`` означает «нет прав».

    Доверенные контексты создаёт только код самого приложения внутри процесса: ``USER`` (интерфейс,
    клавиши), ``SYSTEM`` (служебные действия приложения); оболочка — ``UI`` и ``PALETTE``
    (``shell/``). Агенты и плагины получают ``Caller`` только от адаптера с политикой
    (``core.permissions.AgentPolicy.caller``) — никогда из данных внешнего клиента. Python-объекты
    не являются песочницей для недоверенного кода в том же процессе (SECURITY_MODEL.md).
    """
    kind: str = "ui"
    name: str = ""
    permissions: frozenset = frozenset()

    def __post_init__(self):
        if self.kind not in CALLER_KINDS:
            raise ValueError(f"Неизвестный тип вызывающего: {self.kind}")
        perms = frozenset() if self.permissions is None else frozenset(self.permissions)
        unknown = perms - ALL_PERMISSIONS
        if unknown:
            raise ValueError(f"Неизвестные разрешения: {sorted(unknown)}")
        object.__setattr__(self, "permissions", perms)

    def allows(self, needed) -> bool:
        return frozenset(needed) <= self.permissions

    @classmethod
    def trusted(cls, kind: str, name: str = "") -> "Caller":
        """Доверенный контекст приложения со всеми разрешениями (только для кода оболочки и ядра)."""
        if kind not in ("ui", "shortcut", "palette", "system", "test"):
            raise ValueError(f"тип {kind!r} не может быть доверенным контекстом")
        return cls(kind, name, permissions=ALL_PERMISSIONS)


USER = Caller.trusted("ui", "user")        # пользователь интерфейса (вызов из кода приложения)
SYSTEM = Caller.trusted("system", "dkp")   # служебные действия приложения


@dataclass(frozen=True)
class Work:
    """Длительная часть команды (1.1). ``run(ctx: TaskContext)`` выполняется в фоновом потоке и не
    обращается к Qt; ``then(value)`` — в потоке интерфейса, её значение становится результатом команды."""
    run: Callable[[Any], Any]
    then: Callable[[Any], Any] | None = None
    title: str = ""
    budget: Any = None            # tasks.Budget; по умолчанию — бюджет вызывающего


@dataclass
class CommandContext:
    registry: "CommandRegistry"
    caller: Caller
    token: CancelToken
    services: dict

    def service(self, name: str):
        if name not in self.services:
            raise CommandError("failed", f"сервис {name!r} недоступен")
        return self.services[name]


@dataclass(frozen=True)
class Command:
    id: str
    title: str
    handler: Callable[[CommandContext, dict], Any]
    description: str = ""
    params: dict = field(default_factory=object_schema)
    result: dict = field(default_factory=dict)
    context: tuple = ()
    permissions: frozenset = frozenset()
    side_effects: str = ""
    undoable: bool = False
    cancellable: bool = False
    category: str = ""
    shortcut: str = ""

    def __post_init__(self):
        if not COMMAND_ID.match(self.id):
            raise ValueError(f"Недопустимый идентификатор команды: {self.id!r} (нужно вида 'file.save')")
        object.__setattr__(self, "permissions", frozenset(self.permissions))
        object.__setattr__(self, "context", tuple(self.context))
        unknown = self.permissions - set(PERMISSIONS)
        if unknown:
            raise ValueError(f"{self.id}: неизвестные разрешения {sorted(unknown)}")
        if self.params.get("type", "object") != "object":
            raise ValueError(f"{self.id}: схема параметров должна описывать объект")
        # контракт команды не меняется после регистрации: глубоко неизменяемые копии схем (QA-001-005)
        for name in ("params", "result"):
            schema = getattr(self, name) or {}
            try:
                check_schema(schema)
            except SchemaError as e:
                raise ValueError(f"{self.id}: схема {name}: {e}") from None
            object.__setattr__(self, name, freeze(schema))

    def describe(self) -> dict:
        """Описание без обработчика — JSON-сериализуемо (палитра, документация, MCP)."""
        return {"id": self.id, "title": self.title, "description": self.description, "params": thaw(self.params),
                "result": thaw(self.result), "context": list(self.context), "permissions": sorted(self.permissions),
                "side_effects": self.side_effects, "undoable": self.undoable, "cancellable": self.cancellable,
                "category": self.category, "shortcut": self.shortcut}


@dataclass(frozen=True)
class JournalEntry:
    ts: float
    command_id: str
    caller_kind: str
    caller_name: str
    params: dict  # имя параметра -> тип значения (без содержимого)
    ok: bool
    code: str
    duration_ms: float
    correlation_id: str = ""


def _sanitize(params: dict) -> dict:
    return {k: type(v).__name__ for k, v in (params or {}).items()}


class CommandRegistry:
    def __init__(self, bus: EventBus | None = None, keep_journal: int = 1000):
        self._commands: dict[str, Command] = {}
        self._contexts: dict[str, Callable[[], bool]] = {}
        self.services: dict[str, Any] = {}
        self.bus = bus if bus is not None else BUS
        self.journal: deque[JournalEntry] = deque(maxlen=keep_journal)
        self._lock = threading.RLock()
        self.audit = None        # AuditService (оболочка задаёт при запуске)
        self.scheduler = None    # TaskScheduler для submit(); None — общий core.tasks.TASKS

    # ---------------------------------------------------------- регистрация
    def register(self, cmd: Command) -> Command:
        with self._lock:
            if cmd.id in self._commands:
                raise ValueError(f"Команда {cmd.id} уже зарегистрирована")
            self._commands[cmd.id] = cmd
        return cmd

    def command(self, id: str, title: str, **kw):
        """Декоратор: ``@registry.command("file.save", "Сохранить", permissions={"write"})``."""
        def deco(fn):
            self.register(Command(id, title, fn, **kw))
            return fn
        return deco

    def unregister(self, id: str):
        with self._lock:
            self._commands.pop(id, None)

    def get(self, id: str) -> Command | None:
        return self._commands.get(id)

    def __contains__(self, id: str) -> bool:
        return id in self._commands

    def list(self, category: str | None = None) -> list[Command]:
        cmds = sorted(self._commands.values(), key=lambda c: c.id)
        return [c for c in cmds if category is None or c.category == category]

    # ---------------------------------------------------------- контекст
    def set_context(self, name: str, predicate: Callable[[], bool]):
        """Регистрирует предикат контекста, например ``"tab.pdf"`` → «активна вкладка PDF»."""
        self._contexts[name] = predicate

    def context_ok(self, cmd: Command) -> tuple[bool, str]:
        for name in cmd.context:
            pred = self._contexts.get(name)
            try:
                ok = bool(pred()) if pred else False
            except Exception:
                ok = False
            if not ok:
                return False, name
        return True, ""

    def is_available(self, id: str, caller: Caller = USER) -> bool:
        cmd = self._commands.get(id)
        return bool(cmd) and self.context_ok(cmd)[0] and caller.allows(cmd.permissions)

    def available(self, caller: Caller = USER) -> list[Command]:
        return [c for c in self.list() if self.is_available(c.id, caller)]

    # ---------------------------------------------------------- выполнение
    def _fail(self, id, caller, params, err: "CommandError", t0):
        self._record(id, caller, params, False, err.code, t0)
        # отказ, о котором сообщил сам модуль (``details.module_code``), помечается источником: в журнале аудита его
        # «permission_denied» не выдаётся за отказ системы разрешений DKP OS (аудит DKP-DEV-011-R1, замечание 10)
        origin = {}
        if isinstance(err.details, dict) and "module_code" in err.details:
            origin = {"origin": "module", "module_code": str(err.details["module_code"])[:64]}
        try:
            self._audit(caller, id, "failed", code=err.code, **origin)
        except CommandError:
            pass
        self.bus.publish("command.failed", {"id": id, "caller": caller.kind, "code": err.code,
                                            "message": err.message, **origin}, source="commands")

    def _audit(self, caller, id, decision, **meta):
        if self.audit is None or caller.kind not in AUDITED_CALLERS:
            return
        try:
            self.audit.record(f"{caller.kind}:{caller.name}", "command.execute", f"command:{id}", decision, **meta)
        except Exception as e:
            if decision == "allow":   # fail-closed: без записи в аудит разрешения нет
                raise CommandError("permission_denied", "журнал аудита недоступен", id) from e

    def _prepare(self, id, params, caller):
        """Шаги 1–4 и запись разрешения в аудит. Возвращает (команда, проверенные параметры)."""
        cmd = self._commands.get(id)
        if cmd is None:
            raise CommandError("unknown_command", "команда не зарегистрирована", id)
        # права проверяются первыми: без разрешения параметры и контекст не обрабатываются (QA-001-002)
        if not caller.allows(cmd.permissions):
            need = sorted(cmd.permissions - caller.permissions)
            raise CommandError("permission_denied", f"нет разрешений: {', '.join(need)}", id)
        try:
            params = validate(params, cmd.params)
        except SchemaError as e:
            raise CommandError("invalid_params", str(e), id, {"path": e.path}) from None
        ok, missing = self.context_ok(cmd)
        if not ok:
            raise CommandError("context_unavailable", f"контекст {missing!r} не выполнен", id)
        self._audit(caller, id, "allow")
        return cmd, params

    @staticmethod
    def _call(cmd, ctx, params):
        try:
            return cmd.handler(ctx, params)
        except Cancelled:
            raise CommandError("cancelled", "операция отменена", cmd.id) from None
        except CommandError:
            raise
        except Exception as e:
            raise CommandError("failed", f"{type(e).__name__}: {e}", cmd.id) from e

    @staticmethod
    def _finish_value(cmd, value):
        if cmd.result:
            try:
                validate(value, cmd.result)
            except SchemaError as e:
                raise CommandError("invalid_result", str(e), cmd.id) from None
        return value

    def _succeed(self, id, caller, params, t0):
        self._record(id, caller, params, True, "", t0)
        try:
            self._audit(caller, id, "done")
        except CommandError:
            pass
        self.bus.publish("command.executed", {"id": id, "caller": caller.kind,
                                              "duration_ms": round((time.perf_counter() - t0) * 1000, 3)},
                         source="commands")

    def _invalid_caller(self, id, t0):
        caller = Caller("system", "invalid-caller")
        err = CommandError("permission_denied", "некорректный вызывающий", id)
        self._record(id, caller, {}, False, err.code, t0)
        self.bus.publish("command.failed", {"id": id, "caller": caller.kind, "code": err.code,
                                            "message": err.message}, source="commands")
        raise err

    @staticmethod
    def _owner(caller):
        return f"{caller.kind}:{caller.name or caller.kind}"

    def execute(self, id: str, params: dict | None = None, caller: Caller = USER,
                token: CancelToken | None = None, *, correlation_id: str = "") -> Any:
        t0 = time.perf_counter()
        params = dict(params or {})
        if not isinstance(caller, Caller):  # некорректный вызывающий — отказ, а не права по умолчанию
            self._invalid_caller(id, t0)
        with correlation(correlation_id or None):
            try:
                cmd, params = self._prepare(id, params, caller)
                token = token or CancelToken()
                result = self._call(cmd, CommandContext(self, caller, token, self.services), params)
                if isinstance(result, Work):   # длительная часть — здесь же, синхронно
                    from .tasks import TaskContext, TaskSpec
                    spec = TaskSpec("command", self._owner(caller), cmd.title, ai=caller.kind == "agent")
                    try:
                        value = result.run(TaskContext.inline(spec, token))
                        result = result.then(value) if result.then else value
                    except Cancelled:
                        raise CommandError("cancelled", "операция отменена", id) from None
                    except CommandError:
                        raise
                    except Exception as e:
                        raise CommandError("failed", f"{type(e).__name__}: {e}", id) from e
                result = self._finish_value(cmd, result)
            except CommandError as err:
                self._fail(id, caller, params, err, t0)
                raise
            self._succeed(id, caller, params, t0)
        return result

    def submit(self, id: str, params: dict | None = None, caller: Caller = USER, *,
               on_done: Callable[[bool, Any], None], token: CancelToken | None = None, correlation_id: str = "",
               budget=None, priority=None, scheduler=None, guard: Callable[[], str] | None = None) -> str | None:
        """Неблокирующее выполнение (1.1). Проверки и быстрая часть — сразу, в текущем потоке; ``Work`` —
        в общем планировщике задач. Итог — ``on_done(ok, результат | CommandError)`` в потоке интерфейса.
        ``guard`` (1.2, QA-002-001) — проверка непосредственно перед стартом фоновой части (например, что
        разрешение ещё действует): непустая строка — причина отказа, фоновая часть не запускается.
        Возвращает идентификатор задачи или None (команда завершилась сразу)."""
        t0 = time.perf_counter()
        params = dict(params or {})
        if not isinstance(caller, Caller):
            self._invalid_caller(id, t0)
        with correlation(correlation_id or None) as cid:
            try:
                cmd, params = self._prepare(id, params, caller)
                token = token or CancelToken()
                result = self._call(cmd, CommandContext(self, caller, token, self.services), params)
                if not isinstance(result, Work):
                    result = self._finish_value(cmd, result)
            except CommandError as err:
                self._fail(id, caller, params, err, t0)
                on_done(False, err)
                return None
            if not isinstance(result, Work):
                self._succeed(id, caller, params, t0)
                on_done(True, result)
                return None
            from . import tasks
            work = result
            sched = scheduler or self.scheduler or tasks.TASKS
            spec = tasks.TaskSpec("command", self._owner(caller), work.title or cmd.title,
                                  budget=work.budget or budget or tasks.Budget(),
                                  priority=tasks.Priority.INTERACTIVE if priority is None else priority,
                                  correlation_id=cid, ai=caller.kind == "agent")

            def done(status, value):
                with correlation(cid):
                    try:
                        if status.state != "done":
                            if isinstance(value, CommandError):
                                raise value
                            code = {"cancelled": "cancelled", "budget_exceeded": "budget_exceeded"}.get(
                                status.state, "failed")
                            raise CommandError(code, status.error or code, id)
                        out = self._finish_value(cmd, work.then(value) if work.then else value)
                    except CommandError as err:
                        self._fail(id, caller, params, err, t0)
                        on_done(False, err)
                        return
                    except Exception as e:
                        err = CommandError("failed", f"{type(e).__name__}: {e}", id)
                        self._fail(id, caller, params, err, t0)
                        on_done(False, err)
                        return
                    self._succeed(id, caller, params, t0)
                    on_done(True, out)
            try:
                def guarded(tctx, _run=work.run):
                    reason = guard()
                    if reason:   # разрешение изменилось, пока задача ждала очереди
                        raise CommandError("permission_denied", reason, id)
                    return _run(tctx)
                return sched.submit(spec, guarded if guard is not None else work.run, on_done=done, token=token)
            except Exception as e:
                err = CommandError("failed", f"{type(e).__name__}: {e}", id)
                self._fail(id, caller, params, err, t0)
                on_done(False, err)
                return None

    def _record(self, id, caller, params, ok, code, t0):
        self.journal.append(JournalEntry(time.time(), id, caller.kind, caller.name, _sanitize(params), ok, code,
                                         (time.perf_counter() - t0) * 1000, current_correlation()))

    # ---------------------------------------------------------- описание
    def render_markdown(self) -> str:
        """Справочник команд (docs/COMMANDS.md), генерируется ``python tools/gen_docs.py``."""
        out = ["<!-- Сгенерировано из реестра команд командой `python tools/gen_docs.py`. "
               "Не редактировать вручную. -->", "", "# Команды DKP OS", "",
               "Все действия платформы выполняются через реестр команд (ADR-0003). Вызов: "
               "`REGISTRY.execute(id, params, caller)`. Разрешения: "
               + ", ".join(f"`{k}` — {v}" for k, v in PERMISSIONS.items()) + ". Для ИИ-агентов команды "
               "фильтруются политикой (`core/permissions.py`): по умолчанию агенту не видна ни одна.", "",
               f"Всего команд: **{len(self._commands)}**.", ""]
        cats = sorted({c.category for c in self._commands.values()})
        for cat in cats:
            out += [f"## {cat}", "", "| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |",
                    "|---|---|---|---|---|---|"]
            for c in self.list(cat):
                params = ", ".join(f"`{k}`" for k in c.params.get("properties", {})) or "—"
                out.append(f"| `{c.id}` | {c.title} | {', '.join(c.context) or '—'} | "
                           f"{', '.join(sorted(c.permissions)) or '—'} | {c.shortcut or '—'} | {params} |")
            out.append("")
        return "\n".join(out)

    def describe(self, caller: Caller | None = None) -> list[dict]:
        """Описания команд (для палитры, документации и — через фильтр разрешений — для ИИ)."""
        cmds = self.list() if caller is None else [c for c in self.list() if caller.allows(c.permissions)]
        return [c.describe() for c in cmds]


REGISTRY = CommandRegistry()
"""Общий реестр приложения."""
