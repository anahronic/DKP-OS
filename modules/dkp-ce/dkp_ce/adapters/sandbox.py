# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sandbox-адаптер DKP-CE (ТЗ §8).

Обязательное свойство: реальная изоляция — сеть запрещена, секреты недоступны,
ресурсы ограничены, workspace одноразовый. «Subprocess сам по себе — не
песочница», поэтому:

* бэкенд — Sandbox Manager DKP OS, уровень «изолированная среда» (DKP OS, S-25 §7.3; собственные бэкенды
  CE удалены — CE-F01…F04, F09);
* если ни один бэкенд недоступен — исполнение ЧЕСТНО отключается
  (``available() == False``), ручной экспорт патча остаётся рабочим;
* эвристики побега (symlink, путь наружу, network-обращение в разрешённом
  тесте) блокируются и покрываются негативными тестами.

Без изолированной среды DKP OS доступен только ручной путь — это отражается в UI причиной
недоступности.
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


def detect_sandbox_backends() -> list[SandboxPort]:
    """DKP OS (S-25 §7.3; CE-F01…F04, F09): единственный бэкенд — Sandbox Manager DKP OS, уровень
    «изолированная среда» (``adapters.host_dkp_os.DkpOsSandbox``). Прежние собственные бэкенды CE удалены:
    ``unshare -n`` изолировал только сеть (F01), ``bwrap`` монтировал весь корень и пропускал окружение хоста
    (F02, F03), контейнер был без tmpfs (F09), предел времени не действовал во время прогона (F04). Нет
    изолированной среды на этом компьютере — список пуст: исполнение недоверенного кода отключено, ручной
    экспорт патча остаётся."""
    from dkp_ce.adapters.host_dkp_os import DkpOsSandbox, standalone_sandbox_port
    backend = DkpOsSandbox(standalone_sandbox_port())
    return [backend] if backend.available() else []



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
        # DKP OS: доступность — по фактической проверке бэкенда, а не по наличию объекта в списке
        return any(getattr(b, "available", lambda: True)() for b in self._backends)

    def unavailable_reason(self) -> str:
        for b in self._backends:
            if getattr(b, "available", lambda: True)():
                return ""
        if self._backends:
            return self._backends[0].unavailable_reason()
        return ("Нет изолированной среды DKP OS (AppContainer в Windows, bubblewrap в Linux). "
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
