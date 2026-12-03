# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Хранилище секретов DKP OS (2I, S-23 §3; часть контракта 11 «Identity Service»: секреты).

Значения секретов хранятся **только в системном хранилище учётных данных** — Windows Credential
Manager (шифрование DPAPI), Secret Service на Linux (``secret-tool``: GNOME Keyring, KWallet через
libsecret), связка ключей macOS (``security``). **Незашифрованного запасного хранилища нет**: если
системное недоступно, ``available`` ложно, а запись и чтение отклоняются (``unavailable``) —
функции, которым нужен секрет, отключаются.

* Ключ — ``<пространство>.<имя>``; пространство — поставщик или подсистема (``github``, ``openai``,
  ``ce``). Подсистема получает ``scoped(namespace)`` — только свои ключи; чужие недоступны
  (CT-IDN-003). Профили контуров (Stable, Development, Testing) разделены: в имя записи ОС входит
  идентификатор профиля.
* Операции: хранение, получение, удаление, **отзыв** (значение удаляется, запись помечается
  отозванной: чтение возвращает ``None`` до новой записи), **ротация** (новое значение заменяет
  прежнее, номер версии растёт).
* Сведения о ключах без значений (версия, даты, отзыв) — ``data_dir("secrets")/index.json``.
* Каждая операция — в журнал аудита (ключ и действие, **без значения**). Прочитанные и записанные
  значения регистрируются в ``core.redaction``: журналы, аудит, ответы агентам и диагностика их скрывают.
* Учётные данные Claude Code и Codex остаются у самих CLI — сюда не переносятся (S-23 §3).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import platform as P
from . import redaction, safefile
from .api import ContractError

CONTRACT_VERSION = "1.0"
NAMESPACE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
MAX_VALUE = 2048
SERVICE = "DKP OS"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def split_key(key: str) -> tuple[str, str]:
    ns, _, name = (key or "").partition(".")
    if not NAMESPACE.match(ns) or not NAME.match(name):
        raise ContractError("invalid_params", f"ключ секрета — «пространство.имя»: {key!r}")
    return ns, name


# ---------------------------------------------------------------------- системные хранилища
class Backend:
    name = "none"

    def available(self) -> bool:
        return False

    def write(self, target: str, value: bytes) -> bool:
        raise NotImplementedError

    def read(self, target: str) -> bytes | None:
        raise NotImplementedError

    def delete(self, target: str) -> bool:
        raise NotImplementedError


class WindowsBackend(Backend):
    name = "Windows Credential Manager"

    def available(self):
        return P.os_name() == "windows"

    def write(self, target, value):
        return P.win_cred_write(target, value, "DKP OS secret")

    def read(self, target):
        return P.win_cred_read(target)

    def delete(self, target):
        return P.win_cred_delete(target)


class SecretToolBackend(Backend):
    """Linux: Secret Service (libsecret) через ``secret-tool``. Значение передаётся через stdin."""
    name = "Secret Service (secret-tool)"

    def __init__(self, exe=None):
        self.exe = exe or shutil.which("secret-tool")
        self._ok = None

    def _run(self, args, value=None, timeout=15):
        return subprocess.run([self.exe, *args], input=value, capture_output=True, timeout=timeout)

    def available(self):
        if self._ok is None:
            ok = False
            if self.exe and P.os_name() == "linux":
                try:   # пробная запись и чтение: служба есть и связка ключей открыта
                    probe = "dkp-os-probe"
                    r = self._run(["store", "--label=DKP OS probe", "service", SERVICE, "key", probe], b"1")
                    ok = r.returncode == 0 and self._run(["lookup", "service", SERVICE, "key", probe]).stdout == b"1"
                    self._run(["clear", "service", SERVICE, "key", probe])
                except (OSError, subprocess.TimeoutExpired):
                    ok = False
            self._ok = ok
        return self._ok

    def write(self, target, value):
        r = self._run(["store", f"--label={target}", "service", SERVICE, "key", target], value)
        return r.returncode == 0

    def read(self, target):
        r = self._run(["lookup", "service", SERVICE, "key", target])
        return r.stdout if r.returncode == 0 and r.stdout else None

    def delete(self, target):
        return self._run(["clear", "service", SERVICE, "key", target]).returncode == 0


class MacKeychainBackend(Backend):
    name = "macOS Keychain"

    def available(self):
        return sys.platform == "darwin" and shutil.which("security") is not None

    def write(self, target, value):
        # -w в аргументах виден в списке процессов на время вызова; -U — заменить
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", SERVICE, "-a", target, "-w",
                            value.decode("utf-8")], capture_output=True, timeout=15)
        return r.returncode == 0

    def read(self, target):
        r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", target, "-w"],
                           capture_output=True, timeout=15)
        return r.stdout.rstrip(b"\n") if r.returncode == 0 else None

    def delete(self, target):
        r = subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", target],
                           capture_output=True, timeout=15)
        return r.returncode == 0


class MemoryBackend(Backend):
    """Только для тестов: значения в памяти процесса. Никогда не выбирается автоматически."""
    name = "memory (tests only)"

    def __init__(self):
        self.data: dict[str, bytes] = {}

    def available(self):
        return True

    def write(self, target, value):
        self.data[target] = bytes(value)
        return True

    def read(self, target):
        return self.data.get(target)

    def delete(self, target):
        return self.data.pop(target, None) is not None


def detect_backend() -> Backend:
    for b in (WindowsBackend(), SecretToolBackend(), MacKeychainBackend()):
        try:
            if b.available():
                return b
        except Exception:
            continue
    return Backend()


# ---------------------------------------------------------------------- служба
class SecretStore:
    def __init__(self, data_dir, backend: Backend | None = None, audit=None):
        self.dir = Path(data_dir)
        self.backend = backend if backend is not None else detect_backend()
        self.audit = audit
        self.profile = hashlib.sha256(os.path.abspath(self.dir.parent).encode("utf-8")).hexdigest()[:12]
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ сведения без значений
    @property
    def index_path(self) -> Path:
        return self.dir / "index.json"

    def _index(self) -> dict:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_index(self, idx: dict):
        self.dir.mkdir(parents=True, exist_ok=True)
        safefile.write_text(self.index_path, json.dumps(idx, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                            newline="\n")

    def target(self, key: str) -> str:
        ns, name = split_key(key)
        return f"{SERVICE}/{self.profile}/{ns}/{name}"

    @property
    def available(self) -> bool:
        try:
            return self.backend.available()
        except Exception:
            return False

    def _need(self):
        if not self.available:
            raise ContractError("unavailable", "системное хранилище учётных данных недоступно — секреты не "
                                               "сохраняются и не читаются (незашифрованного хранилища нет)")

    def _audit(self, actor, op, key, decision="done", **meta):
        if self.audit is None:
            return
        try:
            self.audit.record(actor, op, f"secret:{key}", decision, backend=self.backend.name, **meta)
        except Exception:
            if op == "secret.read":     # без записи в аудит секрет не выдаётся (fail-closed)
                raise ContractError("unavailable", "журнал аудита недоступен") from None

    # ------------------------------------------------------------------ операции
    def set(self, key: str, value: str, *, actor: str = "user") -> dict:
        split_key(key)
        self._need()
        raw = (value or "").encode("utf-8")
        if not raw:
            raise ContractError("invalid_params", "пустой секрет")
        if len(raw) > MAX_VALUE:
            raise ContractError("invalid_params", f"секрет длиннее {MAX_VALUE} байт")
        with self._lock:
            if not self.backend.write(self.target(key), raw):
                raise ContractError("failed", "системное хранилище отклонило запись")
            idx = self._index()
            rec = idx.get(key) or {"created": _now(), "version": 0}
            rec.update(version=int(rec.get("version", 0)) + 1, updated=_now(), revoked=None, reason="")
            idx[key] = rec
            self._save_index(idx)
        redaction.register_secret(value)
        self._audit(actor, "secret.write", key, version=rec["version"])
        return {"key": key, **rec}

    def get(self, key: str, *, actor: str = "user") -> str | None:
        split_key(key)
        self._need()
        rec = self._index().get(key)
        if rec is not None and rec.get("revoked"):
            self._audit(actor, "secret.read", key, "deny", reason="revoked")
            return None
        self._audit(actor, "secret.read", key, "allow")
        raw = self.backend.read(self.target(key))
        if raw is None:
            return None
        value = raw.decode("utf-8")
        redaction.register_secret(value)
        return value

    def delete(self, key: str, *, actor: str = "user") -> bool:
        split_key(key)
        self._need()
        with self._lock:
            ok = self.backend.delete(self.target(key))
            idx = self._index()
            existed = idx.pop(key, None) is not None
            self._save_index(idx)
        self._audit(actor, "secret.delete", key)
        return ok or existed

    def revoke(self, key: str, reason: str = "", *, actor: str = "user") -> bool:
        """Отозвать: значение удаляется из хранилища ОС, запись помечается отозванной."""
        split_key(key)
        self._need()
        with self._lock:
            self.backend.delete(self.target(key))
            idx = self._index()
            rec = idx.get(key) or {"created": _now(), "version": 0}
            rec.update(revoked=_now(), reason=redaction.minimal(reason or "")[:200])
            idx[key] = rec
            self._save_index(idx)
        self._audit(actor, "secret.revoke", key, reason=reason[:200])
        return True

    def rotate(self, key: str, new_value: str, *, actor: str = "user") -> dict:
        """Ротация: новое значение заменяет прежнее, версия растёт, отзыв снимается."""
        rec = self.set(key, new_value, actor=actor)
        self._audit(actor, "secret.rotate", key, version=rec["version"])
        return rec

    def list(self, namespace: str | None = None) -> list[dict]:
        out = []
        for key, rec in sorted(self._index().items()):
            if namespace is None or key.split(".", 1)[0] == namespace:
                out.append({"key": key, "version": rec.get("version", 0), "created": rec.get("created", ""),
                            "updated": rec.get("updated", ""), "revoked": rec.get("revoked"),
                            "reason": rec.get("reason", "")})
        return out

    def scoped(self, namespace: str) -> "ScopedSecrets":
        if not NAMESPACE.match(namespace or ""):
            raise ContractError("invalid_params", f"недопустимое пространство: {namespace!r}")
        return ScopedSecrets(self, namespace)


class ScopedSecrets:
    """Порт секретов подсистемы или поставщика: только ключи своего пространства."""

    def __init__(self, store: SecretStore, namespace: str, actor: str = ""):
        self.store, self.namespace = store, namespace
        self.actor = actor or f"plugin:{namespace}"
        self.closed = False

    def _key(self, name: str) -> str:
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")
        key = f"{self.namespace}.{name}"     # всегда своё пространство: «github.token» в «ce» — это «ce.github.token»
        split_key(key)
        return key

    @property
    def available(self):
        return self.store.available

    def get(self, name: str):
        return self.store.get(self._key(name), actor=self.actor)

    def set(self, name: str, value: str):
        return self.store.set(self._key(name), value, actor=self.actor)

    def delete(self, name: str):
        return self.store.delete(self._key(name), actor=self.actor)

    def revoke(self, name: str, reason: str = ""):
        return self.store.revoke(self._key(name), reason, actor=self.actor)

    def rotate(self, name: str, value: str):
        return self.store.rotate(self._key(name), value, actor=self.actor)

    def list(self):
        return self.store.list(self.namespace)

    def close(self):
        self.closed = True
