# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Журнал агентных операций: независимая от панели запись того, что делал агент и что решил пользователь.

Одна строка JSON на событие, отдельный файл на день (``<профиль>/agents/journal/ГГГГ-ММ-ДД.jsonl``):
начало и конец хода (поставщик, папка, задание, режим, модель, снимок папки), вызовы инструментов,
запросы разрешений и решения, изменённые файлы, откаты. Журнал только дописывается; файлы старше
``KEEP_DAYS`` удаляются. Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import os
import threading
import time

from ..core.redaction import scrub

KEEP_DAYS = 90
MAX_FIELD = 4000   # длинные значения (тексты команд, вывод) сокращаются


def _cut(value):
    if isinstance(value, str):
        value = scrub(value)                  # значения секретов из хранилища — «***»
        return value[:MAX_FIELD] + "…" if len(value) > MAX_FIELD else value
    if isinstance(value, dict):
        return {k: _cut(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_cut(v) for v in value[:200]]
    return value


class AgentJournal:
    def __init__(self, directory):
        self.dir = os.path.abspath(directory)
        self._lock = threading.Lock()
        self._pruned = False

    def path_for(self, t=None):
        return os.path.join(self.dir, time.strftime("%Y-%m-%d", time.localtime(t)) + ".jsonl")

    def write(self, kind, **data):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, **_cut(data)}
        line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            os.makedirs(self.dir, exist_ok=True)
            with open(self.path_for(), "a", encoding="utf-8", newline="\n") as f:  # только дописывание
                f.write(line)
            if not self._pruned:
                self._pruned = True
                self.prune()
        return rec

    def read(self, day_path=None):
        path = day_path or self.path_for()
        out = []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        return out

    def days(self):
        try:
            return sorted((n for n in os.listdir(self.dir) if n.endswith(".jsonl")), reverse=True)
        except OSError:
            return []

    def prune(self, keep_days=KEEP_DAYS):
        limit = time.time() - keep_days * 86400
        for name in self.days():
            p = os.path.join(self.dir, name)
            try:
                if os.path.getmtime(p) < limit:
                    os.remove(p)
            except OSError:
                pass
