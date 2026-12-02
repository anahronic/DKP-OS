# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеллектуальное автосохранение — общая подсистема DKP OS (ТЗ S-15).

Для каждого редактируемого документа независимо:

* при открытии счётчик не запущен; первое несохранённое изменение запускает его, следующие
  изменения его не сбрасывают;
* через ``show_after`` (2 мин) счётчик «Без сохранения: MM:SS» показывается жёлтым, через
  ``alert_after`` (80 % срока, 4 мин) — красным;
* через ``save_after`` (5 мин) выполняется автосохранение, если изменения ещё не сохранены;
* успешное сохранение (ручное или автоматическое) или возврат к сохранённому состоянию обнуляет и
  скрывает счётчик.

Модуль знает только состояние «есть несохранённые изменения» (dirty) и номер правки документа —
содержимое он не читает. Как сохранять, решает студия: адаптер возвращает ``AutoSaveResult``.
Если сохранение невозможно без вопроса пользователю или грозит потерей данных (подписанный PDF,
формулы Word, документ без имени), адаптер не сохраняет, а при возможности пишет черновик
восстановления (``core/recovery.py``). Время задаётся функцией ``clock`` — в тестах виртуальное.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

SAVED = "saved"        # документ записан, счётчик сбрасывается
DRAFTED = "drafted"    # записан только черновик восстановления; документ остаётся несохранённым
SKIPPED = "skipped"    # автосохранение недопустимо (нужно подтверждение, нет имени и т. п.)
FAILED = "failed"      # ошибка записи; пользователь получает уведомление
OUTCOMES = (SAVED, DRAFTED, SKIPPED, FAILED)

HIDDEN, WARN, ALERT = "hidden", "warn", "alert"


@dataclass(frozen=True)
class AutoSaveResult:
    outcome: str
    reason: str = ""

    def __post_init__(self):
        if self.outcome not in OUTCOMES:
            raise ValueError(f"неизвестный исход автосохранения: {self.outcome!r}")

    @property
    def saved(self) -> bool:
        return self.outcome == SAVED


@dataclass(frozen=True)
class AutoSavePolicy:
    enabled: bool = True
    save_after: float = 300.0      # секунд от первого несохранённого изменения
    show_after: float = 120.0      # когда показывать счётчик
    show_counter: bool = True
    retry_after: float = 60.0      # повтор после ошибки записи

    @property
    def alert_after(self) -> float:
        """Красный цвет — на 80 % срока (4 из 5 минут), но не раньше появления счётчика."""
        return max(self.show_after, 0.8 * self.save_after)

    @classmethod
    def from_minutes(cls, enabled=True, interval_min=5, show_after_min=2, show_counter=True):
        save_after = max(1, int(interval_min)) * 60.0
        show_after = min(max(0, int(show_after_min)) * 60.0, save_after)
        return cls(enabled=bool(enabled), save_after=save_after, show_after=show_after,
                   show_counter=bool(show_counter))


@dataclass
class _Doc:
    dirty_since: float | None = None
    next_attempt: float | None = None
    attempted_revision: object = None   # правка, для которой сохранение уже пробовали (без повтора)
    revision: object = None
    saving: bool = False
    last: AutoSaveResult | None = None


@dataclass
class Indicator:
    level: str                 # HIDDEN / WARN / ALERT
    elapsed: float = 0.0
    note: str = ""             # почему автосохранение не выполнено (для подсказки)

    @property
    def text(self) -> str:
        s = int(self.elapsed)
        return f"{s // 60:02d}:{s % 60:02d}"


@dataclass
class AutoSaveManager:
    policy: AutoSavePolicy = field(default_factory=AutoSavePolicy)
    clock: object = time.monotonic
    _docs: dict = field(default_factory=dict)

    def set_policy(self, policy: AutoSavePolicy) -> None:
        """Новые настройки действуют сразу: срок сохранения пересчитывается от первого изменения."""
        self.policy = policy
        for d in self._docs.values():
            if d.dirty_since is not None and d.last is None:
                d.next_attempt = d.dirty_since + policy.save_after

    # ------------------------------------------------------------ состояние документов
    def observe(self, key, dirty: bool, revision=None) -> None:
        """Сообщить состояние документа (по сигналу «изменён» или при опросе флага)."""
        d = self._docs.setdefault(key, _Doc())
        d.revision = revision
        if not dirty:
            d.dirty_since = d.next_attempt = d.attempted_revision = None
            d.last = None
        elif d.dirty_since is None:
            d.dirty_since = self.clock()
            d.next_attempt = d.dirty_since + self.policy.save_after

    def forget(self, key) -> None:
        self._docs.pop(key, None)

    def keys(self):
        return list(self._docs)

    def is_dirty(self, key) -> bool:
        d = self._docs.get(key)
        return bool(d and d.dirty_since is not None)

    # ------------------------------------------------------------ автосохранение
    def due(self) -> list:
        """Документы, которые пора сохранить. Не повторяет попытку для той же правки документа,
        если прошлая закончилась отказом политики (SKIPPED/DRAFTED) — повторная запись без изменений
        не выполняется."""
        if not self.policy.enabled:
            return []
        now = self.clock()
        out = []
        for key, d in self._docs.items():
            if d.dirty_since is None or d.saving or d.next_attempt is None or now < d.next_attempt:
                continue
            if d.last is not None and d.last.outcome in (SKIPPED, DRAFTED) and d.revision == d.attempted_revision:
                continue
            out.append(key)
        return out

    def run(self, key, save) -> AutoSaveResult | None:
        """Выполнить сохранение документа функцией ``save() -> AutoSaveResult``. Одновременно для
        одного документа выполняется не больше одной операции."""
        d = self._docs.get(key)
        if d is None or d.saving or d.dirty_since is None:
            return None
        d.saving = True
        try:
            try:
                res = save()
            except Exception as e:  # адаптер студии не должен ронять оболочку
                res = AutoSaveResult(FAILED, str(e))
            if not isinstance(res, AutoSaveResult):
                res = AutoSaveResult(SAVED if res else FAILED)
        finally:
            d.saving = False
        now = self.clock()
        d.last = res
        d.attempted_revision = d.revision
        if res.outcome == SAVED:
            d.dirty_since = d.next_attempt = d.attempted_revision = None
        elif res.outcome == FAILED:
            d.next_attempt = now + self.policy.retry_after
        else:  # SKIPPED / DRAFTED: снова — после новых правок, не чаще интервала
            d.next_attempt = now + self.policy.save_after
        return res

    def tick(self, save_for) -> dict:
        """Сохранить все документы, которым пора. ``save_for(key)`` возвращает функцию сохранения
        или None (документ больше не существует)."""
        results = {}
        for key in self.due():
            fn = save_for(key)
            if fn is None:
                self.forget(key)
                continue
            results[key] = self.run(key, fn)
        return results

    # ------------------------------------------------------------ индикатор
    def indicator(self, key) -> Indicator:
        d = self._docs.get(key)
        if d is None or d.dirty_since is None or not self.policy.show_counter:
            return Indicator(HIDDEN)
        elapsed = max(0.0, self.clock() - d.dirty_since)
        note = d.last.reason if d.last is not None and not d.last.saved else ""
        if elapsed < self.policy.show_after:
            return Indicator(HIDDEN, elapsed, note)
        return Indicator(ALERT if elapsed >= self.policy.alert_after else WARN, elapsed, note)
