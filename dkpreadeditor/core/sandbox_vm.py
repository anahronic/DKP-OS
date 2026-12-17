# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Песочница уровня «vm» (2N, S-25 §5.2–5.3): обнаружение средств виртуализации.

* Windows — Windows Sandbox (компонент Windows Pro/Enterprise, одноразовая виртуальная машина Hyper-V).
  Обнаруживается наличие ``WindowsSandbox.exe``; запуск задач с возвратом результата через неё ещё не
  реализован — уровень честно «недоступен» с этой причиной.
* Linux — поддерживаемой системы виртуализации для задач пока нет («недоступен»).

Уровень, который не прошёл проверку на этой машине, не объявляется, а задачи, которым он нужен, не
запускаются (понижения уровня нет)."""
from __future__ import annotations

import os

from . import platform as P


def windows_sandbox_exe() -> str | None:
    if P.os_name() != "windows":
        return None
    p = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "WindowsSandbox.exe")
    return p if os.path.isfile(p) else None


class WindowsSandboxBackend:
    name = "windows-sandbox"
    level = "vm"
    platforms = ("windows",)

    def discover(self):
        from .sandbox import Capability
        if P.os_name() != "windows":
            return Capability(self.name, self.level, P.os_name(), False, "только Windows")
        exe = windows_sandbox_exe()
        if not exe:
            return Capability(self.name, self.level, "windows", False,
                              "компонент Windows Sandbox не включён (Windows Pro/Enterprise, «Компоненты Windows»)")
        return Capability(self.name, self.level, "windows", False,
                          "Windows Sandbox найдена, но запуск задач через неё ещё не реализован",
                          notes={"exe": exe})

    def prepare(self, session, profile, dirs):
        pass

    def cleanup(self, session, profile, dirs):
        pass


class LinuxVmBackend:
    name = "linux-vm"
    level = "vm"
    platforms = ("linux",)

    def discover(self):
        from .sandbox import Capability
        if P.os_name() != "linux":
            return Capability(self.name, self.level, P.os_name(), False, "только Linux")
        kvm = os.path.exists("/dev/kvm")
        return Capability(self.name, self.level, "linux", False,
                          "поддерживаемой системы виртуализации для задач пока нет"
                          + (" (/dev/kvm есть)" if kvm else ""), notes={"kvm": kvm})

    def prepare(self, session, profile, dirs):
        pass

    def cleanup(self, session, profile, dirs):
        pass


def backends() -> list:
    return [WindowsSandboxBackend(), LinuxVmBackend()]
