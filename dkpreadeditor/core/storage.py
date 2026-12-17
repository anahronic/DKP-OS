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
  (CT-STO-004); черновики восстановления (``recovery``) — тоже, это данные пользователя. Временные сеансы
  песочницы (``sandbox``) в копию не входят. В архиве — манифест ``dkp-os-backup.json``: размер и SHA-256
  каждого файла.
* Восстановление (storage 1.1, CT-STO-005) — в два шага. ``stage_restore(src)`` проверяет архив как
  недоверенный вход (манифест, пути, ссылки, размеры, хеши, свободное место) и распаковывает
  восстанавливаемые пространства в ``<корень>/.restore-pending``. ``apply_pending_restore()`` при следующем
  запуске, до открытия служб, переносит текущие пространства в ``<корень>/.before-restore-<время>`` (ничего
  не удаляется) и ставит на их место пространства копии; при ошибке выполненные перемещения откатываются.
  Восстанавливаются только данные пользователя: пространства подсистем и ``recovery``, ``history``. Решения о
  правах и доверии (гранты и установленные подсистемы, доверенные издатели, рабочие области агентов), журнал
  аудита, учёт процессов и зависимостей, сведения о хранилище секретов из копии не берутся. Секретов в копии
  нет: они только в системном хранилище.

Пространства хоста (``HOST_NAMESPACES``; модулю не выдаются): ``agents``, ``audit``, ``workspaces``,
``tasks``, ``history``, ``recovery``, ``theme``, ``tools``, ``signatures``, ``certificates``, ``secrets``,
``modules``, ``deps``, ``sandbox``, ``signing``. Подсистемы: ``ce``, ``ace``, ``court`` и другие по манифесту.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import datetime
import hashlib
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

CONTRACT_VERSION = "1.1"
NAMESPACE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Все пространства, которые использует ядро (DKP-BUG-015): модуль, объявивший такое пространство своим, получил
# бы каталог хоста — состояние и гранты модулей (``modules``), доверенных издателей (``signing``), сеансы
# песочницы (``sandbox``), учёт зависимостей (``deps``). Тест сверяет список с вызовами ``data_dir`` ядра.
HOST_NAMESPACES = frozenset({"agents", "audit", "workspaces", "tasks", "history", "recovery", "theme", "tools",
                             "signatures", "certificates", "secrets", "modules", "deps", "sandbox", "signing"})
# Резервная копия данных (storage 1.1)
BACKUP_FORMAT = "dkp-os-data-backup/1"
BACKUP_MANIFEST = "dkp-os-backup.json"
BACKUP_SKIP = frozenset({"sandbox"})                 # временные сеансы песочницы
# файлы ключей в каталогах подсистем в копию не входят (S-28 §5: секретов в копии нет); DKP Court без
# хранилища секретов держит ключ дел в файле .master_key
BACKUP_SECRET_FILES = frozenset({".master_key"})
RESTORABLE_HOST = frozenset({"recovery", "history"})  # пространства хоста с данными пользователя
PENDING_RESTORE = ".restore-pending"
BEFORE_RESTORE = ".before-restore-"
RESTORE_PLAN = "restore.json"
# Имена устройств Windows: файл «NUL» или «con.txt» пишет не на диск
_WIN_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                          *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CHUNK = 1024 * 1024
PRIMITIVES = (str, int, float, bool, type(None))
SETTINGS_FILE = "settings.json"
MAX_SETTINGS_BYTES = 256 * 1024


def check_namespace(namespace: str) -> str:
    if not isinstance(namespace, str) or not NAMESPACE.match(namespace):
        raise ContractError("invalid_params", f"недопустимое пространство имён: {namespace!r}")
    return namespace


def restorable(namespace: str) -> bool:
    """Пространство восстанавливается из копии: данные подсистем и данные пользователя хоста."""
    return namespace not in HOST_NAMESPACES or namespace in RESTORABLE_HOST


def _backup_error(message: str) -> ContractError:
    return ContractError("invalid_params", f"резервная копия отклонена: {message}")


def archive_parts(name) -> list:
    """Путь файла в архиве копии: ``<пространство>/<путь>`` только из безопасных частей."""
    if not isinstance(name, str) or not name or "\\" in name or "\0" in name or ":" in name or name.startswith("/"):
        raise _backup_error(f"недопустимый путь {name!r}")
    parts = name.split("/")
    if len(parts) < 2 or any(part in ("", ".", "..") for part in parts):
        raise _backup_error(f"недопустимый путь {name!r}")
    if not NAMESPACE.match(parts[0]):
        raise _backup_error(f"недопустимое пространство {parts[0]!r}")
    for part in parts[1:]:
        if part != part.rstrip(". ") or part.split(".")[0].upper() in _WIN_DEVICES or any(ord(c) < 32 for c in part):
            raise _backup_error(f"недопустимое имя файла {name!r}")
    return parts


def _utc_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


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
        """ZIP со всеми пространствами, кроме временных (без символических ссылок), и манифестом: размер и SHA-256
        каждого файла. Существующий файл не перезаписывается. Возвращает {пространство: файлов}."""
        counts: dict[str, int] = {}

        def writer(tmp):
            files = []
            counts.clear()
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                for ns in self.namespaces():
                    if ns in BACKUP_SKIP:
                        continue
                    base = self.root / ns
                    n = 0
                    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                        dirnames[:] = sorted(d for d in dirnames if not safefile.is_link(os.path.join(dirpath, d)))
                        for name in sorted(filenames):
                            full = os.path.join(dirpath, name)
                            if safefile.is_link(full) or name in BACKUP_SECRET_FILES:
                                continue
                            arc = os.path.relpath(full, self.root).replace(os.sep, "/")
                            digest, size = hashlib.sha256(), 0
                            with open(full, "rb") as src, zf.open(arc, "w", force_zip64=True) as out:
                                while chunk := src.read(_CHUNK):
                                    digest.update(chunk)
                                    out.write(chunk)
                                    size += len(chunk)
                            files.append({"path": arc, "size": size, "sha256": digest.hexdigest()})
                            n += 1
                    counts[ns] = n
                manifest = {"format": BACKUP_FORMAT, "created_at": _utc_stamp(), "namespaces": dict(counts),
                            "files": files}
                zf.writestr(BACKUP_MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        safefile.write_atomic(dest, writer, overwrite=False)
        return counts

    # ------------------------------------------------------------------ восстановление (storage 1.1)
    def _read_backup_manifest(self, zf: zipfile.ZipFile) -> dict:
        try:
            manifest = json.loads(zf.read(BACKUP_MANIFEST).decode("utf-8"))
        except KeyError:
            raise _backup_error("это не резервная копия данных DKP OS (нет манифеста)") from None
        except (ValueError, UnicodeDecodeError, zipfile.BadZipFile):
            raise _backup_error("манифест повреждён") from None
        if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
            raise _backup_error(f"неизвестный формат (ожидался {BACKUP_FORMAT})")
        files = manifest.get("files")
        if not isinstance(files, list):
            raise _backup_error("в манифесте нет списка файлов")
        declared: dict[str, dict] = {}
        for f in files:
            if not isinstance(f, dict):
                raise _backup_error("запись манифеста — не объект")
            path, size, sha = f.get("path"), f.get("size"), f.get("sha256")
            archive_parts(path)
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise _backup_error(f"недопустимый размер {path!r}")
            if not isinstance(sha, str) or not _SHA256.match(sha):
                raise _backup_error(f"недопустимый SHA-256 {path!r}")
            if path in declared:
                raise _backup_error(f"повтор пути {path!r}")
            declared[path] = f
        names = [i for i in zf.infolist() if i.filename != BACKUP_MANIFEST]
        if len({i.filename for i in names}) != len(names) or len(zf.infolist()) != len(names) + 1:
            raise _backup_error("в архиве повторяются имена")
        for info in names:
            if info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise _backup_error(f"каталог или ссылка в архиве: {info.filename!r}")
            f = declared.get(info.filename)
            if f is None:
                raise _backup_error(f"файл не указан в манифесте: {info.filename!r}")
            if info.file_size != f["size"]:
                raise _backup_error(f"размер не совпадает с манифестом: {info.filename!r}")
        if len(names) != len(declared):
            raise _backup_error("в архиве нет части файлов манифеста")
        return manifest

    def stage_restore(self, src, *, free_space: Callable | None = None) -> dict:
        """Проверить копию (недоверенный вход) и распаковать восстанавливаемые пространства в каталог ожидания.

        Применяется ``apply_pending_restore`` при следующем запуске. Ошибка — ``ContractError``, каталог ожидания
        не остаётся. Возвращает {"namespaces": {пространство: файлов}, "skipped": [...], "created_at": ...}."""
        pending = self.root / PENDING_RESTORE
        try:
            zf = zipfile.ZipFile(src)
        except (OSError, zipfile.BadZipFile) as e:
            raise _backup_error(f"архив не читается: {e}") from None
        with zf:
            manifest = self._read_backup_manifest(zf)
            chosen = [f for f in manifest["files"] if restorable(f["path"].split("/", 1)[0])]
            skipped = sorted({f["path"].split("/", 1)[0] for f in manifest["files"]} -
                             {f["path"].split("/", 1)[0] for f in chosen})
            need = sum(f["size"] for f in chosen)
            self.root.mkdir(parents=True, exist_ok=True)
            free = (free_space or shutil.disk_usage)(self.root).free
            if need + 64 * 1024 * 1024 > free:
                raise ContractError("unavailable", f"недостаточно места: нужно {need} байт, свободно {free}")
            self.cancel_pending_restore()
            pending.mkdir()
            counts: dict[str, int] = {}
            try:
                for f in chosen:
                    parts = archive_parts(f["path"])
                    target = pending.joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    digest, size = hashlib.sha256(), 0
                    with zf.open(f["path"]) as data, open(target, "xb") as out:
                        while chunk := data.read(_CHUNK):
                            size += len(chunk)
                            if size > f["size"]:
                                raise _backup_error(f"файл больше заявленного: {f['path']!r}")
                            digest.update(chunk)
                            out.write(chunk)
                    if size != f["size"] or digest.hexdigest() != f["sha256"]:
                        raise _backup_error(f"файл повреждён (SHA-256 не совпадает): {f['path']!r}")
                    counts[parts[0]] = counts.get(parts[0], 0) + 1
                plan = {"created_at": str(manifest.get("created_at", ""))[:40], "source": os.path.basename(str(src)),
                        "namespaces": counts, "skipped": skipped}
                safefile.write_text(pending / RESTORE_PLAN, json.dumps(plan, ensure_ascii=False, indent=1) + "\n",
                                    newline="\n")
            except BaseException as e:
                self.cancel_pending_restore()
                if isinstance(e, (zipfile.BadZipFile, EOFError)):
                    raise _backup_error(f"архив повреждён: {e}") from None
                if isinstance(e, FileExistsError):
                    raise _backup_error(f"повтор пути при распаковке: {e.filename}") from None
                raise
        return {"namespaces": counts, "skipped": skipped, "created_at": plan["created_at"]}

    def pending_restore(self) -> dict | None:
        """Подготовленное восстановление, ожидающее перезапуска, или None."""
        pending = self.root / PENDING_RESTORE
        if not pending.is_dir() or safefile.is_link(pending):
            return None
        try:
            plan = json.loads((pending / RESTORE_PLAN).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return plan if isinstance(plan, dict) else None

    def cancel_pending_restore(self) -> bool:
        pending = self.root / PENDING_RESTORE
        if not os.path.lexists(pending):
            return False
        if safefile.is_link(pending):
            try:
                os.unlink(pending)
            except OSError:
                os.rmdir(pending)          # точка соединения Windows удаляется как каталог, без цели
            return True
        safefile.remove_links_inside(pending)
        shutil.rmtree(pending)
        return True

    def apply_pending_restore(self) -> dict | None:
        """При запуске, до открытия служб: поставить пространства подготовленной копии на место текущих.

        Текущие пространства переносятся в ``.before-restore-<время>`` (не удаляются). Ошибка ОС — откат
        выполненных перемещений; подготовленная копия остаётся до следующей попытки или отмены. Возвращает
        итог ({"applied": bool, "namespaces": [...], "previous": путь | "error": текст}) или None."""
        plan = self.pending_restore()
        if plan is None:
            return None
        pending = self.root / PENDING_RESTORE
        names = sorted(n for n in os.listdir(pending)
                       if NAMESPACE.match(n) and restorable(n) and (pending / n).is_dir() and not safefile.is_link(pending / n))
        before = self.root / f"{BEFORE_RESTORE}{_utc_stamp()}"
        done: list[tuple[Path, Path]] = []
        try:
            before.mkdir()
            for ns in names:
                current = self.root / ns
                if os.path.lexists(current):
                    safefile.move_dir(current, before / ns)
                    done.append((before / ns, current))
                safefile.move_dir(pending / ns, current)
                done.append((current, pending / ns))
        except OSError as e:
            for moved, back in reversed(done):
                try:
                    safefile.move_dir(moved, back)
                except OSError:
                    pass
            try:
                before.rmdir()
            except OSError:
                pass
            return {"applied": False, "namespaces": names, "error": f"{type(e).__name__}: {e}"}
        self.cancel_pending_restore()
        return {"applied": True, "namespaces": names, "previous": str(before),
                "created_at": str(plan.get("created_at", ""))}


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
