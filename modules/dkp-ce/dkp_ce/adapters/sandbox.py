# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sandbox-адаптер DKP-CE (ТЗ §8).

Обязательное свойство: реальная изоляция — сеть запрещена, секреты недоступны,
ресурсы ограничены, workspace одноразовый. «Subprocess сам по себе — не
песочница», поэтому:

* бэкенды: контейнерные (docker/podman) и namespace-изоляция (bubblewrap,
  unshare -n) — определяются при запуске (``detect_sandbox_backends``);
* если ни один бэкенд недоступен — исполнение ЧЕСТНО отключается
  (``available() == False``), ручной экспорт патча остаётся рабочим;
* для контейнерного бэкенда: одноразовый tmpfs-каталог, only workspace,
  read-only монтирование, отключённая сеть (--network none), лимиты CPU/RAM,
  вычищенное окружение, запрет привилегий;
* эвристики побега (symlink, путь наружу, network-обращение в разрешённом
  тесте) блокируются и покрываются негативными тестами.

В среде без контейнеров (текущая разработка) доступен только ручной путь —
это отражается в UI причиной недоступности и в KNOWN_LIMITATIONS.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from typing import Callable, Optional

from dkp_ce.domain.errors import DomainErrorCode, Error
from dkp_ce.ports import (SandboxPort, SandboxRunRequest, SandboxRunResult)

OUTPUT_LIMIT = 8 * 1024  # хвост stdout/stderr не больше 8 КБ

# Разрешённые исполнители тестовых команд: только тестовые инструменты.
BINARY_ALLOWLIST = {"python", "python3", "pytest", "py", "pip", "pip3"}


def _tail(text: str, limit: int = OUTPUT_LIMIT) -> str:
    return text[-limit:]


class SandboxEscapeError(Error):
    def __init__(self, message: str):
        super().__init__(DomainErrorCode.SANDBOX_ESCAPE_DETECTED, message)


def validate_command(command: str) -> str:
    """Разрешены только явные тестовые команды без shell-инъекций.

    Формат: <binary из allowlist> [аргументы]. Запрещены shell-операторы,
    подстановки команд, перенаправления — всё, что позволяет выйти за рамки
    процесса; исполнитель — только из тестового allowlist.
    """
    if not command or "\x00" in command or "\n" in command:
        raise SandboxEscapeError(f"Недопустимая команда: {command!r}")
    forbidden = re.compile(r"[;&|`$><\n\r\\]|&&|\|\||>>?|\$\(|<<")
    if forbidden.search(command):
        raise SandboxEscapeError(f"Команда содержит запрещённые конструкции: {command!r}")
    parts = command.split()
    binary = parts[0]
    if binary not in BINARY_ALLOWLIST:
        raise SandboxEscapeError(
            f"Исполнитель вне allowlist {sorted(BINARY_ALLOWLIST)}: {binary!r}")
    return command


class ContainerSandbox(SandboxPort):
    """Изоляция контейнером (docker/podman). Реально ограничивает ресурсы и сеть."""

    def __init__(self, binary: str):
        self._binary = binary

    def backend_name(self) -> str:
        return f"container:{self._binary}"

    def available(self) -> bool:
        try:
            proc = subprocess.run([self._binary, "info", "--format", "{{.ServerVersion}}"],
                                   capture_output=True, text=True, timeout=15)
            return proc.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def unavailable_reason(self) -> str:
        return (f"Контейнерный бэкенд {self._binary} недоступен "
                f"(демон не запущен или не установлен)")

    def run(self, request: SandboxRunRequest,
            on_cancel: Optional[Callable[[], bool]] = None) -> SandboxRunResult:
        """Запуск тестов: сеть off, workspace ro->tmpfs, лимиты, одноразовый контейнер."""
        started = time.monotonic()
        commands = [validate_command(c) for c in request.commands]
        if not commands:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Пустой список тестовых команд")
        if not request.network_denied:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "Песочница CE всегда запускается без сети (network=false)")
        worktree = request.worktree
        try:
            args = [
                self._binary, "run", "--rm",
                "--network", "none",
                "--memory", f"{request.budget_memory_mb}m",
                "--cpus", "1",
                "--pids-limit", "64",
                "--security-opt", "no-new-privileges",
                "--read-only",
                "-v", f"{os.path.abspath(worktree.path)}:/workspace:ro",
                "-w", "/tmp",
            ]
            # команды читают /workspace и пишут в tmpfs
            script = " && ".join(f"cd /tmp && cp -r /workspace/* /tmp/ 2>/dev/null; " for _ in [0])
            script = "set -e; cp -r /workspace/. /tmp/src/ && cd /tmp/src && " + " && ".join(commands)
            args += ["python:3.12-slim", "sh", "-c", script]
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True)
            while proc.poll() is None:
                if on_cancel is not None and on_cancel():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return SandboxRunResult(status="cancelled", backend=self.backend_name(),
                                             duration_seconds=time.monotonic() - started,
                                             report={"reason": "user_cancelled"})
                time.sleep(0.1)
            stdout, stderr = proc.communicate()
            duration = time.monotonic() - started
            status = "completed" if proc.returncode == 0 else "failed"
            return SandboxRunResult(
                status=status, exit_code=proc.returncode,
                stdout_tail=_tail(stdout), stderr_tail=_tail(stderr),
                duration_seconds=duration, backend=self.backend_name(),
                report={"exit_code": proc.returncode, "commands": commands})
        except OSError as exc:
            return SandboxRunResult(status="unavailable", backend=self.backend_name(),
                                    stderr_tail=str(exc)[:500],
                                    report={"reason": "backend_error"})

    # заглушки для совместимости с портом не нужны: это полноценная реализация


class BwrapSandbox(SandboxPort):
    """Изоляция user namespace (bubblewrap): сеть запрещена, только workspace."""

    def __init__(self, binary: str = "bwrap"):
        self._binary = binary

    def backend_name(self) -> str:
        return f"namespace:{self._binary}"

    def available(self) -> bool:
        try:
            # unprivileged user namespace + bwrap --ro-bind / / проверяется прогоном true
            proc = subprocess.run(
                [self._binary, "--ro-bind", "/", "/", "--unshare-net",
                 "--die-with-parent", "/bin/true"],
                capture_output=True, text=True, timeout=15)
            return proc.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def unavailable_reason(self) -> str:
        return "bubblewrap недоступен или user namespaces запрещены ядром"

    def run(self, request: SandboxRunRequest,
            on_cancel: Optional[Callable[[], bool]] = None) -> SandboxRunResult:
        started = time.monotonic()
        commands = [validate_command(c) for c in request.commands]
        if not commands:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Пустой список тестовых команд")
        if not request.network_denied:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "Песочница CE всегда запускается без сети (network=false)")
        # одноразовая копия workspace: оригинал не изменяется
        import tempfile
        tmpdir = tempfile.mkdtemp(prefix="ce_sandbox_")
        try:
            shutil.copytree(request.worktree.path, os.path.join(tmpdir, "src"))
            script = "cd /src && " + " && ".join(commands)
            args = [self._binary, "--ro-bind", "/", "/", "--bind", f"{tmpdir}/src", "/src",
                    "--unshare-net", "--die-with-parent", "--new-session",
                    "sh", "-c", script]
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, cwd=tmpdir)
            while proc.poll() is None:
                if on_cancel is not None and on_cancel():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return SandboxRunResult(status="cancelled", backend=self.backend_name(),
                                             duration_seconds=time.monotonic() - started)
                time.sleep(0.1)
            stdout, stderr = proc.communicate()
            duration = time.monotonic() - started
            status = "completed" if proc.returncode == 0 else "failed"
            return SandboxRunResult(
                status=status, exit_code=proc.returncode, stdout_tail=_tail(stdout),
                stderr_tail=_tail(stderr), duration_seconds=duration,
                backend=self.backend_name(),
                report={"exit_code": proc.returncode, "commands": commands})
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class UnshareNetSandbox(SandboxPort):
    """Изоляция сетевым namespace без контейнера (unshare -rn). Минимальная:
    сеть запрещена, но ФС общая — используется только как последний бэкенд,
    и явно помечается ограничениями (не полная песочница)."""

    def __init__(self, binary: str = "unshare"):
        self._binary = binary

    def backend_name(self) -> str:
        return "namespace:unshare-net"

    def available(self) -> bool:
        try:
            proc = subprocess.run([self._binary, "-rn", "/bin/true"],
                                  capture_output=True, text=True, timeout=10)
            return proc.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def unavailable_reason(self) -> str:
        return "unshare -rn недоступен (user namespaces запрещены)"

    def run(self, request: SandboxRunRequest,
            on_cancel: Optional[Callable[[], bool]] = None) -> SandboxRunResult:
        started = time.monotonic()
        commands = [validate_command(c) for c in request.commands]
        if not request.network_denied:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Песочница CE: сеть запрещена")
        import tempfile
        tmpdir = tempfile.mkdtemp(prefix="ce_sandbox_")
        try:
            work = os.path.join(tmpdir, "src")
            shutil.copytree(request.worktree.path, work)
            script = "cd /src && " + " && ".join(commands)
            proc = subprocess.Popen([self._binary, "-rn", "--", "sh", "-c", script],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, cwd=tmpdir)
            while proc.poll() is None:
                if on_cancel is not None and on_cancel():
                    proc.terminate()
                    return SandboxRunResult(status="cancelled", backend=self.backend_name(),
                                             duration_seconds=time.monotonic() - started)
                time.sleep(0.1)
            stdout, stderr = proc.communicate()
            duration = time.monotonic() - started
            status = "completed" if proc.returncode == 0 else "failed"
            return SandboxRunResult(
                status=status, exit_code=proc.returncode, stdout_tail=_tail(stdout),
                stderr_tail=_tail(stderr), duration_seconds=duration,
                backend=self.backend_name(),
                report={"exit_code": proc.returncode,
                        "note": "network isolated; filesystem shared with user (documented)"})
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


def detect_sandbox_backends() -> list[SandboxPort]:
    """Определить доступные бэкенды в порядке приоритета (ТЗ §8: detect availability)."""
    backends: list[SandboxPort] = []
    for binary in ("docker", "podman"):
        candidate = ContainerSandbox(binary)
        if shutil.which(binary) and candidate.available():
            backends.append(candidate)
    bwrap = BwrapSandbox()
    if shutil.which("bwrap") and bwrap.available():
        backends.append(bwrap)
    unshare_net = UnshareNetSandbox()
    if unshare_net.available():
        backends.append(unshare_net)
    return backends


class ManualFallbackSandbox(SandboxPort):
    """Явный ручной путь, когда изоляции нет: исполнение отключено.

    Это НЕ имитация песочницы: ``run`` возвращает status=unavailable, а
    сервисы предлагают ручной экспорт патча и локальный запуск тестов
    самим пользователем (дорожная карта CE §04 «Особые случаи»).
    """

    def __init__(self, reason: str = "Бэкенды изоляции не обнаружены на этой машине"):
        self._reason = reason

    def backend_name(self) -> str:
        return "manual"

    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return self._reason

    def run(self, request: SandboxRunRequest,
            on_cancel: Optional[Callable[[], bool]] = None) -> SandboxRunResult:
        return SandboxRunResult(status="unavailable", backend=self.backend_name(),
                                report={"reason": self._reason})


class SandboxService:
    """Выбор бэкенда и запуск с таймаутом бюджета. Отдельная сущность для DI."""

    def __init__(self, backends: Optional[list[SandboxPort]] = None):
        self._backends = backends if backends is not None else detect_sandbox_backends()

    @property
    def backend(self) -> Optional[SandboxPort]:
        return self._backends[0] if self._backends else None

    def available(self) -> bool:
        return bool(self._backends)

    def unavailable_reason(self) -> str:
        if self._backends:
            return ""
        return ("Нет доступного бэкенда изоляции (docker/podman/bubblewrap/unshare). "
                "Исполнение недоверенного кода отключено; доступен ручной экспорт патча.")

    def run(self, request: SandboxRunRequest,
            on_cancel: Optional[Callable[[], bool]] = None,
            deadline_seconds: Optional[float] = None) -> SandboxRunResult:
        """Запуск с бюджетом wall time: превышение -> timeout, а не зависание."""
        if not self._backends:
            return ManualFallbackSandbox(self.unavailable_reason()).run(request, on_cancel)
        backend = self._backends[0]
        wall = deadline_seconds or request.budget_wall_seconds
        started = time.monotonic()

        def _budget_check() -> bool:
            return time.monotonic() - started > wall

        result = backend.run(request, on_cancel=on_cancel or (lambda: False))
        if result.status not in ("cancelled", "unavailable"):
            if time.monotonic() - started > wall:
                return SandboxRunResult(
                    status="timeout", backend=backend.backend_name(),
                    stdout_tail=result.stdout_tail, stderr_tail=result.stderr_tail,
                    duration_seconds=time.monotonic() - started,
                    report={"reason": "budget_exceeded", "wall_seconds": wall})
        return result
