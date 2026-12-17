# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Независимый журнал аудита с цепочкой хешей (контракт 12 «Audit Service», A4).

Кто, что, над чем, решение, когда, по какой политике — без содержимого документов и секретов.

* Хранение: ``data_dir("audit")/ГГГГ-ММ-ДД.jsonl`` (дата UTC), одна запись — одна строка JSON;
  только дописывание, после записи — ``fsync``. Файлы старше ``keep_days`` удаляются.
* Цепочка: ``integrity = SHA-256(канонический JSON записи без integrity)``, где запись содержит
  ``prev_hash`` — ``integrity`` предыдущей. Изменение, удаление или вставка записи внутри журнала
  обнаруживается ``verify_chain`` (CT-AUD-001). Обрезание хвоста цепочка сама не обнаруживает
  (нужна внешняя привязка — Phase 7); удалённые по сроку дни — начало проверки.
* Аварийное завершение посреди записи оставляет неполную строку. При следующей записи она
  закрывается переводом строки и фиксируется записью ``audit.recovered`` (длина и хеш обрывка);
  проверка принимает обрывок только с такой записью сразу после него.
* Метаданные проходят ``redaction.minimal``: содержимое — только тип и длина, секреты — ``***``
  (CT-AUD-002).
* Ошибка записи — ``ContractError("unavailable")``; Permission Manager тогда не выдаёт разрешающее
  решение (fail-closed, CT-AUD-003, CT-PRM-003).

Модуль не импортирует Qt. Потокобезопасен.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .api import ContractError
from .events import current_correlation, new_id
from .redaction import minimal

CONTRACT_VERSION = "1.0"
DECISIONS = frozenset({"allow", "deny", "done", "failed"})
KEEP_DAYS = 365
RECOVERED = "audit.recovered"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class AuditRecord:
    id: str
    ts: str
    actor: str
    operation: str
    resource: str
    decision: str
    policy_version: str = ""
    correlation_id: str = ""
    metadata: dict = field(default_factory=dict)
    prev_hash: str = ""
    integrity: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def digest(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "integrity"}
    data = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class AuditService:
    def __init__(self, directory, keep_days: int = KEEP_DAYS, fsync: bool = True):
        self.dir = os.path.abspath(directory)
        self.keep_days = keep_days
        self.fsync = fsync
        self._lock = threading.Lock()
        self._last: str | None = None     # integrity последней записи (None — ещё не прочитана)
        self._pruned = False
        self._checked: set[str] = set()   # файлы, хвост которых уже проверен в этом процессе
        self.failures = 0

    # ------------------------------------------------------------------ файлы
    def path_for(self, day: str) -> str:
        return os.path.join(self.dir, day + ".jsonl")

    def days(self) -> list[str]:
        try:
            return sorted(n[:-6] for n in os.listdir(self.dir) if n.endswith(".jsonl"))
        except OSError:
            return []

    @staticmethod
    def _lines(path):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return [], False
        parts = data.split(b"\n")
        complete = data.endswith(b"\n") or not data
        if complete and parts and parts[-1] == b"":
            parts.pop()
        return parts, complete

    def _last_integrity(self) -> str:
        for day in reversed(self.days()):
            lines, _ = self._lines(self.path_for(day))
            for raw in reversed(lines):
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("integrity"):
                    return rec["integrity"]
        return ""

    # ------------------------------------------------------------------ запись
    def _write(self, path, rec: dict):
        line = (json.dumps(rec, ensure_ascii=False, sort_keys=True, default=str) + "\n").encode("utf-8")
        with open(path, "ab") as f:
            f.write(line)
            f.flush()
            if self.fsync:
                os.fsync(f.fileno())

    def _seal(self, rec: dict) -> dict:
        rec["prev_hash"] = self._last or ""
        rec["integrity"] = digest(rec)
        return rec

    def _repair_tail(self, path):
        """Неполная последняя строка (авария при записи): закрыть её и записать audit.recovered."""
        if path in self._checked:
            return
        self._checked.add(path)
        lines, complete = self._lines(path)
        if complete or not lines:
            return
        torn = lines[-1]
        with open(path, "ab") as f:
            f.write(b"\n")
        rec = self._seal({"id": new_id(), "ts": utc_now(), "actor": "service:audit", "operation": RECOVERED,
                          "resource": os.path.basename(path), "decision": "done", "policy_version": "",
                          "correlation_id": "", "metadata": {"torn_bytes": len(torn),
                                                             "torn_sha256": hashlib.sha256(torn).hexdigest()}})
        self._write(path, rec)
        self._last = rec["integrity"]

    def append(self, record: AuditRecord) -> AuditRecord:
        if record.decision not in DECISIONS:
            raise ContractError("invalid_params", f"недопустимое решение: {record.decision!r}")
        rec = record.to_dict()
        rec["id"] = rec["id"] or new_id()
        rec["ts"] = rec["ts"] or utc_now()
        rec["correlation_id"] = rec["correlation_id"] or current_correlation()
        rec["metadata"] = minimal(rec["metadata"] or {})
        with self._lock:
            try:
                os.makedirs(self.dir, exist_ok=True)
                if self._last is None:
                    self._last = self._last_integrity()
                path = self.path_for(rec["ts"][:10])
                self._repair_tail(path)
                self._seal(rec)
                self._write(path, rec)
            except OSError as e:
                self.failures += 1
                raise ContractError("unavailable", f"журнал аудита недоступен: {type(e).__name__}") from e
            self._last = rec["integrity"]
            if not self._pruned:
                self._pruned = True
                self.prune()
        return AuditRecord(**rec)

    def record(self, actor: str, operation: str, resource: str = "", decision: str = "done", *,
               correlation_id: str = "", policy_version: str = "", **metadata) -> AuditRecord:
        return self.append(AuditRecord("", "", actor, operation, resource, decision, policy_version,
                                       correlation_id, metadata))

    # ------------------------------------------------------------------ чтение и проверка
    def query(self, since: str = "", actor: str = "", limit: int = 500, operation: str = "",
              correlation_id: str = "") -> list[AuditRecord]:
        out = []
        for day in self.days():
            if since and day < since[:10]:
                continue
            lines, _ = self._lines(self.path_for(day))
            for raw in lines:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or (since and rec.get("ts", "") < since):
                    continue
                if actor and rec.get("actor") != actor:
                    continue
                if operation and not str(rec.get("operation", "")).startswith(operation):
                    continue
                if correlation_id and rec.get("correlation_id") != correlation_id:
                    continue
                try:
                    out.append(AuditRecord(**rec))
                except TypeError:
                    continue
        return out[-limit:] if limit else out

    def verify(self, day: str | None = None) -> dict:
        """Подробная проверка: {ok, records, torn, torn_tail, error, day, line}."""
        days = [day] if day else self.days()
        report = {"ok": True, "records": 0, "torn": 0, "torn_tail": False, "error": "", "day": "", "line": 0}
        prev = None   # None — начало проверки: prev_hash первой записи принимается как привязка

        def fail(d, n, msg):
            report.update(ok=False, error=msg, day=d, line=n)
            return report

        for d in days:
            lines, complete = self._lines(self.path_for(d))
            pending_torn = None
            for n, raw in enumerate(lines, 1):
                last_line = n == len(lines)
                try:
                    rec = json.loads(raw)
                    if not isinstance(rec, dict):
                        raise ValueError
                except ValueError:
                    if last_line and not complete:
                        report["torn_tail"] = True   # авария при записи; закроется при следующей записи
                        continue
                    if pending_torn is not None:
                        return fail(d, n, "две повреждённые строки подряд")
                    pending_torn = raw
                    continue
                if pending_torn is not None:
                    meta = rec.get("metadata") or {}
                    if (rec.get("operation") != RECOVERED or meta.get("torn_bytes") != len(pending_torn)
                            or meta.get("torn_sha256") != hashlib.sha256(pending_torn).hexdigest()):
                        return fail(d, n - 1, "повреждённая строка без записи о восстановлении")
                    report["torn"] += 1
                    pending_torn = None
                if prev is not None and rec.get("prev_hash", "") != prev:
                    return fail(d, n, "разрыв цепочки (запись удалена, вставлена или изменена)")
                if digest(rec) != rec.get("integrity"):
                    return fail(d, n, "хеш записи не совпадает (запись изменена)")
                prev = rec["integrity"]
                report["records"] += 1
            if pending_torn is not None:
                return fail(d, len(lines), "повреждённая строка без записи о восстановлении")
        return report

    def verify_chain(self, day: str | None = None) -> bool:
        return self.verify(day)["ok"]

    def prune(self, keep_days: int | None = None):
        keep = self.keep_days if keep_days is None else keep_days
        limit = time.strftime("%Y-%m-%d", time.gmtime(time.time() - keep * 86400))
        for d in self.days():
            if d < limit:
                try:
                    os.remove(self.path_for(d))
                except OSError:
                    pass
