# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Жизненный цикл дочерних процессов DKP OS (A6, A7; контракты 5 и 8).

* ``ManagedProcess.start`` — запуск с управлением деревом: Windows — объект задания (процесс создаётся
  приостановленным, помещается в задание и только потом продолжается, поэтому все его потомки тоже в
  задании); POSIX — новая сессия и группа процессов. Пределы ``Budget``: память всего дерева
  (Windows) или адресное пространство процесса (POSIX), доля процессора (Windows) или приоритет.
* ``ProcessRegistry`` — учёт всех управляемых процессов: запущенных через ``ManagedProcess`` и
  «принятых» процессов ``QProcess`` (агенты, терминал) по PID. Признак ``ai`` — для ``agent.stop_all``.
* **Восстановление после аварии.** Записи о работающих процессах ведутся в файле
  (``data_dir("tasks")/processes.json``) с PID и временем запуска процесса и самой DKP OS. При
  следующем запуске ``recover()`` завершает процессы, оставшиеся от завершившегося аварийно сеанса
  DKP OS, сверяя время запуска (переиспользованный PID не трогается). На Windows процессы в
  объекте задания завершает сама ОС, когда закрывается дескриптор задания при аварии.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import platform as P
from . import safefile

GRACE_S = 2.0


@dataclass
class ProcEntry:
    id: int
    pid: int
    owner: str
    title: str
    ai: bool
    kind: str                          # managed | adopted
    started: float = field(default_factory=time.time)
    start_time: int | None = None      # время запуска процесса по данным ОС
    pgid: int | None = None
    job: int | None = None
    stop: Callable[[], object] | None = None

    def describe(self) -> dict:
        return {"id": self.id, "pid": self.pid, "owner": self.owner, "title": self.title, "ai": self.ai,
                "kind": self.kind}


class ProcessRegistry:
    def __init__(self, ledger_path=None):
        self._lock = threading.RLock()
        self._entries: dict[int, ProcEntry] = {}
        self._next = 1
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.session = {"pid": os.getpid(), "start": P.process_start_time(os.getpid())}

    def set_ledger(self, path):
        with self._lock:
            self.ledger_path = Path(path) if path else None
            self._save()

    # ------------------------------------------------------------------ учёт
    def _add(self, entry: ProcEntry) -> ProcEntry:
        with self._lock:
            entry.id = self._next
            self._next += 1
            self._entries[entry.id] = entry
            self._save()
        return entry

    def adopt(self, pid: int, *, owner: str, title: str = "", ai: bool = False,
              stop: Callable[[], object] | None = None, pgid: int | None = None, job: bool = True) -> ProcEntry:
        """Учесть уже запущенный процесс (например, ``QProcess``). На Windows он помещается в объект
        задания: потомки, созданные после этого, завершаются вместе с ним, в том числе при аварии."""
        handle = None
        if job and P.os_name() == "windows":
            handle = P.win_job_create()
            if handle and not P.win_job_assign(handle, pid=pid):
                P.win_close_handle(handle)
                handle = None
        return self._add(ProcEntry(0, int(pid), owner, title, ai, "adopted", start_time=P.process_start_time(pid),
                                   pgid=pgid, job=handle, stop=stop))

    def forget(self, entry_id: int):
        with self._lock:
            e = self._entries.pop(entry_id, None)
            self._save()
        if e is not None and e.job:
            P.win_close_handle(e.job)

    def list(self, ai: bool | None = None) -> list[ProcEntry]:
        with self._lock:
            entries = list(self._entries.values())
        return [e for e in entries if ai is None or e.ai == ai]

    def alive(self, entry: ProcEntry) -> bool:
        if entry.job:
            n = P.win_job_active(entry.job)
            if n is not None:
                return n > 0
        if entry.pgid and P.os_name() != "windows" and P.posix_group_members(entry.pgid):
            return True
        st = P.process_start_time(entry.pid)
        return st is not None and (entry.start_time in (None, 0) or st == entry.start_time)

    def kill(self, entry: ProcEntry) -> bool:
        """Завершить процесс записи и его потомков (без ожидания вежливого завершения)."""
        ok = False
        if entry.job:
            ok = P.win_job_terminate(entry.job)
        if self.alive(entry):
            ok = P.kill_tree(entry.pid, entry.pgid) or ok
        return ok

    def stop_where(self, predicate: Callable[[ProcEntry], bool], kill: bool = True) -> list[dict]:
        """Остановить подходящие процессы: их собственная остановка (``stop``: например, ход агента
        сохраняет разговор), затем завершение дерева — сразу (``kill``) или позже через ``kill_where``
        для тех, кто ещё работает. Процессы без ``stop`` завершаются сразу. Возвращает описания."""
        out = []
        for e in self.list():
            if not predicate(e):
                continue
            if e.stop is not None:
                try:
                    e.stop()
                except Exception:
                    pass
            if kill or e.stop is None:
                self.kill(e)
            out.append(e.describe())
        return out

    def kill_where(self, predicate: Callable[[ProcEntry], bool]) -> list[dict]:
        """Завершить деревья подходящих процессов, которые ещё работают."""
        out = []
        for e in self.list():
            if predicate(e) and self.alive(e):
                self.kill(e)
                out.append(e.describe())
        return out

    # ------------------------------------------------------------------ файл для восстановления
    def _save(self):
        if self.ledger_path is None:
            return
        data = {"session": self.session,
                "processes": [{"pid": e.pid, "start_time": e.start_time, "pgid": e.pgid, "owner": e.owner,
                               "title": e.title, "ai": e.ai, "kind": e.kind}
                              for e in self._entries.values()]}
        try:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            safefile.write_text(self.ledger_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                                newline="\n")
        except OSError:
            pass

    @staticmethod
    def recover(ledger_path) -> list[dict]:
        """Завершить процессы, оставшиеся от аварийно завершённого сеанса DKP OS (по файлу учёта).
        Сеанс, который ещё работает (тот же PID и время запуска DKP OS), не трогается."""
        path = Path(ledger_path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        sess = data.get("session") or {}
        if sess.get("pid") and sess.get("start") is not None and P.process_start_time(sess["pid"]) == sess["start"]:
            return []   # сеанс жив (другая копия DKP OS с тем же профилем)
        killed = []
        for rec in data.get("processes") or []:
            pid, start, pgid = rec.get("pid"), rec.get("start_time"), rec.get("pgid")
            now = P.process_start_time(pid) if pid else None
            if now is not None and start not in (None, 0) and now == start:
                P.kill_tree(pid, pgid)
                killed.append(rec)
            elif now is None and pgid and P.os_name() != "windows" and P.posix_group_members(pgid):
                # процесса-лидера нет, а группа жива: её номер не мог достаться другому процессу
                P.kill_tree(0, pgid)
                killed.append(rec)
        return killed


REGISTRY = ProcessRegistry()
"""Общий реестр процессов приложения (оболочка задаёт файл учёта при запуске)."""


class ManagedProcess:
    """Дочерний процесс с управлением деревом и пределами ресурсов."""

    def __init__(self, popen: subprocess.Popen, entry: ProcEntry, registry: ProcessRegistry):
        self.popen, self.entry, self.registry = popen, entry, registry
        self.killed = False

    @property
    def pid(self) -> int:
        return self.popen.pid

    @classmethod
    def start(cls, argv, *, cwd=None, env=None, stdin=None, stdout=None, stderr=None, budget=None,
              owner: str = "", title: str = "", ai: bool = False, low_priority: bool = False,
              registry: ProcessRegistry | None = None, processes: int | None = None,
              preexec=None, stop=None) -> "ManagedProcess":
        registry = registry if registry is not None else REGISTRY
        memory = getattr(budget, "memory_mb", None) if budget is not None else None
        cpu = getattr(budget, "cpu_share", None) if budget is not None else None
        kw = dict(cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr)
        job = None
        if P.os_name() == "windows":
            job = P.win_job_create(memory, cpu, processes=processes)
            kw["creationflags"] = P.popen_flags(suspended=job is not None, low_priority=low_priority or bool(cpu))
        else:
            kw["start_new_session"] = True
            base = P.posix_child_setup(memory, nice=10 if (low_priority or cpu) else 0)
            if preexec is None:
                kw["preexec_fn"] = base
            else:                       # дополнительные ограничения (например, Landlock песочницы) — после базовых
                def chained(base=base, extra=preexec):
                    if base is not None:
                        base()
                    extra()
                kw["preexec_fn"] = chained
        try:
            popen = subprocess.Popen(argv, **kw)
        except OSError:
            if job:
                P.win_close_handle(job)
            raise
        if job is not None:
            handle = int(popen._handle)  # дескриптор процесса Windows (Popen хранит его сам)
            if not P.win_job_assign(job, process_handle=handle):
                P.win_close_handle(job)
                job = None
            P.win_resume_process(handle)
        entry = registry._add(ProcEntry(0, popen.pid, owner, title or os.path.basename(str(argv[0])), ai, "managed",
                                        start_time=P.process_start_time(popen.pid),
                                        pgid=popen.pid if P.os_name() != "windows" else None, job=job,
                                        stop=stop))   # остановка — с момента регистрации (DKP-BUG-018)
        return cls(popen, entry, registry)

    def alive_tree(self) -> bool:
        """Работает ли кто-то из дерева процессов (сам процесс или его потомки)."""
        if self.entry.job:
            n = P.win_job_active(self.entry.job)
            if n is not None:
                return n > 0
        if self.popen.poll() is None:
            return True
        if self.entry.pgid:
            return bool(P.posix_group_members(self.entry.pgid))
        return False

    def kill_tree(self, grace: float = GRACE_S) -> None:
        """Завершить процесс и всех потомков. POSIX: SIGTERM группе, через ``grace`` секунд — SIGKILL."""
        self.killed = True
        if self.entry.job:
            P.win_job_terminate(self.entry.job)
        elif P.os_name() == "windows":
            P.kill_tree(self.popen.pid)
        else:
            P.kill_tree(self.popen.pid, self.entry.pgid, graceful=True)
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and self.alive_tree():
                time.sleep(0.05)
            if self.alive_tree():
                P.kill_tree(self.popen.pid, self.entry.pgid)

    def close(self):
        """После завершения: убрать из учёта. Оставшиеся потомки завершаются (без сирот)."""
        if self.alive_tree() and self.popen.poll() is not None:
            self.kill_tree(grace=0.5)
        self.registry.forget(self.entry.id)
