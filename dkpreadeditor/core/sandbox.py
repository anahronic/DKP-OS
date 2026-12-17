# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sandbox Manager — общая инфраструктура исполнения задач всех подсистем (2N, S-25 §5; контракт 6).

Не отдельные песочницы для CE, ACE, Court и агентов, а одна служба:

* **Уровни** (S-25 §5.2): ``trusted-native`` — доверенный код под контролем пользователя, изоляции нет;
  ``restricted-process`` — ограниченный процесс с явно описанными гарантиями; ``isolated`` — изолированная
  среда (Windows: AppContainer; Linux: пространства имён через bubblewrap; контейнер); ``vm`` — виртуальная
  машина.
* **Реестр бэкендов и обнаружение возможностей.** Каждый бэкенд сообщает, доступен ли он на этой
  машине и **какие гарантии реально даёт** (проверено пробным запуском, а не предположено).
* **Политика.** Профиль задачи называет требуемый уровень и обязательные гарантии. Нет бэкенда этого
  уровня со всеми обязательными гарантиями — **отказ запуска**; уровень **никогда не понижается**
  автоматически (более сильный — только если профиль это разрешил).
* **Бюджет ресурсов**: время, память, доля процессора, число процессов, объём вывода, диск, сеть, GPU.
  Запрошенное и фактически обеспеченное различаются; обязательный, но не обеспеченный предел — отказ.
* **Сеанс**: свой каталог (рабочая область, «домашний» и временный каталоги), окружение с нуля, без
  токенов и секретов; ввод — копии явно переданных файлов; результаты — контролируемый импорт (только
  обычные файлы по шаблонам, без ссылок, с пределом размера). Каталог сеанса удаляется без перехода по
  ссылкам и точкам соединения.
* **Жизненный цикл, аудит, восстановление.** Состояния ``refused``, ``running``, ``finished``, ``failed``,
  ``timeout``, ``cancelled``, ``output_limit``, ``error``; каждое решение — в журнал аудита; процессы — в общем
  реестре (``agent.stop_all``, завершение дерева, восстановление после аварии); профили AppContainer и
  каталоги сеансов, оставшиеся после аварии, убираются при следующем запуске (``recover``).

Модуль не импортирует Qt. Платформенные части — ``sandbox_win`` (AppContainer) и ``sandbox_linux``
(bubblewrap).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import platform as P
from . import redaction, safefile
from .api import ContractError

CONTRACT_VERSION = "1.1"

TRUSTED, RESTRICTED, ISOLATED, VM = "trusted-native", "restricted-process", "isolated", "vm"
LEVELS = (TRUSTED, RESTRICTED, ISOLATED, VM)
LEVEL_TITLES = {TRUSTED: "доверенный процесс (без изоляции)", RESTRICTED: "ограниченный процесс",
                ISOLATED: "изолированная среда", VM: "виртуальная машина"}

# Гарантии, которые бэкенд может давать. Проверяются тестами CT-SBX на каждой платформе, где заявлены.
GUARANTEES = {
    "time": "предел времени выполнения с завершением всего дерева процессов",
    "output": "предел объёма вывода",
    "clean_env": "окружение строится с нуля, без токенов и секретов",
    "tree_kill": "отмена завершает процесс и всех потомков",
    "memory": "предел памяти",
    "cpu": "предел доли процессора",
    "processes": "предел числа процессов",
    "disk": "предел дискового пространства",
    "fs_write_protected": "изменять файлы пользователя нельзя",
    "fs_write_confined": "запись только в каталог сеанса",
    "fs_isolation": "нет доступа к файлам пользователя (рабочие копии, Stable, домашний каталог)",
    "no_network": "сеть выключена (в том числе loopback)",
    "no_secret_store": "нет доступа к системному хранилищу секретов",
    "gpu": "доступ к GPU",
}
# обязательные гарантии уровня (профиль может добавить свои)
LEVEL_REQUIRED = {
    TRUSTED: ("time", "output", "clean_env", "tree_kill"),
    RESTRICTED: ("time", "output", "clean_env", "tree_kill", "fs_write_protected"),
    ISOLATED: ("time", "output", "clean_env", "tree_kill", "fs_write_protected", "fs_write_confined", "fs_isolation",
               "no_secret_store"),
    VM: ("time", "output", "clean_env", "tree_kill", "fs_write_protected", "fs_write_confined", "fs_isolation",
         "no_secret_store"),
}
LIMIT_GUARANTEE = {"wall_seconds": "time", "output_bytes": "output", "memory_mb": "memory", "cpu_share": "cpu",
                   "processes": "processes", "disk_mb": "disk"}

# переменные ОС, которые получает процесс песочницы (без путей пользователя, сокетов и учётных данных)
ENV_ALLOW = frozenset({"SYSTEMROOT", "SYSTEMDRIVE", "PATHEXT", "COMSPEC", "OS", "NUMBER_OF_PROCESSORS",
                       "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
                       "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ", "TERM"})
# имена, которые нельзя передать в песочницу даже явно: токены, ключи, учётные данные, сокеты агентов
FORBIDDEN_ENV = re.compile(r"(TOKEN|SECRET|PASSW|API_?KEY|CREDENTIAL|COOKIE|PRIVATE|AUTH|SESSION|SSH_|GPG_|"
                           r"^AWS_|^AZURE_|^GOOGLE_|^GCP_|^GH_|^GITHUB_|^OPENAI|^ANTHROPIC|^CLAUDE|^CODEX|"
                           r"DBUS|XDG_RUNTIME|DISPLAY|KRB5|NETRC|DOCKER_HOST)", re.I)
MAX_IMPORT_BYTES = 64 * 1024 * 1024
HISTORY = 50


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------- профиль и бюджет
@dataclass(frozen=True)
class Limits:
    """Запрошенные пределы. ``None`` — предел не нужен."""
    wall_seconds: float = 600.0
    memory_mb: int | None = 2048
    cpu_share: float | None = None
    processes: int | None = 32
    output_bytes: int = 4_000_000
    disk_mb: int | None = None
    network: bool = False
    gpu: bool = False

    def __post_init__(self):
        for name in ("wall_seconds", "output_bytes"):
            v = getattr(self, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                raise ContractError("invalid_params", f"Limits.{name} — положительное число")
        for name in ("memory_mb", "processes", "disk_mb"):
            v = getattr(self, name)
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v <= 0):
                raise ContractError("invalid_params", f"Limits.{name} — положительное целое или None")
        if self.cpu_share is not None and not (0 < self.cpu_share <= 1):
            raise ContractError("invalid_params", "Limits.cpu_share — доля от 0 до 1")

    def requested(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, False)}


@dataclass(frozen=True)
class Profile:
    """Что нужно задаче. ``level`` — требуемый уровень (не ниже); ``required`` — дополнительные
    обязательные гарантии (например, ``memory``, ``processes``); ``runtime`` — каталоги среды исполнения
    (интерпретатор, инструменты), видимые только на чтение; ``read_only`` — другие каталоги хоста на
    чтение — только по явному разрешению вызывающего; ``inputs`` — пары (файл или каталог хоста, путь в
    рабочей области), копируются до запуска; ``env`` — явные переменные (без токенов и секретов);
    ``writable`` — постоянные каталоги хоста на запись (данные модуля в отдельном процессе) — только по явному
    решению хоста, право снимается при уборке сеанса."""
    name: str
    level: str = ISOLATED
    limits: Limits = field(default_factory=Limits)
    runtime: tuple = ()
    read_only: tuple = ()
    inputs: tuple = ()
    writable: tuple = ()
    env: tuple = ()
    required: tuple = ()
    allow_stronger: bool = False

    def __post_init__(self):
        if self.level not in LEVELS:
            raise ContractError("invalid_params", f"уровень песочницы: один из {LEVELS}")
        unknown = set(self.required) - set(GUARANTEES)
        if unknown:
            raise ContractError("invalid_params", f"неизвестные гарантии: {sorted(unknown)}")
        for name, _value in self.env:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name) or FORBIDDEN_ENV.search(name):
                raise ContractError("invalid_params", f"переменную {name!r} в песочницу передать нельзя")

    def required_guarantees(self) -> set:
        req = set(LEVEL_REQUIRED[self.level]) | set(self.required)
        if not self.limits.network and self.level in (ISOLATED, VM):
            req.add("no_network")
        if self.limits.gpu:
            req.add("gpu")
        return req


# ---------------------------------------------------------------------- возможности бэкендов
@dataclass
class Capability:
    backend: str
    level: str
    platform: str
    available: bool
    reason: str = ""
    guarantees: tuple = ()
    notes: dict = field(default_factory=dict)

    def describe(self) -> dict:
        return {"backend": self.backend, "level": self.level, "platform": self.platform,
                "available": self.available, "reason": self.reason, "guarantees": list(self.guarantees),
                "notes": dict(self.notes)}


@dataclass
class Plan:
    ok: bool
    profile: Profile
    backend: "Backend | None" = None
    capability: Capability | None = None
    reason: str = ""
    requested: dict = field(default_factory=dict)
    enforced: dict = field(default_factory=dict)        # предел -> обеспечен ли он ОС


@dataclass
class Session:
    id: str
    owner: str
    title: str
    profile: str
    level: str
    backend: str
    ai: bool
    status: str = "preparing"
    created: str = field(default_factory=_now)
    started: float | None = None
    finished: float | None = None
    pid: int | None = None
    reason: str = ""
    network: str = ""
    requested: dict = field(default_factory=dict)
    enforced: dict = field(default_factory=dict)
    guarantees: tuple = ()
    exit_code: int | None = None
    memory_peak_mb: float | None = None
    dir: str = ""
    container: str = ""
    log: list = field(default_factory=list)

    def note(self, text: str):
        self.log.append(f"{time.strftime('%H:%M:%S')} {text}")

    def describe(self) -> dict:
        d = {k: getattr(self, k) for k in ("id", "owner", "title", "profile", "level", "backend", "ai", "status",
                                           "created", "pid", "reason", "network", "requested", "enforced",
                                           "exit_code", "memory_peak_mb", "container")}
        d["guarantees"] = list(self.guarantees)
        d["seconds"] = round((self.finished or time.monotonic()) - self.started, 2) if self.started else 0.0
        d["log"] = list(self.log[-50:])
        return d


@dataclass
class SandboxResult:
    session: str
    status: str
    level: str = ""
    backend: str = ""
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    seconds: float = 0.0
    reason: str = ""
    requested: dict = field(default_factory=dict)
    enforced: dict = field(default_factory=dict)
    guarantees: tuple = ()
    imported: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "finished" and self.exit_code == 0


@dataclass
class _Live:
    """Запущенный (или не запустившийся) сеанс между ``_open`` и ``_close``."""
    session: Session
    plan: Plan
    profile: Profile
    dirs: dict
    cancel: threading.Event
    proc: object = None
    entry: object = None
    status: str = ""
    reason: str = ""


# ---------------------------------------------------------------------- бэкенды
class Backend:
    """Бэкенд одного уровня. ``discover`` — честная проверка на этой машине; ``prepare``/``launch``/
    ``cleanup`` — подготовка сеанса, запуск, уборка. ``launch`` возвращает объект процесса с методами
    ``poll``, ``alive_tree``, ``kill_tree``, ``finish``, ``close`` и полями ``pid``, ``out``, ``err``,
    ``truncated``."""
    name = "none"
    level = TRUSTED
    platforms: tuple = ()

    def discover(self) -> Capability:
        return Capability(self.name, self.level, P.os_name(), False, "не реализован")

    def prepare(self, session: Session, profile: Profile, dirs: dict) -> None:
        pass

    def launch(self, session: Session, profile: Profile, argv: list, env: dict, dirs: dict):
        raise NotImplementedError

    def cleanup(self, session: Session, profile: Profile, dirs: dict) -> None:
        pass

    def runtime_path_env(self, profile: Profile) -> list:
        return []


STDERR_TAIL = 65536     # длительный сеанс (канал): хранится только хвост stderr


class PipeProcess:
    """Процесс ``ManagedProcess`` с ограниченным чтением вывода (общий для бэкендов на ``subprocess``).
    С ``channel`` (длительный сеанс): stdout целиком уходит в ``channel.feed`` (пустой кусок — конец потока),
    от stderr хранится хвост, ``write``/``close_stdin`` — запись в stdin процесса."""

    def __init__(self, managed, output_limit: int, channel=None):
        self.managed = managed
        self.pid = managed.pid
        self.output_limit = output_limit
        self.out, self.err = bytearray(), bytearray()
        self.truncated = False
        self.channel = channel
        self._lock = threading.Lock()
        self._threads = []
        for stream, buf in ((managed.popen.stdout, self.out), (managed.popen.stderr, self.err)):
            t = threading.Thread(target=self._pump, args=(stream, buf), daemon=True)
            t.start()
            self._threads.append(t)

    def _pump(self, stream, buf):
        sink = self.channel.feed if self.channel is not None and buf is self.out else None
        try:
            while True:
                chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
                if not chunk:
                    return
                if sink is not None:
                    sink(chunk)
                    continue
                with self._lock:
                    if self.channel is not None:
                        buf.extend(chunk)
                        del buf[:-STDERR_TAIL]
                        continue
                    room = self.output_limit - len(self.out) - len(self.err)
                    if room <= 0:
                        self.truncated = True
                        continue
                    if len(chunk) > room:
                        self.truncated = True
                    buf.extend(chunk[:room])
        except (OSError, ValueError):
            return
        finally:
            if sink is not None:
                sink(b"")

    def write(self, data: bytes):
        stdin = self.managed.popen.stdin
        if stdin is None:
            raise OSError("у процесса нет канала ввода")
        stdin.write(data)
        stdin.flush()

    def close_stdin(self):
        stdin = self.managed.popen.stdin
        if stdin is not None:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass

    def poll(self):
        return self.managed.popen.poll()

    def alive_tree(self) -> bool:
        return self.managed.alive_tree()

    def kill_tree(self):
        self.managed.kill_tree(grace=0.5)

    def finish(self, timeout: float = 5.0):
        for t in self._threads:
            t.join(timeout)

    def close(self):
        self.close_stdin()
        for s in (self.managed.popen.stdout, self.managed.popen.stderr):
            try:
                s.close()
            except Exception:
                pass
        self.managed.close()


def _stdin(channel):
    """stdin запуска: канал длительного сеанса или пустой ввод."""
    return subprocess.PIPE if channel is not None else subprocess.DEVNULL


class TrustedNativeBackend(Backend):
    """Доверенный код под контролем пользователя: отдельный процесс в объекте задания (Windows) или
    группе процессов (POSIX), пределы ресурсов, окружение с нуля. **Изоляции файлов и сети нет.**"""
    name = "native"
    level = TRUSTED
    platforms = ("windows", "linux", "macos")

    def discover(self):
        g = ["time", "output", "clean_env", "tree_kill", "memory", "gpu"]
        if P.os_name() == "windows":
            g += ["cpu", "processes"]
        notes = {"files": "доступ ко всем файлам пользователя", "network": "сеть хоста"}
        if P.os_name() != "windows":
            notes["memory"] = "RLIMIT_AS каждого процесса"
        return Capability(self.name, self.level, P.os_name(), True, "", tuple(g), notes)

    def launch(self, session, profile, argv, env, dirs):
        from .processes import ManagedProcess
        from .tasks import Budget
        lim = profile.limits
        budget = Budget(memory_mb=lim.memory_mb, cpu_share=lim.cpu_share)
        channel = dirs.get("_channel")
        managed = ManagedProcess.start(argv, cwd=dirs["work"], env=env, stdin=_stdin(channel),
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, budget=budget,
                                       owner=session.owner, title=f"sandbox {session.id}", ai=session.ai,
                                       processes=lim.processes, registry=dirs.get("_registry"), stop=dirs.get("_cancel"))
        return PipeProcess(managed, lim.output_bytes, channel)


class AppContainerBackend(Backend):
    """Windows: AppContainer (``sandbox_win``). Гарантии подтверждаются пробным запуском при обнаружении."""
    name = "appcontainer"
    level = ISOLATED
    platforms = ("windows",)

    def __init__(self):
        self._probe: Capability | None = None

    def discover(self):
        if self._probe is not None:
            return self._probe
        if P.os_name() != "windows":
            self._probe = Capability(self.name, self.level, P.os_name(), False, "только Windows")
            return self._probe
        try:
            from . import sandbox_probe
            self._probe = sandbox_probe.probe_appcontainer(self)
        except Exception as e:      # noqa: BLE001 — недоступно, с причиной
            self._probe = Capability(self.name, self.level, "windows", False, f"проверка не удалась: {e}")
        return self._probe

    def prepare(self, session, profile, dirs):
        from . import sandbox_compat
        from . import sandbox_win as W
        for root in profile.runtime:
            if not W.runtime_grant(str(root)):
                raise ContractError("failed", f"не удалось разрешить чтение среды исполнения {root}")
        if dirs.get("_state"):
            # совместимость Python (NUL, каталоги 0o700) — без снижения изоляции; каталог только на чтение
            compat = sandbox_compat.ensure_shim(dirs["_state"])
            if not (W.runtime_grant(compat) and W.runtime_grant_file(os.path.join(compat, "sitecustomize.py"))):
                raise ContractError("failed", "не удалось открыть каталог совместимости для песочницы")
            dirs["_compat"] = compat
        ac = W.AppContainer()
        session.container = ac.name
        dirs["_container"] = ac
        if not W.acl_grant(dirs["root"], ac.sid_string, "F"):
            raise ContractError("failed", "не удалось выдать сеансу доступ к его каталогу")
        dirs["_granted"] = []
        for path in profile.read_only:
            if not W.acl_grant(str(path), ac.sid_string, "RX"):
                # системный каталог (Common Files\VST3 и т. п.): права меняет только администратор, но он уже
                # открыт на чтение каждому AppContainer — выдавать нечего; иначе — отказ
                if W.readable_by_all_app_packages(str(path)):
                    continue
                raise ContractError("failed", f"не удалось открыть на чтение {path}")
            dirs["_granted"].append(str(path))
        for path in profile.writable:
            # постоянный каталог модуля: право SID этого контейнера снимается при уборке сеанса
            if not W.acl_grant(str(path), ac.sid_string, "F"):
                raise ContractError("failed", f"не удалось открыть на запись {path}")
            dirs["_granted"].append(str(path))

    def launch(self, session, profile, argv, env, dirs):
        from . import sandbox_compat
        from . import sandbox_win as W
        lim = profile.limits
        if dirs.get("_compat"):
            env = sandbox_compat.apply(env, dirs["_compat"], dirs["tmp"])
        return W.spawn(argv, cwd=dirs["work"], env=env, container=dirs["_container"], memory_mb=lim.memory_mb,
                       cpu_share=lim.cpu_share, processes=lim.processes, output_limit=lim.output_bytes,
                       channel=dirs.get("_channel"))

    def cleanup(self, session, profile, dirs):
        from . import sandbox_win as W
        ac = dirs.pop("_container", None)
        if ac is None:
            return
        for path in dirs.pop("_granted", []):
            W.acl_revoke(path, ac.sid_string)
        ac.delete()


class BubblewrapBackend(Backend):
    """Linux: пространства имён пользователя, PID, IPC, UTS, сети через bubblewrap (``sandbox_linux``)."""
    name = "bubblewrap"
    level = ISOLATED
    platforms = ("linux",)

    def __init__(self):
        self._probe: Capability | None = None

    def discover(self):
        if self._probe is None:
            from . import sandbox_linux as L
            self._probe = L.probe(self)
        return self._probe

    def launch(self, session, profile, argv, env, dirs):
        from . import sandbox_linux as L
        from .processes import ManagedProcess
        from .tasks import Budget
        lim = profile.limits
        channel = dirs.get("_channel")
        cmd = L.bwrap_argv(argv, dirs=dirs, runtime=profile.runtime, read_only=profile.read_only,
                           network=lim.network, writable=profile.writable)
        managed = ManagedProcess.start(cmd, cwd=dirs["work"], env=env, stdin=_stdin(channel),
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       budget=Budget(memory_mb=lim.memory_mb), owner=session.owner,
                                       title=f"sandbox {session.id}", ai=session.ai,
                                       registry=dirs.get("_registry"), stop=dirs.get("_cancel"))
        return PipeProcess(managed, lim.output_bytes, channel)


class WinRestrictedBackend(Backend):
    """Windows, restricted-process: ограниченный токен без привилегий и с низким уровнем целостности
    (``sandbox_win.restricted_low_token``) в объекте задания. Изменять файлы пользователя нельзя (они
    обычного уровня), писать можно только в помеченный низким уровнем каталог сеанса. **Чтение файлов
    пользователя и сеть не ограничиваются** — эти гарантии не заявляются."""
    name = "restricted-token"
    level = RESTRICTED
    platforms = ("windows",)

    def __init__(self):
        self._probe: Capability | None = None

    def discover(self):
        if self._probe is None:
            if P.os_name() != "windows":
                self._probe = Capability(self.name, self.level, P.os_name(), False, "только Windows")
            else:
                try:
                    from . import sandbox_probe
                    self._probe = sandbox_probe.probe_restricted_win(self)
                except Exception as e:      # noqa: BLE001
                    self._probe = Capability(self.name, self.level, "windows", False, f"проверка не удалась: {e}")
        return self._probe

    def prepare(self, session, profile, dirs):
        from . import sandbox_win as W
        if profile.writable:
            # пометка низким уровнем целостности осталась бы на каталоге хоста и после сеанса
            raise ContractError("unavailable", "постоянные каталоги на запись на этом уровне не выдаются")
        if not W.prepare_restricted_dir(dirs["root"]):
            raise ContractError("failed", "не удалось пометить каталог сеанса низким уровнем целостности")
        dirs["_token"] = W.restricted_low_token()

    def launch(self, session, profile, argv, env, dirs):
        from . import sandbox_win as W
        lim = profile.limits
        return W.spawn(argv, cwd=dirs["work"], env=env, container=None, token=dirs["_token"],
                       memory_mb=lim.memory_mb, cpu_share=lim.cpu_share, processes=lim.processes,
                       output_limit=lim.output_bytes, channel=dirs.get("_channel"))

    def cleanup(self, session, profile, dirs):
        from . import sandbox_win as W
        W.close_handle(dirs.pop("_token", None))


class LandlockBackend(Backend):
    """Linux, restricted-process: Landlock — запись только в каталоги сеанса и /dev, ``no_new_privs``,
    пределы ``RLIMIT``. **Чтение файлов пользователя и сеть не ограничиваются** — не заявляются."""
    name = "landlock"
    level = RESTRICTED
    platforms = ("linux",)

    def __init__(self):
        self._probe: Capability | None = None

    def discover(self):
        if self._probe is None:
            from . import sandbox_linux as L
            self._probe = L.probe_landlock(self)
        return self._probe

    def launch(self, session, profile, argv, env, dirs):
        from . import sandbox_linux as L
        from .processes import ManagedProcess
        from .tasks import Budget
        lim = profile.limits
        abi = int(self.discover().notes.get("landlock_abi") or L.landlock_abi())
        channel = dirs.get("_channel")
        writable = [dirs["work"], dirs["home"], dirs["tmp"]] + [str(w) for w in profile.writable]
        managed = ManagedProcess.start(argv, cwd=dirs["work"], env=env, stdin=_stdin(channel),
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       budget=Budget(memory_mb=lim.memory_mb), owner=session.owner,
                                       title=f"sandbox {session.id}", ai=session.ai, registry=dirs.get("_registry"),
                                       preexec=L.landlock_preexec(writable, abi), stop=dirs.get("_cancel"))
        return PipeProcess(managed, lim.output_bytes, channel)


class UnavailableBackend(Backend):
    """Уровень, для которого на этой платформе нет реализации: честно «недоступно» с причиной."""

    def __init__(self, name, level, reason):
        self.name, self.level, self._reason = name, level, reason

    def discover(self):
        return Capability(self.name, self.level, P.os_name(), False, self._reason)


def default_backends() -> list[Backend]:
    from . import sandbox_vm
    return [TrustedNativeBackend(),
            WinRestrictedBackend(), LandlockBackend(),
            AppContainerBackend(), BubblewrapBackend(),
            *sandbox_vm.backends()]


# ---------------------------------------------------------------------- служба
class SandboxManager:
    def __init__(self, data_dir, audit=None, registry=None, backends: list | None = None):
        self.dir = Path(data_dir)
        self.audit = audit
        self.registry = registry
        self.backends = backends if backends is not None else default_backends()
        self._caps: dict[str, Capability] | None = None
        self._lock = threading.RLock()
        self._active: dict[str, tuple] = {}            # id -> (Session, process, cancel Event)
        self._history: list[Session] = []
        self.listeners: list = []                      # обратные вызовы fn(session_dict) — панель песочниц

    # ------------------------------------------------------------------ возможности
    def capabilities(self, refresh: bool = False) -> list[Capability]:
        with self._lock:
            if self._caps is None or refresh:
                caps = {}
                for b in self.backends:
                    try:
                        caps[b.name] = b.discover()
                    except Exception as e:      # noqa: BLE001
                        caps[b.name] = Capability(b.name, b.level, P.os_name(), False, f"ошибка обнаружения: {e}")
                self._caps = caps
            return list(self._caps.values())

    def levels(self) -> dict:
        """Уровень -> доступен ли хотя бы одним бэкендом (и каким)."""
        out = {lv: [] for lv in LEVELS}
        for c in self.capabilities():
            if c.available:
                out[c.level].append(c.backend)
        return out

    def plan(self, profile: Profile) -> Plan:
        need = profile.required_guarantees()
        allowed_levels = LEVELS[LEVELS.index(profile.level):] if profile.allow_stronger else (profile.level,)
        reasons = []
        caps = {c.backend: c for c in self.capabilities()}
        for lv in allowed_levels:
            for b in self.backends:
                if b.level != lv:
                    continue
                c = caps.get(b.name)
                if c is None or not c.available:
                    reasons.append(f"{b.name}: {c.reason if c else 'нет сведений'}")
                    continue
                missing = need - set(c.guarantees)
                if missing:
                    reasons.append(f"{b.name}: не обеспечивает {', '.join(sorted(missing))}")
                    continue
                requested = profile.limits.requested()
                enforced = {k: (LIMIT_GUARANTEE.get(k) in c.guarantees if k in LIMIT_GUARANTEE else
                                ("no_network" not in c.guarantees) if k == "network" else
                                ("gpu" in c.guarantees) if k == "gpu" else True)
                            for k in requested}
                if not profile.limits.network:
                    enforced["network_blocked"] = "no_network" in c.guarantees
                return Plan(True, profile, b, c, "", requested, enforced)
        why = f"уровень «{profile.level}» недоступен с требуемыми гарантиями; понижение уровня запрещено"
        return Plan(False, profile, None, None, why + (": " + "; ".join(reasons) if reasons else ""),
                    profile.limits.requested(), {})

    # ------------------------------------------------------------------ окружение
    def build_env(self, profile: Profile, backend: Backend, dirs: dict) -> dict:
        env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOW}
        if P.os_name() == "windows":
            sysroot = env.get("SYSTEMROOT") or os.environ.get("SYSTEMROOT", r"C:\Windows")
            env["SYSTEMROOT"] = sysroot
            paths = [str(Path(r)) for r in profile.runtime] + [str(Path(r) / "Scripts") for r in profile.runtime]
            paths += [os.path.join(sysroot, "System32"), sysroot]
            env["PATH"] = os.pathsep.join(paths)
        else:
            bins = [str(Path(r) / "bin") for r in profile.runtime]
            env["PATH"] = os.pathsep.join(bins + ["/usr/local/bin", "/usr/bin", "/bin"])
        for var in P.HOME_ENV_VARS:
            env[var] = dirs["tmp"] if var in ("TEMP", "TMP", "TMPDIR") else dirs["home"]
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.setdefault("PYTHONUTF8", "1")
        for name, value in profile.env:
            env[name] = str(value)
        return env

    # ------------------------------------------------------------------ запуск
    def run(self, profile: Profile, argv: list, *, owner: str, title: str = "", token=None, ai: bool = False,
            outputs: tuple = (), output_dest=None, keep: bool = False) -> SandboxResult:
        """Выполнить ``argv`` в песочнице по ``profile`` (синхронно; длительные задачи — через планировщик).
        Отказ (нет уровня или гарантий) — ``SandboxResult(status="refused")`` без запуска."""
        if not argv:
            raise ContractError("invalid_params", "пустая команда")
        live = self._open(profile, argv, owner=owner, title=title, ai=ai)
        if isinstance(live, SandboxResult):
            return live
        s, plan, proc, dirs = live.session, live.plan, live.proc, live.dirs
        backend, cap = plan.backend, plan.capability
        result = SandboxResult(s.id, "error", backend.level, backend.name, requested=plan.requested,
                               enforced=plan.enforced, guarantees=tuple(cap.guarantees))
        status, reason = live.status or "error", live.reason
        try:
            if proc is not None and not live.status:
                status, reason = self._wait(s, proc, profile, live.cancel, token)
                proc.finish()
                code = proc.poll()
                s.exit_code = code
                if status == "exited":
                    status = "finished" if code == 0 else "failed"
                    if proc.truncated:
                        status = "output_limit"
                result.exit_code = code
                result.stdout = redaction.scrub(bytes(proc.out).decode("utf-8", "replace"))   # секреты скрыты
                result.stderr = redaction.scrub(bytes(proc.err).decode("utf-8", "replace"))
                result.truncated = proc.truncated
                if status in ("finished", "failed") and outputs and output_dest is not None:
                    result.imported = self._import(dirs["work"], outputs, output_dest)
        except ContractError as e:
            status, reason = "error", e.message or e.code
        except Exception as e:      # noqa: BLE001 — сеанс завершается с причиной, не роняя DKP OS
            status, reason = "error", f"{type(e).__name__}: {e}"
        finally:
            self._close(live, status, reason, keep=keep)
        result.status, result.reason = status, reason
        result.seconds = round((s.finished or 0) - (s.started or s.finished or 0), 3) if s.started else 0.0
        return result

    def start_service(self, profile: Profile, argv: list, *, owner: str, title: str = "", ai: bool = False,
                      on_event=None, on_request=None, on_exit=None, max_frame: int | None = None):
        """Длительный сеанс с каналом ``dkp-module-rpc/1`` через stdin/stdout (``sandbox_service``): процесс
        живёт до ``ServiceSession.stop`` или предела ``limits.wall_seconds``. Отказ песочницы — ``unavailable``
        с причиной (понижения уровня нет); сбой запуска — ``failed``."""
        from .sandbox_service import Channel, ServiceSession
        if not argv:
            raise ContractError("invalid_params", "пустая команда")
        channel = Channel(max_frame or profile.limits.output_bytes)
        live = self._open(profile, argv, owner=owner, title=title, ai=ai, channel=channel)
        if isinstance(live, SandboxResult):
            raise ContractError("unavailable", live.reason)
        if live.status:
            self._close(live, live.status, live.reason)
            raise ContractError("failed", f"служба не запущена: {live.reason}")
        return ServiceSession(self, live, channel, on_event=on_event, on_request=on_request,
                              on_exit=on_exit)._start()

    def _open(self, profile: Profile, argv: list, *, owner: str, title: str, ai: bool, channel=None):
        """Подготовить и запустить сеанс. Отказ — ``SandboxResult(status="refused")``; иначе ``_Live`` (при
        сбое подготовки или запуска — с ``status="error"`` и причиной; уборку выполняет ``_close``)."""
        plan = self.plan(profile)
        sid = uuid.uuid4().hex[:12]
        if not plan.ok:
            s = Session(sid, owner, title, profile.name, profile.level, "", ai, status="refused", reason=plan.reason,
                        requested=plan.requested)
            s.note("отказ: " + plan.reason)
            self._remember(s)
            self._audit(owner, "sandbox.refuse", sid, "deny", level=profile.level, profile=profile.name,
                        reason=plan.reason[:400])
            return SandboxResult(sid, "refused", profile.level, "", reason=plan.reason, requested=plan.requested)
        backend, cap = plan.backend, plan.capability
        s = Session(sid, owner, title, profile.name, backend.level, backend.name, ai, requested=plan.requested,
                    enforced=plan.enforced, guarantees=tuple(cap.guarantees),
                    network="выключена" if "no_network" in cap.guarantees else "сеть хоста")
        dirs = self._make_dirs(s)
        dirs["_registry"] = self.registry
        dirs["_state"] = str(self.dir)
        if channel is not None:
            dirs["_channel"] = channel
        live = _Live(s, plan, profile, dirs, threading.Event())
        # DKP-BUG-018: процесс попадает в реестр уже с остановкой сеанса — «Остановить всё» в момент запуска
        # отменяет сеанс («cancelled»), а не убивает процесс в обход него («failed»)
        dirs["_cancel"] = live.cancel.set
        try:
            self._copy_inputs(profile, dirs)
            backend.prepare(s, profile, dirs)
            self._ledger_add(s)
            env = self.build_env(profile, backend, dirs)
            s.note(f"запуск: уровень {backend.level}, бэкенд {backend.name}" + (", служба" if channel else ""))
            self._audit(owner, "sandbox.run", sid, "allow", level=backend.level, backend=backend.name,
                        profile=profile.name, title=title[:200], service=channel is not None,
                        writable=len(profile.writable))
            live.proc = backend.launch(s, profile, list(map(str, argv)), env, dirs)
            s.pid, s.status, s.started = live.proc.pid, "running", time.monotonic()
            live.entry = self._register(s, live.proc, live.cancel)
            with self._lock:
                self._active[sid] = (s, live.proc, live.cancel)
            self._notify(s)
        except ContractError as e:
            live.status, live.reason = "error", e.message or e.code
        except Exception as e:      # noqa: BLE001 — сеанс завершается с причиной, не роняя DKP OS
            live.status, live.reason = "error", f"{type(e).__name__}: {e}"
        return live

    def _close(self, live: "_Live", status: str, reason: str, keep: bool = False):
        """Завершить сеанс: дерево процессов, учёт в реестре, уборка бэкенда (права снимаются), каталоги,
        журнал сеансов, аудит."""
        s, proc, dirs, backend = live.session, live.proc, live.dirs, live.plan.backend
        peak = None
        if proc is not None:
            try:
                if proc.alive_tree():
                    proc.kill_tree()
            except Exception:
                pass
            job = getattr(proc, "job", None) or getattr(getattr(getattr(proc, "managed", None), "entry", None),
                                                        "job", None)
            if job:
                b = P.win_job_memory_peak(job)
                peak = round(b / 1048576, 1) if b else None
            try:
                proc.close()          # ManagedProcess сам снимается с учёта в реестре
            except Exception:
                pass
            if live.entry is not None and getattr(proc, "registry_owned", False):
                self.registry.forget(live.entry.id)      # объект задания закрывает реестр
        try:
            backend.cleanup(s, live.profile, dirs)
        except Exception as e:      # noqa: BLE001
            s.note(f"уборка: {e}")
        if not keep:
            self._remove_dirs(dirs)
        self._ledger_remove(s)
        with self._lock:
            self._active.pop(s.id, None)
        s.status, s.reason, s.finished, s.memory_peak_mb = status, reason, time.monotonic(), peak
        s.note(f"итог: {status}" + (f" ({reason})" if reason else ""))
        self._remember(s)
        self._notify(s)
        self._audit(s.owner, "sandbox.finish", s.id, "done" if status == "finished" else "failed", status=status,
                    exit_code=s.exit_code, level=backend.level, backend=backend.name, reason=reason[:400])

    def _wait(self, s, proc, profile, cancel, token):
        deadline = time.monotonic() + profile.limits.wall_seconds
        while proc.alive_tree():
            if cancel.is_set() or (token is not None and token.cancelled):
                proc.kill_tree()
                return "cancelled", "остановлено"
            if time.monotonic() >= deadline:
                proc.kill_tree()
                return "timeout", f"превышен предел времени {profile.limits.wall_seconds} с"
            if proc.truncated:
                proc.kill_tree()
                return "output_limit", f"превышен предел вывода {profile.limits.output_bytes} байт"
            time.sleep(0.03)
        if cancel.is_set() or (token is not None and token.cancelled):
            return "cancelled", "остановлено"   # остановка извне успела завершить процесс раньше проверки
        return "exited", ""

    # ------------------------------------------------------------------ каталоги, ввод, результаты
    def _make_dirs(self, s: Session) -> dict:
        root = self.dir / "sessions" / s.id
        dirs = {"root": str(root)}
        for name in ("work", "home", "tmp"):
            p = root / name
            p.mkdir(parents=True, exist_ok=True)
            dirs[name] = str(p)
        s.dir = str(root)
        return dirs

    def _remove_dirs(self, dirs: dict):
        root = dirs.get("root")
        if root and os.path.isdir(root):
            safefile.remove_links_inside(root)      # не переходить по ссылкам и точкам соединения из песочницы
            shutil.rmtree(root, ignore_errors=True)

    def _copy_inputs(self, profile: Profile, dirs: dict):
        work = Path(dirs["work"]).resolve()
        for src, rel in profile.inputs:
            dst = (work / rel).resolve()
            if work != dst and work not in dst.parents:
                raise ContractError("invalid_params", f"ввод вне рабочей области: {rel!r}")
            src = Path(src)
            if safefile.is_link(src):
                raise ContractError("invalid_params", f"ввод — ссылка: {src}")
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns(".git", "__pycache__"))
                safefile.remove_links_inside(dst)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)

    def _import(self, work: str, patterns: tuple, dest) -> list:
        """Контролируемый импорт результатов: только обычные файлы рабочей области по шаблонам, без ссылок,
        не за её пределами, суммарно не больше ``MAX_IMPORT_BYTES``; существующие файлы не перезаписываются."""
        work_p, dest_p = Path(work).resolve(), Path(dest)
        dest_p.mkdir(parents=True, exist_ok=True)
        total, out = 0, []
        for root, dirnames, files in os.walk(work_p, followlinks=False):
            dirnames[:] = [d for d in dirnames if not safefile.is_link(Path(root) / d)]
            for f in files:
                p = Path(root) / f
                rel = p.relative_to(work_p).as_posix()
                if not any(fnmatch.fnmatch(rel, pat) for pat in patterns):
                    continue
                if safefile.is_link(p) or not p.is_file():
                    continue
                real = p.resolve()
                if work_p not in real.parents:
                    continue
                size = real.stat().st_size
                if total + size > MAX_IMPORT_BYTES:
                    raise ContractError("failed", "результаты больше допустимого объёма импорта")
                total += size
                target = dest_p / rel
                if target.exists() or safefile.is_link(target):
                    continue                      # существующие файлы получателя не перезаписываются
                target.parent.mkdir(parents=True, exist_ok=True)
                safefile.write_bytes(target, real.read_bytes(), overwrite=False)
                out.append(rel)
        return out

    # ------------------------------------------------------------------ учёт, остановка, восстановление
    def _register(self, s: Session, proc, cancel):
        if self.registry is None:
            return None
        from .processes import ProcEntry
        if hasattr(proc, "managed"):               # ManagedProcess уже в общем реестре процессов
            proc.managed.entry.stop = cancel.set
            return proc.managed.entry
        # процесс sandbox_win: объект задания переходит к реестру (agent.stop_all, восстановление)
        entry = self.registry._add(ProcEntry(0, proc.pid, s.owner, f"sandbox {s.id}", s.ai, "managed",
                                             start_time=P.process_start_time(proc.pid), job=proc.job,
                                             stop=cancel.set))
        proc.own_job = False
        proc.registry_owned = True
        return entry

    def active(self) -> list[dict]:
        with self._lock:
            return [s.describe() for s, _p, _c in self._active.values()]

    def history(self) -> list[dict]:
        with self._lock:
            return [s.describe() for s in reversed(self._history)]

    def stop(self, session_id: str) -> bool:
        with self._lock:
            item = self._active.get(session_id)
        if item is None:
            return False
        item[2].set()
        try:
            item[1].kill_tree()
        except Exception:
            pass
        return True

    def stop_all(self, reason: str = "", ai_only: bool = False) -> list[str]:
        with self._lock:
            items = list(self._active.items())
        stopped = []
        for sid, (s, _p, _c) in items:
            if ai_only and not s.ai:
                continue
            if self.stop(sid):
                stopped.append(sid)
        return stopped

    def _remember(self, s: Session):
        with self._lock:
            self._history.append(s)
            del self._history[:-HISTORY]

    def _notify(self, s: Session):
        for fn in list(self.listeners):
            try:
                fn(s.describe())
            except Exception:
                pass

    def _audit(self, actor, op, sid, decision, **meta):
        if self.audit is None:
            return
        try:
            self.audit.record(actor, op, f"sandbox:{sid}", decision, **meta)
        except Exception:
            if decision == "allow":       # без записи в аудит запуск не разрешается (fail-closed)
                raise ContractError("unavailable", "журнал аудита недоступен — запуск в песочнице отклонён")

    @property
    def ledger_path(self) -> Path:
        return self.dir / "sessions.json"

    def _ledger(self) -> dict:
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _ledger_add(self, s: Session):
        with self._lock:
            data = self._ledger()
            data[s.id] = {"dir": s.dir, "container": s.container, "backend": s.backend, "created": s.created}
            self.dir.mkdir(parents=True, exist_ok=True)
            safefile.write_text(self.ledger_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n", newline="\n")

    def _ledger_remove(self, s: Session):
        with self._lock:
            data = self._ledger()
            if data.pop(s.id, None) is not None:
                safefile.write_text(self.ledger_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                                    newline="\n")

    def recover(self) -> list[str]:
        """После аварийного завершения: удалить профили AppContainer и каталоги сеансов, оставшиеся от
        прошлого запуска (процессы завершает ``ProcessRegistry.recover``)."""
        cleaned = []
        with self._lock:
            data = self._ledger()
            active = set(self._active)
        for sid, rec in data.items():
            if sid in active:
                continue
            if rec.get("container") and P.os_name() == "windows":
                from . import sandbox_win as W
                W.delete_profile(rec["container"])
            self._remove_dirs({"root": rec.get("dir", "")})
            cleaned.append(sid)
        sessions = self.dir / "sessions"
        if sessions.is_dir():
            for child in sessions.iterdir():
                if child.name not in active:
                    self._remove_dirs({"root": str(child)})
        with self._lock:
            if cleaned:
                safefile.write_text(self.ledger_path, "{}\n", newline="\n")
        return cleaned


def python_runtime() -> tuple:
    """Каталоги среды исполнения текущего Python (база и виртуальное окружение) — для ``Profile.runtime``."""
    roots = [sys.base_prefix]
    if sys.prefix != sys.base_prefix:
        roots.append(sys.prefix)
    return tuple(os.path.normpath(r) for r in roots)


def python_executable() -> str:
    """Интерпретатор для запуска в песочнице: тот же, что у DKP OS."""
    return sys.executable


# ---------------------------------------------------------------------- порт модуля (HostServices.sandbox)
class ScopedSandbox:
    """Порт песочницы подключаемого модуля (контракт 6): запуск только от имени модуля, только на уровне не
    ниже одобренного пользователем (право ``sandbox.run:<уровень>``); ввод — только из каталогов модуля
    (его пространство данных и выданные рабочие области); дополнительные каталоги хоста на чтение модулю
    не выдаются. При отключении модуля его сеансы останавливаются."""

    def __init__(self, manager: SandboxManager, principal: str, *, min_level: str = ISOLATED,
                 allowed_roots: tuple = (), ai: bool = False, code_roots: tuple = ()):
        if min_level not in LEVELS:
            raise ContractError("invalid_params", f"уровень песочницы: один из {LEVELS}")
        self.manager, self.principal, self.min_level = manager, principal, min_level
        self.allowed_roots = tuple(Path(r).resolve() for r in allowed_roots)
        # каталоги среды исполнения (только чтение): среда Python DKP OS и собственный код встроенного модуля
        self.runtime_roots = (tuple(Path(r).resolve() for r in python_runtime())
                              + tuple(Path(r).resolve() for r in code_roots))
        self.ai = ai
        self.closed = False

    def _alive(self):
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")

    def levels(self) -> dict:
        self._alive()
        return self.manager.levels()

    def plan(self, profile: Profile) -> Plan:
        self._alive()
        return self.manager.plan(profile)

    def _check(self, profile: Profile):
        if LEVELS.index(profile.level) < LEVELS.index(self.min_level):
            raise ContractError("permission_denied", f"модулю разрешён уровень не ниже «{self.min_level}»")
        if profile.read_only or profile.writable:
            raise ContractError("permission_denied", "каталоги хоста модулю не выдаются")
        for rt in profile.runtime:          # иначе «среда исполнения» открывала бы любые каталоги хоста на чтение
            p = Path(rt).resolve()
            if not any(p == r or r in p.parents for r in self.runtime_roots):
                raise ContractError("permission_denied", f"каталог среды исполнения вне разрешённых: {rt}")
        for src, _rel in profile.inputs:
            p = Path(src).resolve()
            if not any(p == r or r in p.parents for r in self.allowed_roots):
                raise ContractError("permission_denied", f"ввод вне каталогов модуля: {src}")

    def run(self, profile: Profile, argv: list, *, title: str = "", token=None, outputs: tuple = (),
            output_dest=None) -> SandboxResult:
        self._alive()
        self._check(profile)
        if output_dest is not None:
            d = Path(output_dest).resolve()
            if not any(d == r or r in d.parents for r in self.allowed_roots):
                raise ContractError("permission_denied", "результаты — только в каталоги модуля")
        return self.manager.run(profile, argv, owner=self.principal, title=title, token=token, ai=self.ai,
                                outputs=outputs, output_dest=output_dest)

    def close(self):
        if self.closed:
            return
        self.closed = True
        for s in self.manager.active():
            if s["owner"] == self.principal:
                self.manager.stop(s["id"])
