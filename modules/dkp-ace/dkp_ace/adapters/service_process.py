# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Служебные процессы движков ACE (llama.cpp, Colibri).

В DKP OS процесс запускает DKP OS через порт ``tasks`` хоста (ACE-P01, контракт 8 версии 1.1): учёт от имени
модуля с признаком ИИ, дерево процессов под управлением (объект задания Windows, группа процессов POSIX),
завершение при отключении модуля, вместе с DKP OS, по «Остановить всю ИИ-активность» и при восстановлении
после аварии. Автономный ACE запускает обычный дочерний процесс.
"""
from __future__ import annotations

import subprocess


def spawn(argv, *, process_port=None, title: str = "", env=None):
    """Запустить процесс движка. Возвращает ``(popen, managed)``; ``managed`` — запись DKP OS или None."""
    if process_port is not None:
        managed = process_port.start_process(list(argv), title=title, ai=True, env=env,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return managed.popen, managed
    return subprocess.Popen(list(argv), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env), None


def release(managed) -> None:
    """Убрать завершённый процесс из учёта DKP OS (оставшиеся потомки завершаются)."""
    if managed is None:
        return
    try:
        managed.close()
    except Exception:  # noqa: BLE001 — освобождение учёта не мешает остановке движка
        pass
