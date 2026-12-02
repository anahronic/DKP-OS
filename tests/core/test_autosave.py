# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеллектуальное автосохранение (S-15): сроки, счётчик, повторы — на виртуальном времени."""
import json

import pytest

from dkpreadeditor.core.autosave import (ALERT, DRAFTED, FAILED, HIDDEN, SAVED, SKIPPED, WARN, AutoSaveManager,
                                         AutoSavePolicy, AutoSaveResult)
from dkpreadeditor.core.recovery import RecoveryStore


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def m():
    return AutoSaveManager(AutoSavePolicy(), clock=Clock())


def at(m, seconds_after_start):
    m.clock.t = 1000.0 + seconds_after_start


def test_policy_defaults_and_minutes():
    p = AutoSavePolicy()
    assert (p.show_after, p.alert_after, p.save_after) == (120, 240, 300)
    q = AutoSavePolicy.from_minutes(interval_min=10, show_after_min=3)
    assert (q.show_after, q.alert_after, q.save_after) == (180, 480, 600)
    assert AutoSavePolicy.from_minutes(interval_min=1, show_after_min=5).show_after == 60  # не позже сохранения


def test_counter_thresholds_and_first_change_only(m):
    m.observe("a", False)
    at(m, 3600)
    assert m.indicator("a").level == HIDDEN and m.due() == []      # без изменений — ничего
    at(m, 0)
    m.observe("a", True, revision=1)
    at(m, 119)
    m.observe("a", True, revision=2)                                 # новые правки не сбрасывают счётчик
    assert m.indicator("a").level == HIDDEN
    at(m, 120)
    ind = m.indicator("a")
    assert ind.level == WARN and ind.text == "02:00"
    at(m, 239)
    assert m.indicator("a").level == WARN
    at(m, 240)
    assert m.indicator("a").level == ALERT and m.due() == []
    at(m, 300)
    assert m.due() == ["a"]


def test_saved_resets_and_no_repeat_write(m):
    m.observe("a", True, 1)
    at(m, 300)
    calls = []
    res = m.tick(lambda k: (lambda: calls.append(k) or AutoSaveResult(SAVED)))
    assert res["a"].saved and calls == ["a"]
    m.observe("a", False, 1)
    at(m, 5000)
    assert m.indicator("a").level == HIDDEN and m.due() == []
    assert m.tick(lambda k: (lambda: calls.append(k) or AutoSaveResult(SAVED))) == {} and calls == ["a"]


def test_undo_to_saved_state_hides_counter(m):
    m.observe("a", True, 1)
    at(m, 200)
    assert m.indicator("a").level == WARN
    m.observe("a", False, 2)
    assert m.indicator("a").level == HIDDEN and not m.is_dirty("a")


def test_policy_refusal_is_not_retried_without_new_edits(m):
    m.observe("a", True, 7)
    at(m, 300)
    assert m.run("a", lambda: AutoSaveResult(DRAFTED, "формулы")).outcome == DRAFTED
    assert m.indicator("a").level == ALERT and m.indicator("a").note == "формулы"   # счётчик не сброшен
    at(m, 2000)
    assert m.due() == []                       # та же правка — повторной записи нет
    m.observe("a", True, 8)
    assert m.due() == ["a"]                    # новые правки после интервала — снова попытка


def test_failure_retries_and_keeps_counter(m):
    m.observe("a", True, 1)
    at(m, 300)
    assert m.run("a", lambda: (_ for _ in ()).throw(OSError("диск заполнен"))).outcome == FAILED
    assert m.indicator("a").level == ALERT and "диск" in m.indicator("a").note
    at(m, 330)
    assert m.due() == []
    at(m, 360)
    assert m.due() == ["a"]


def test_documents_are_independent(m):
    m.observe("a", True, 1)
    at(m, 200)
    m.observe("b", True, 1)
    at(m, 300)
    assert m.due() == ["a"]
    m.run("a", lambda: AutoSaveResult(SAVED))
    at(m, 499)
    assert m.due() == []
    at(m, 500)
    assert m.due() == ["b"]


def test_one_save_at_a_time_per_document(m):
    m.observe("a", True, 1)
    at(m, 300)
    inner = []

    def save():
        inner.append(m.run("a", lambda: AutoSaveResult(SAVED)))  # повторный вход во время записи
        return AutoSaveResult(SAVED)

    assert m.run("a", save).saved and inner == [None]


def test_disabled_autosave_keeps_counter(m):
    m.set_policy(AutoSavePolicy(enabled=False))
    m.observe("a", True, 1)
    at(m, 1000)
    assert m.due() == [] and m.indicator("a").level == ALERT
    m.set_policy(AutoSavePolicy(show_counter=False))
    assert m.indicator("a").level == HIDDEN and m.due() == ["a"]


def test_set_policy_recomputes_deadline(m):
    m.observe("a", True, 1)
    m.set_policy(AutoSavePolicy.from_minutes(interval_min=1, show_after_min=0))
    at(m, 60)
    assert m.due() == ["a"]


def test_result_validates_outcome():
    with pytest.raises(ValueError):
        AutoSaveResult("maybe")
    assert not AutoSaveResult(SKIPPED).saved


# ------------------------------------------------------------------ черновики восстановления
def test_recovery_write_skip_unchanged_and_remove(tmp_path):
    st = RecoveryStore(tmp_path, "s-1")
    assert st.write("d1", {"title": "А"}, "текст")
    f = tmp_path / "s-1" / "d1.json"
    mtime = f.stat().st_mtime_ns
    assert st.write("d1", {"title": "А"}, "текст") is False and f.stat().st_mtime_ns == mtime
    assert st.write("d1", {"title": "А"}, "текст 2")
    assert json.loads(f.read_text(encoding="utf-8"))["content"] == "текст 2"
    st.remove("d1")
    assert not f.exists() and st.drafts_of_session() == []
    with pytest.raises(ValueError):
        st.write("../x", {}, "")


def test_recovery_orphans_and_close(tmp_path):
    crashed = RecoveryStore(tmp_path, "s-old")
    crashed.write("d1", {"title": "Черновик", "studio": "text"}, "несохранённый текст")
    running = RecoveryStore(tmp_path, "s-run")
    running.write("d2", {"title": "Мой"}, "x")
    me = RecoveryStore(tmp_path, "s-me")
    alive = {"s-run"}
    drafts = me.orphaned(lambda d: d.name in alive)
    assert [(d.session, d.doc_id, d.content) for d in drafts] == [("s-old", "d1", "несохранённый текст")]
    with pytest.raises(ValueError):
        me.discard_session("s-me")
    me.discard_session("s-old")
    assert not (tmp_path / "s-old").exists() and (tmp_path / "s-run").exists()
    running.close()
    assert not (tmp_path / "s-run").exists()
