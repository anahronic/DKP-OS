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
* Операции: хранение, получение, удаление, **отзыв**, **ротация** (новое значение заменяет прежнее,
  номер версии растёт). QA-002-002 — три разных действия, о каждом сообщается отдельно и только по
  факту:
  - **логический отзыв в DKP OS** (запись помечается отозванной — DKP OS значение больше не выдаёт);
  - **фактическое удаление из хранилища ОС** (подтверждается повторным чтением; если значение осталось —
    отказ, а не «успех»; ``retry_cleanup`` повторяет удаление, ``reconcile`` сверяет записи с хранилищем);
  - **отзыв ключа у внешнего поставщика** DKP OS не выполняет и никогда не заявляет — его делает
    пользователь в учётной записи поставщика.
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

CONTRACT_VERSION = "1.1"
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
    """macOS: ``security`` принимает значение только аргументом (``-w``) — на время вызова его видно в
    списке процессов. Поэтому бэкенд **не выбирается автоматически** (QA-002-002): на macOS секреты не
    сохраняются, пока не появится реализация через Security framework без передачи значения в аргументах."""
    name = "macOS Keychain (не используется: значение передаётся аргументом процесса)"
    SAFE = False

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
    # MacKeychainBackend сюда не входит: небезопасная передача значения (QA-002-002)
    for b in (WindowsBackend(), SecretToolBackend()):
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
            rec.update(version=int(rec.get("version", 0)) + 1, updated=_now(), revoked=None, reason="",
                       os_value="present")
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

    def _remove_value(self, key: str) -> str:
        """Удалить значение из хранилища ОС и проверить чтением: ``deleted`` (удалено сейчас),
        ``absent`` (его уже не было) или ``delete_failed`` (значение осталось)."""
        target = self.target(key)
        had = self.backend.read(target) is not None
        try:
            self.backend.delete(target)
        except Exception:
            pass
        still = self.backend.read(target) is not None
        if still:
            return "delete_failed"
        return "deleted" if had else "absent"

    def delete(self, key: str, *, actor: str = "user") -> dict:
        """Удалить секрет: значение из хранилища ОС (с проверкой) и запись о нём. Если хранилище не удалило
        значение — ``ContractError("failed")``, запись остаётся с пометкой ``delete_failed``."""
        split_key(key)
        self._need()
        with self._lock:
            os_state = self._remove_value(key)
            idx = self._index()
            if os_state == "delete_failed":
                rec = idx.get(key) or {"created": _now(), "version": 0}
                rec.update(os_value="delete_failed", updated=_now())
                idx[key] = rec
                self._save_index(idx)
            else:
                idx.pop(key, None)
                self._save_index(idx)
        self._audit(actor, "secret.delete", key, "failed" if os_state == "delete_failed" else "done", os_value=os_state)
        if os_state == "delete_failed":
            raise ContractError("failed", "системное хранилище не удалило значение секрета; запись сохранена, "
                                          "повторите удаление")
        return {"key": key, "os_value": os_state, "metadata_removed": True}

    def revoke(self, key: str, reason: str = "", *, actor: str = "user") -> dict:
        """Отозвать секрет. Логический отзыв в DKP OS выполняется всегда (значение больше не выдаётся);
        фактическое удаление из хранилища ОС — с проверкой; отзыв у поставщика — не выполняется."""
        split_key(key)
        self._need()
        with self._lock:
            os_state = self._remove_value(key)
            idx = self._index()
            rec = idx.get(key) or {"created": _now(), "version": 0}
            rec.update(revoked=_now(), reason=redaction.minimal(reason or "")[:200],
                       os_value="delete_failed" if os_state == "delete_failed" else "deleted")
            idx[key] = rec
            self._save_index(idx)
        self._audit(actor, "secret.revoke", key, "done" if os_state != "delete_failed" else "failed",
                    reason=reason[:200], os_value=os_state)
        return {"key": key, "revoked_in_dkp_os": True,
                "os_value_deleted": os_state != "delete_failed", "os_value": os_state,
                "provider_revoked": False,
                "note": "ключ у поставщика не отозван: отзовите его в учётной записи поставщика"}

    def retry_cleanup(self, *, actor: str = "user") -> list[dict]:
        """Повторить удаление значений, которые хранилище ОС не удалило раньше (``delete_failed``)."""
        out = []
        with self._lock:
            idx = self._index()
            for key, rec in list(idx.items()):
                if rec.get("os_value") != "delete_failed":
                    continue
                state = self._remove_value(key)
                if state == "delete_failed":
                    out.append({"key": key, "os_value": "delete_failed"})
                    continue
                if rec.get("revoked"):
                    rec["os_value"] = "deleted"
                else:
                    idx.pop(key, None)        # это было удаление: теперь завершено
                out.append({"key": key, "os_value": "deleted"})
            self._save_index(idx)
        for r in out:
            self._audit(actor, "secret.cleanup", r["key"], "done" if r["os_value"] == "deleted" else "failed")
        return out

    def reconcile(self, *, actor: str = "user") -> dict:
        """Сверить записи с хранилищем ОС: действующий ключ без значения помечается ``missing``; значение
        отозванного ключа, оставшееся в хранилище, удаляется повторно."""
        self._need()
        missing, cleaned = [], []
        with self._lock:
            idx = self._index()
            for key, rec in idx.items():
                present = self.backend.read(self.target(key)) is not None
                if rec.get("revoked"):
                    if present:
                        state = self._remove_value(key)
                        rec["os_value"] = "delete_failed" if state == "delete_failed" else "deleted"
                        cleaned.append(key)
                elif not present:
                    rec["os_value"] = "missing"
                    missing.append(key)
                else:
                    rec["os_value"] = "present"
            self._save_index(idx)
        self._audit(actor, "secret.reconcile", "secrets", "done", missing=len(missing), cleaned=len(cleaned))
        return {"missing": missing, "cleaned": cleaned}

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
                            "reason": rec.get("reason", ""), "os_value": rec.get("os_value", "present")})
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
