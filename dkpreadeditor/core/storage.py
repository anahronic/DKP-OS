# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Служба хранения: пространства имён данных в профиле (контракт 10 «Storage Service», A2).

Корень — каталог данных профиля (``utils.data_dir()``): Stable и Development разделены профилем
(ADR-0005), поэтому получают разные каталоги (CT-STO-001).

* ``data_dir(namespace)`` — ``<корень>/<namespace>``, создаётся при первом вызове. Имя — ``[a-z][a-z0-9_-]*``.
* Подсистема получает ``scoped(namespace)`` — порт только своего пространства: пути внутри него
  (без ``..``, абсолютных путей и символических ссылок наружу), атомарная запись через
  ``core/safefile``, настройки-примитивы, экспорт и удаление своих данных. Запись вне пространства —
  ``ContractError("permission_denied")`` (CT-STO-002).
* ``backup_paths()`` и ``export_backup(dest)`` включают все пространства, в том числе подсистем
  (CT-STO-004); черновики восстановления (``recovery``) — тоже, это данные пользователя.

Пространства хоста (``HOST_NAMESPACES``; модулю не выдаются): ``agents``, ``audit``, ``workspaces``,
``tasks``, ``history``, ``recovery``, ``theme``, ``tools``, ``signatures``, ``certificates``, ``secrets``,
``modules``, ``deps``, ``sandbox``, ``signing``. Подсистемы: ``ce``, ``ace``, ``court`` и другие по манифесту.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Callable

from . import safefile
from .api import ContractError

CONTRACT_VERSION = "1.0"
NAMESPACE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Все пространства, которые использует ядро (DKP-BUG-015): модуль, объявивший такое пространство своим, получил
# бы каталог хоста — состояние и гранты модулей (``modules``), доверенных издателей (``signing``), сеансы
# песочницы (``sandbox``), учёт зависимостей (``deps``). Тест сверяет список с вызовами ``data_dir`` ядра.
HOST_NAMESPACES = frozenset({"agents", "audit", "workspaces", "tasks", "history", "recovery", "theme", "tools",
                             "signatures", "certificates", "secrets", "modules", "deps", "sandbox", "signing"})
PRIMITIVES = (str, int, float, bool, type(None))
SETTINGS_FILE = "settings.json"
MAX_SETTINGS_BYTES = 256 * 1024


def check_namespace(namespace: str) -> str:
    if not isinstance(namespace, str) or not NAMESPACE.match(namespace):
        raise ContractError("invalid_params", f"недопустимое пространство имён: {namespace!r}")
    return namespace


def _primitive(value, depth=0) -> bool:
    if isinstance(value, PRIMITIVES):
        return True
    if depth > 4:
        return False
    if isinstance(value, list):
        return all(_primitive(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _primitive(v, depth + 1) for k, v in value.items())
    return False


def inside(root: Path, rel: str) -> Path:
    """Путь ``rel`` внутри ``root``; отказ при ``..``, абсолютном пути и ссылке, ведущей наружу."""
    if not isinstance(rel, str) or not rel or "\0" in rel:
        raise ContractError("invalid_params", "пустой или недопустимый путь")
    p = Path(rel)
    # «:» запрещено на всех ОС: диск Windows («C:/…» на Linux — относительный путь) и альтернативные
    # потоки NTFS («файл:поток»)
    if p.is_absolute() or p.drive or ":" in rel or any(part == ".." for part in p.parts):
        raise ContractError("permission_denied", f"путь вне пространства: {rel!r}")
    target = root / p
    real_root = Path(os.path.realpath(root))
    real = Path(os.path.realpath(target))
    if real != real_root and real_root not in real.parents:
        raise ContractError("permission_denied", f"путь ведёт за пределы пространства: {rel!r}")
    return target


class KeyValueStore:
    """Настройки пространства: JSON-файл с примитивами; запись атомарная. Секреты сюда не пишутся."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, key: str, default=None):
        return self._load().get(key, default)

    def keys(self) -> list[str]:
        return sorted(self._load())

    def set(self, key: str, value) -> None:
        if not isinstance(key, str) or not key:
            raise ContractError("invalid_params", "ключ — непустая строка")
        if not _primitive(value):
            raise ContractError("invalid_params", "значение — только примитивы JSON")
        with self._lock:
            data = self._load()
            data[key] = value
            text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True)
            if len(text.encode("utf-8")) > MAX_SETTINGS_BYTES:
                raise ContractError("invalid_params", "настройки пространства слишком велики")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            safefile.write_text(self.path, text + "\n", newline="\n")

    def delete(self, key: str) -> None:
        with self._lock:
            data = self._load()
            if key not in data:
                return
            del data[key]
            safefile.write_text(self.path, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                                newline="\n")


class StorageService:
    def __init__(self, root):
        self.root = Path(os.path.abspath(root))
        self._exporters: dict[str, Callable[[], dict]] = {}
        self._erasers: dict[str, Callable[[], None]] = {}

    def data_dir(self, namespace: str) -> str:
        d = self.root / check_namespace(namespace)
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    def settings(self, namespace: str) -> KeyValueStore:
        return KeyValueStore(Path(self.data_dir(namespace)) / SETTINGS_FILE)

    def scoped(self, namespace: str) -> "ScopedStorage":
        return ScopedStorage(self, check_namespace(namespace))

    def namespaces(self) -> list[str]:
        try:
            return sorted(n for n in os.listdir(self.root) if NAMESPACE.match(n) and (self.root / n).is_dir())
        except OSError:
            return []

    def register_export(self, namespace: str, exporter: Callable[[], dict]) -> None:
        self._exporters[check_namespace(namespace)] = exporter

    def register_eraser(self, namespace: str, eraser: Callable[[], None]) -> None:
        self._erasers[check_namespace(namespace)] = eraser

    def export(self, namespace: str) -> dict:
        fn = self._exporters.get(check_namespace(namespace))
        return fn() if fn else {}

    def erase(self, namespace: str) -> None:
        """Удалить данные пространства подсистемы (только по явному решению пользователя)."""
        check_namespace(namespace)
        if namespace in HOST_NAMESPACES:
            raise ContractError("permission_denied", f"пространство хоста {namespace!r} так не удаляется")
        fn = self._erasers.get(namespace)
        if fn:
            fn()
        d = self.root / namespace
        if d.is_dir() and not d.is_symlink():
            shutil.rmtree(d)

    def backup_paths(self) -> list[str]:
        return [str(self.root / n) for n in self.namespaces()]

    def export_backup(self, dest) -> dict:
        """ZIP со всеми пространствами (без символических ссылок). Возвращает {пространство: файлов}."""
        counts: dict[str, int] = {}

        def writer(tmp):
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                for ns in self.namespaces():
                    base = self.root / ns
                    n = 0
                    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
                        for name in filenames:
                            full = os.path.join(dirpath, name)
                            if os.path.islink(full):
                                continue
                            zf.write(full, os.path.relpath(full, self.root).replace(os.sep, "/"))
                            n += 1
                    counts[ns] = n
        safefile.write_atomic(dest, writer, overwrite=False)
        return counts


class ScopedStorage:
    """Порт ``storage`` подсистемы: только своё пространство имён."""

    def __init__(self, service: StorageService, namespace: str):
        self.service, self.namespace = service, namespace
        self.closed = False

    def _alive(self):
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")

    def data_dir(self, namespace: str | None = None) -> str:
        self._alive()
        if namespace not in (None, self.namespace):
            raise ContractError("permission_denied", f"чужое пространство имён: {namespace!r}")
        return self.service.data_dir(self.namespace)

    def path(self, rel: str) -> str:
        self._alive()
        return str(inside(Path(self.data_dir()), rel))

    def write_atomic(self, rel: str, data: bytes) -> str:
        self._alive()
        if not isinstance(data, (bytes, bytearray)):
            raise ContractError("invalid_params", "данные — bytes")
        target = Path(self.path(rel))
        target.parent.mkdir(parents=True, exist_ok=True)
        inside(Path(self.data_dir()), rel)   # повторно: каталог мог появиться как ссылка
        safefile.write_bytes(target, bytes(data))
        return str(target)

    def read_bytes(self, rel: str) -> bytes:
        self._alive()
        return Path(self.path(rel)).read_bytes()

    def settings(self) -> KeyValueStore:
        self._alive()
        return self.service.settings(self.namespace)

    def register_export(self, exporter: Callable[[], dict]) -> None:
        self._alive()
        self.service.register_export(self.namespace, exporter)

    def register_eraser(self, eraser: Callable[[], None]) -> None:
        self._alive()
        self.service.register_eraser(self.namespace, eraser)

    def close(self):
        self.closed = True
