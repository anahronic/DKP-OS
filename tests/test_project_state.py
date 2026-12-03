# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""PROJECT_STATE.json — единый источник состояния; сгенерированные сводки не должны расходиться с ним."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import project_state as ps  # noqa: E402

sys.path.pop(0)


def test_state_is_valid():
    assert ps.validate(ps.load()) == []


def test_generated_summaries_are_up_to_date():
    d = ps.load()
    for path, text in ps.outputs(d).items():
        assert path.exists(), f"{path} отсутствует: python tools/project_state.py render"
        assert path.read_text(encoding="utf-8") == text, \
            f"{path.name} устарел: python tools/project_state.py render"


@pytest.mark.parametrize("mutate,expected", [
    (lambda d: d["tasks"][0].update(status="PLANNED"), "недопустимый статус"),
    (lambda d: d["tasks"][0].update(id="DKP-XYZ-1"), "неверный формат"),
    (lambda d: d["tasks"][0]["depends_on"].append("DKP-DEV-999"), "не существует"),
    (lambda d: d["tasks"][0].pop("acceptance"), "нет поля acceptance"),
    (lambda d: d["tasks"][0].update(assignee="Кто-то"), "не в составе команды"),
])
def test_validation_catches_errors(mutate, expected):
    d = json.loads(json.dumps(ps.load()))
    mutate(d)
    assert any(expected in e for e in ps.validate(d))


def test_implemented_is_not_accepted():
    """Governance §5: IMPLEMENTED и ACCEPTED — разные статусы."""
    assert "IMPLEMENTED" in ps.STATUSES and "ACCEPTED" in ps.STATUSES
    assert "IMPLEMENTED" in ps.ACTIVE and "ACCEPTED" not in ps.ACTIVE


def test_record_tests_parses_junit(tmp_path, monkeypatch):
    junit = tmp_path / "r.xml"
    junit.write_text(
        '<testsuites><testsuite tests="4" failures="1" errors="0" skipped="2">'
        '<testcase name="a"/><testcase name="b"><failure message="x"/></testcase>'
        '<testcase name="c"><skipped type="pytest.xfail" message="x"/></testcase>'
        '<testcase name="d"><skipped type="pytest.skip" message="y"/></testcase>'
        '</testsuite></testsuites>', encoding="utf-8")
    state = tmp_path / "PROJECT_STATE.json"
    state.write_text(ps.STATE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(ps, "STATE", state)
    monkeypatch.setattr(ps, "OUT_STATE", tmp_path / "PROJECT_STATE.md")
    monkeypatch.setattr(ps, "OUT_TASKS", tmp_path / "TASK_REGISTRY.md")
    ps.main(["record-tests", str(junit), "--commit", "abc1234"])
    tr = json.loads(state.read_text(encoding="utf-8"))["last_test_summary"]
    assert (tr["total"], tr["passed"], tr["failed"], tr["xfailed"], tr["skipped"]) == (4, 1, 1, 1, 1)
    assert tr["commit"] == "abc1234"


def test_schema_v2_fields_required():
    d = json.loads(json.dumps(ps.load()))
    d.pop("next_action")
    d["last_verified_sha"] = "abc123"
    errs = ps.validate(d)
    assert any("next_action" in e for e in errs) and any("полным SHA" in e for e in errs)


def test_future_phases_are_registered_but_not_started():
    """MASTER_ROADMAP_GPT §4: фазы 3–10 заведены как задачи и не начаты преждевременно."""
    tasks = {t["id"]: t for t in ps.load()["tasks"]}
    for n in range(3, 11):
        t = tasks[f"DKP-DEV-{n:03d}"]
        assert t["status"] == "PROPOSED", (t["id"], t["status"])
    # Phase 2 начинается только после утверждения Phase 1 основателем (S-14, D-048)
    assert tasks["DKP-DEV-001"]["status"] == "ACCEPTED"
    # далее Phase 2 проходит реализацию и приёмку; ACCEPTED — только решением координатора и основателя
    assert tasks["DKP-DEV-002"]["status"] in ("APPROVED", "IN_PROGRESS", "IMPLEMENTED", "UNDER_REVIEW")
