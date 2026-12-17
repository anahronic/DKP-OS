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
* QA-002-002-R1 — **три состояния значения** в хранилище ОС: есть (``present``), нет (``absent``), неизвестно
  (``unknown``: хранилище недоступно или ответило ошибкой). Недоступность — не доказательство отсутствия:
  Windows засчитывает отсутствие только по ``ERROR_NOT_FOUND`` после ``CredReadW``, Linux — только если
  ``secret-tool`` не сообщил об ошибке и служба проверенно доступна. При неизвестном состоянии физическое
  удаление не подтверждается, запись сохраняется для повторной очистки, выдача отозванного или удаляемого
  секрета заблокирована, итог записывается в аудит без значения; ``get`` отвечает ``unavailable``.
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

CONTRACT_VERSION = "1.2"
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
# Состояние значения в хранилище ОС (QA-002-002-R1). Недоступность хранилища — не доказательство отсутствия.
PRESENT, ABSENT, UNKNOWN = "present", "absent", "unknown"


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

    def lookup(self, target: str) -> tuple[str, bytes | None, str]:
        """``(PRESENT, значение, "")``, ``(ABSENT, None, "")`` или ``(UNKNOWN, None, причина)``. По умолчанию —
        через ``read``: исключение — UNKNOWN. Бэкенды ОС переопределяют и отличают отсутствие от сбоя."""
        try:
            raw = self.read(target)
        except Exception as e:      # noqa: BLE001 — сбой хранилища: состояние неизвестно
            return UNKNOWN, None, type(e).__name__
        return (ABSENT, None, "") if raw is None else (PRESENT, raw, "")


class WindowsBackend(Backend):
    name = "Windows Credential Manager"

    def available(self):
        return P.os_name() == "windows"

    def write(self, target, value):
        return P.win_cred_write(target, value, "DKP OS secret")

    def read(self, target):
        return P.win_cred_read(target)

    def lookup(self, target):
        return P.win_cred_lookup(target)      # ERROR_NOT_FOUND — отсутствие; другие ошибки — UNKNOWN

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
        if self._ok is None:   # пробная запись и чтение: служба есть и связка ключей открыта
            self._ok = bool(self.exe) and P.os_name() == "linux" and self._alive()
        return self._ok

    def write(self, target, value):
        r = self._run(["store", f"--label={target}", "service", SERVICE, "key", target], value)
        return r.returncode == 0

    def _alive(self) -> bool:
        """Свежая пробная запись и чтение: служба доступна и связка ключей открыта прямо сейчас."""
        probe = "dkp-os-probe"
        try:
            r = self._run(["store", "--label=DKP OS probe", "service", SERVICE, "key", probe], b"1")
            ok = r.returncode == 0 and self._run(["lookup", "service", SERVICE, "key", probe]).stdout == b"1"
            self._run(["clear", "service", SERVICE, "key", probe])
            return ok
        except (OSError, subprocess.TimeoutExpired):
            return False

    def lookup(self, target):
        """``secret-tool lookup`` возвращает ненулевой код и при отсутствии записи, и при недоступности службы.
        Отсутствие засчитывается, только если сообщения об ошибке нет и служба проверенно доступна."""
        try:
            r = self._run(["lookup", "service", SERVICE, "key", target])
        except (OSError, subprocess.TimeoutExpired) as e:
            return UNKNOWN, None, type(e).__name__
        if r.returncode == 0 and r.stdout:
            return PRESENT, r.stdout, ""
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if err:
            return UNKNOWN, None, f"secret-tool: {err[:200]}"
        if not self._alive():
            return UNKNOWN, None, "Secret Service недоступна"
        return ABSENT, None, ""

    def read(self, target):
        state, raw, _ = self.lookup(target)
        return raw if state == PRESENT else None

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
            rec.pop("pending_delete", None)      # новое значение записано: незавершённое удаление снято
            idx[key] = rec
            self._save_index(idx)
        redaction.register_secret(value)
        self._audit(actor, "secret.write", key, version=rec["version"])
        return {"key": key, **rec}

    @staticmethod
    def _blocked(rec: dict | None) -> str:
        """Причина, по которой DKP OS не выдаёт значение: логический отзыв или незавершённое удаление."""
        if rec is None:
            return ""
        if rec.get("revoked"):
            return "revoked"
        if rec.get("pending_delete"):
            return "pending_delete"
        return ""

    def get(self, key: str, *, actor: str = "user") -> str | None:
        """Значение, ``None`` — если его нет, или ``ContractError("unavailable")``, если состояние хранилища
        неизвестно (QA-002-002-R1: недоступность не выдаётся за отсутствие). Отозванный секрет и секрет с
        незавершённым удалением не выдаются, хранилище ОС при этом не читается."""
        split_key(key)
        self._need()
        why = self._blocked(self._index().get(key))
        if why:
            self._audit(actor, "secret.read", key, "deny", reason=why)
            return None
        self._audit(actor, "secret.read", key, "allow")
        state, raw, detail = self.backend.lookup(self.target(key))
        if state == UNKNOWN:
            try:
                self._audit(actor, "secret.read", key, "failed", os_value=UNKNOWN, detail=detail[:200])
            except ContractError:
                pass
            raise ContractError("unavailable", "состояние системного хранилища неизвестно — секрет не прочитан")
        if state == ABSENT or raw is None:
            return None
        value = raw.decode("utf-8")
        redaction.register_secret(value)
        return value

    def _remove_value(self, key: str) -> tuple[str, str]:
        """Удалить значение из хранилища ОС и проверить: ``deleted`` (теперь значения нет), ``absent`` (его не
        было и нет), ``delete_failed`` (значение осталось) или ``unknown`` (состояние после удаления
        неизвестно — физическое удаление **не** подтверждается). Второй элемент — причина неизвестности."""
        target = self.target(key)
        before, _, _ = self.backend.lookup(target)
        try:
            self.backend.delete(target)
        except Exception:       # noqa: BLE001 — итог определяет повторная проверка
            pass
        after, _, detail = self.backend.lookup(target)
        if after == PRESENT:
            return "delete_failed", ""
        if after == UNKNOWN:
            return UNKNOWN, detail
        return ("absent", "") if before == ABSENT else ("deleted", "")

    def delete(self, key: str, *, actor: str = "user") -> dict:
        """Удалить секрет: значение из хранилища ОС (с проверкой) и запись о нём. Не подтверждено —
        запись остаётся, выдача секрета блокируется: ``delete_failed`` → ``ContractError("failed")``,
        неизвестное состояние → ``ContractError("unavailable")``; повтор — ``retry_cleanup``."""
        split_key(key)
        self._need()
        with self._lock:
            os_state, detail = self._remove_value(key)
            idx = self._index()
            if os_state in ("delete_failed", UNKNOWN):
                rec = idx.get(key) or {"created": _now(), "version": 0}
                rec.update(os_value=os_state, updated=_now(), pending_delete=rec.get("pending_delete") or _now())
                idx[key] = rec
            else:
                idx.pop(key, None)
            self._save_index(idx)
        decision = "done" if os_state in ("deleted", "absent") else "failed"   # подробности — в os_value
        self._audit(actor, "secret.delete", key, decision, os_value=os_state, detail=detail[:200])
        if os_state == "delete_failed":
            raise ContractError("failed", "системное хранилище не удалило значение секрета; запись сохранена, "
                                          "выдача секрета заблокирована — повторите удаление")
        if os_state == UNKNOWN:
            raise ContractError("unavailable", "состояние системного хранилища неизвестно — удаление не "
                                               "подтверждено; запись сохранена, выдача секрета заблокирована, "
                                               "повторите очистку")
        return {"key": key, "os_value": os_state, "metadata_removed": True}

    def revoke(self, key: str, reason: str = "", *, actor: str = "user") -> dict:
        """Отозвать секрет. Логический отзыв в DKP OS выполняется всегда (значение больше не выдаётся);
        фактическое удаление из хранилища ОС — с проверкой (``deleted``, ``absent``, ``delete_failed`` или
        ``unknown``); отзыв у поставщика — не выполняется."""
        split_key(key)
        self._need()
        with self._lock:
            os_state, detail = self._remove_value(key)
            idx = self._index()
            rec = idx.get(key) or {"created": _now(), "version": 0}
            rec.update(revoked=_now(), reason=redaction.minimal(reason or "")[:200],
                       os_value=os_state if os_state in ("delete_failed", UNKNOWN) else "deleted")
            idx[key] = rec
            self._save_index(idx)
        decision = "done" if os_state in ("deleted", "absent") else "failed"
        self._audit(actor, "secret.revoke", key, decision, reason=reason[:200], os_value=os_state, detail=detail[:200])
        return {"key": key, "revoked_in_dkp_os": True,
                "os_value_deleted": os_state in ("deleted", "absent"), "os_value": os_state,
                "provider_revoked": False,
                "note": "ключ у поставщика не отозван: отзовите его в учётной записи поставщика"}

    def retry_cleanup(self, *, actor: str = "user") -> list[dict]:
        """Повторить удаление значений, удаление которых не подтверждено (``delete_failed``, ``unknown``)."""
        out = []
        with self._lock:
            idx = self._index()
            for key, rec in list(idx.items()):
                if rec.get("os_value") not in ("delete_failed", UNKNOWN):
                    continue
                state, _ = self._remove_value(key)
                if state in ("delete_failed", UNKNOWN):
                    rec["os_value"] = state
                    out.append({"key": key, "os_value": state})
                    continue
                if rec.get("revoked"):
                    rec["os_value"] = "deleted"
                    rec.pop("pending_delete", None)
                else:
                    idx.pop(key, None)        # это было удаление: теперь подтверждено
                out.append({"key": key, "os_value": "deleted"})
            self._save_index(idx)
        for r in out:
            self._audit(actor, "secret.cleanup", r["key"],
                        "done" if r["os_value"] == "deleted" else "failed", os_value=r["os_value"])
        return out

    def reconcile(self, *, actor: str = "user") -> dict:
        """Сверить записи с хранилищем ОС: действующий ключ без значения — ``missing``; значение отозванного
        или удаляемого ключа, оставшееся в хранилище, удаляется повторно; при неизвестном состоянии записи не
        меняются (``unknown``) — недоступность хранилища не выдаётся за отсутствие значения."""
        self._need()
        missing, cleaned, unknown = [], [], []
        with self._lock:
            idx = self._index()
            for key, rec in list(idx.items()):
                state, _, _ = self.backend.lookup(self.target(key))
                if state == UNKNOWN:
                    if self._blocked(rec):
                        rec["os_value"] = UNKNOWN     # удаление по-прежнему не подтверждено
                    unknown.append(key)
                    continue
                if self._blocked(rec):
                    if state == PRESENT:
                        state, _ = self._remove_value(key)
                        cleaned.append(key)
                    if state in ("delete_failed", UNKNOWN):
                        rec["os_value"] = state
                    elif rec.get("revoked"):
                        rec["os_value"] = "deleted"
                        rec.pop("pending_delete", None)
                    else:
                        idx.pop(key, None)            # удаление подтверждено
                elif state == ABSENT:
                    rec["os_value"] = "missing"
                    missing.append(key)
                else:
                    rec["os_value"] = "present"
            self._save_index(idx)
        self._audit(actor, "secret.reconcile", "secrets", "done", missing=len(missing), cleaned=len(cleaned),
                    unknown=len(unknown))
        return {"missing": missing, "cleaned": cleaned, "unknown": unknown}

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
                            "reason": rec.get("reason", ""), "os_value": rec.get("os_value", "present"),
                            "pending_delete": bool(rec.get("pending_delete"))})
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
