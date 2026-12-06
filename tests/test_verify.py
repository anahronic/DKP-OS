# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-INFRA-005 — целостность проверки и публикации (у координатора — DKP-INFRA-001).

Песочница: временный git-репозиторий с копией tools/verify.py, tools/secret_scan.py, хуком
.githooks/pre-push и отдельным bare-репозиторием в роли удалённого.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify as V  # noqa: E402

sys.path.pop(0)

PASSING = "def test_ok():\n    assert 1 + 1 == 2\n"
FAILING = "def test_artificially_failing():\n    assert False, 'искусственный провал'\n"


def git(repo, *args, check=True, env=None):
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env)
    if check:
        assert r.returncode == 0, r.stderr
    return r


def run_verify(repo, *args):
    env = dict(os.environ, DKP_PYTHON=sys.executable, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(repo / "tools" / "verify.py"), "--root", str(repo), *args],
                          cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


def remote_ref(remote, ref):
    out = git(remote, "show-ref", "--verify", "--hash", ref, check=False)
    return out.stdout.strip() if out.returncode == 0 else None


@pytest.fixture
def sandbox(tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    repo = tmp_path / "work"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "test")
    (repo / "tools").mkdir()
    for f in ("verify.py", "secret_scan.py"):
        shutil.copy(ROOT / "tools" / f, repo / "tools" / f)
    (repo / ".githooks").mkdir()
    shutil.copy(ROOT / ".githooks" / "pre-push", repo / ".githooks" / "pre-push")
    (repo / "pytest.ini").write_text("[pytest]\ntestpaths = tests\nxfail_strict = false\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text(PASSING, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "remote", "add", "origin", str(remote))
    assert run_verify(repo, "install-hooks").returncode == 0
    return repo, remote


def commit_test(repo, body, msg):
    (repo / "tests" / "test_x.py").write_text(body, encoding="utf-8")
    git(repo, "commit", "-qam", msg)


# ---------------------------------------------------------------- анализ прогона
def test_summary_parsing_and_verdict():
    s = V.parse_summary("....\n=== 3 passed, 1 failed, 2 errors, 1 xpassed, 4 deselected in 1.0s ===")
    assert (s["passed"], s["failed"], s["errors"], s["xpassed"], s["deselected"]) == (3, 1, 2, 1, 4)
    clean = {"tests": 3, "failures": 0, "errors": 0, "skipped": 0, "skip_reasons": []}
    ok = V.parse_summary("3 passed in 0.1s")
    assert V.verdict(0, ok, clean, False) == []
    assert any("код завершения" in p for p in V.verdict(1, ok, clean, False))
    assert any("xpassed" in p for p in V.verdict(0, V.parse_summary("3 passed, 1 xpassed"), clean, False))
    assert any("ни одного" in p for p in V.verdict(0, V.parse_summary("no tests ran"), clean, False))
    # итог не теряется, если после него при завершении процесса печатаются сообщения фоновых потоков
    noisy = V.parse_summary("== 1472 passed, 10 skipped in 600.1s ==\n" + "\n".join(f"thread {i}" for i in range(9)))
    assert noisy["passed"] == 1472 and noisy["skipped"] == 10
    skipped = dict(clean, skipped=1, skip_reasons=["t::a: no tool"])
    assert any("пропуск" in p for p in V.verdict(0, ok, skipped, False))
    assert V.verdict(0, ok, skipped, True) == []


# ---------------------------------------------------------------- п. 9: провал блокирует публикацию
def test_artificially_failing_test_blocks_publication(sandbox):
    repo, remote = sandbox
    commit_test(repo, FAILING, "broken")
    r = run_verify(repo, "tests", "--scope", "full")
    assert r.returncode != 0 and "ПРОВЕРКА НЕ ПРОЙДЕНА" in r.stdout, r.stdout + r.stderr
    p = run_verify(repo, "publish", "--branch", "phase-x", "--no-ci-check")
    assert p.returncode != 0 and "не пройдена" in p.stderr, p.stderr
    assert remote_ref(remote, "refs/heads/phase-x") is None          # на удалённом ничего не появилось


def test_masked_pipeline_does_not_fool_the_tool(sandbox):
    """Конвейер `pytest | tail` возвращает код tail; инструмент смотрит на код pytest и отчёт."""
    repo, _ = sandbox
    commit_test(repo, FAILING, "broken")
    shell = shutil.which("bash") or shutil.which("sh")
    if shell:
        masked = subprocess.run([shell, "-c", f'"{Path(sys.executable).as_posix()}" -m pytest -q | tail -1'],
                                cwd=repo, capture_output=True, text=True)
        assert masked.returncode == 0          # именно эта ловушка: провал скрыт конвейером
    assert run_verify(repo, "tests").returncode != 0


def test_unverified_and_dirty_commits_cannot_be_published(sandbox):
    repo, remote = sandbox
    p = run_verify(repo, "publish", "--branch", "phase-x", "--no-ci-check")
    assert p.returncode != 0 and "не проверен" in p.stderr               # проверки не было
    (repo / "tests" / "test_x.py").write_text(PASSING + "\n# edit\n", encoding="utf-8")
    r = run_verify(repo, "tests")
    assert "ИЗМЕНЕНА" in r.stdout                                          # запись не сохранена
    p = run_verify(repo, "publish", "--branch", "phase-x", "--no-ci-check")
    assert p.returncode != 0
    assert remote_ref(remote, "refs/heads/phase-x") is None


def test_verified_commit_is_published_and_remote_checked(sandbox):
    repo, remote = sandbox
    assert run_verify(repo, "tests").returncode == 0
    p = run_verify(repo, "publish", "--branch", "phase-x", "--no-ci-check")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert p.returncode == 0 and "проверено ls-remote" in p.stdout, p.stderr
    assert remote_ref(remote, "refs/heads/phase-x") == head


def test_unexpected_pass_blocks(sandbox):
    repo, remote = sandbox
    commit_test(repo, "import pytest\n\n@pytest.mark.xfail(strict=False)\ndef test_x():\n    assert True\n\n"
                + PASSING, "xpass")
    r = run_verify(repo, "tests")
    assert r.returncode != 0 and "xpassed" in r.stdout


# ---------------------------------------------------------------- стабильная ветка и хук
def test_hook_blocks_direct_push_to_main(sandbox):
    repo, remote = sandbox
    assert run_verify(repo, "tests").returncode == 0
    env = dict(os.environ, DKP_PYTHON=sys.executable)
    r = git(repo, "push", "origin", "HEAD:refs/heads/main", check=False, env=env)
    assert r.returncode != 0 and "ОТКЛОНЕНО" in r.stderr, r.stderr
    assert remote_ref(remote, "refs/heads/main") is None


def test_main_requires_acceptance_and_full_scope_without_skips(sandbox):
    """В main — только изменения, прошедшие приёмку (решение основателя 2026-12-01), с полной проверкой."""
    repo, remote = sandbox
    assert run_verify(repo, "tests", "--scope", "full").returncode == 0
    p = run_verify(repo, "publish", "--branch", "main", "--no-ci-check")
    assert p.returncode != 0 and "приёмку" in p.stderr                    # без файла приёмки
    (repo / "ACCEPTANCE.md").write_text("Phase X: UNDER_REVIEW\n", encoding="utf-8")
    git(repo, "add", "ACCEPTANCE.md")
    git(repo, "commit", "-qm", "review pending")
    assert run_verify(repo, "tests", "--scope", "full").returncode == 0
    p = run_verify(repo, "publish", "--branch", "main", "--no-ci-check", "--acceptance", "ACCEPTANCE.md")
    assert p.returncode != 0 and "приёмку" in p.stderr                    # приёмки ещё нет
    (repo / "ACCEPTANCE.md").write_text("Phase X: ACCEPTED (Level 2, Level 3, founder)\n", encoding="utf-8")
    git(repo, "commit", "-qam", "accepted")
    assert run_verify(repo, "tests", "--scope", "fast").returncode == 0
    p = run_verify(repo, "publish", "--branch", "main", "--no-ci-check", "--acceptance", "ACCEPTANCE.md")
    assert p.returncode != 0 and "полная проверка" in p.stderr
    assert run_verify(repo, "tests", "--scope", "full").returncode == 0
    p = run_verify(repo, "publish", "--branch", "main", "--no-ci-check", "--acceptance", "ACCEPTANCE.md")
    assert p.returncode == 0, p.stderr
    assert remote_ref(remote, "refs/heads/main") == git(repo, "rev-parse", "HEAD").stdout.strip()


def test_server_side_protection_report():
    """Локальный хук — не единственная защита main: наличие правил на GitHub проверяется."""
    def fake(state, rules):
        return lambda url: state if "/branches/" in url and "/rules/" not in url else rules

    bare = V.server_protection("o/r", fetch=fake({"protected": False}, []))
    assert bare == {"protected": False, "rules": []}
    assert V.protection_problems(bare) and "не настроена" in V.protection_problems(bare)[0]
    partial = V.server_protection("o/r", fetch=fake({"protected": True}, [{"type": "deletion"}]))
    assert "pull_request" in V.protection_problems(partial)[0]
    full = [{"type": t} for t in ("deletion", "non_fast_forward", "pull_request", "required_status_checks")]
    assert V.protection_problems(V.server_protection("o/r", fetch=fake({"protected": True}, full))) == []


def test_rulesets_match_ci_jobs():
    """Обязательные проверки в наборе правил совпадают с именами задач CI."""
    import json
    rs = json.loads((ROOT / ".github" / "rulesets" / "main-protection.json").read_text(encoding="utf-8"))
    types = {r["type"] for r in rs["rules"]}
    assert V.REQUIRED_SERVER_RULES <= types
    checks = next(r for r in rs["rules"] if r["type"] == "required_status_checks")
    contexts = {c["context"] for c in checks["parameters"]["required_status_checks"]}
    wf = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "name: ${{ matrix.os }} / Python 3.12" in wf and "os: [windows-latest, ubuntu-latest]" in wf
    assert contexts == {"windows-latest / Python 3.12", "ubuntu-latest / Python 3.12"}
    assert rs["bypass_actors"] == []                                      # правила действуют и для агентов


def test_hook_blocks_force_push_and_deletion(sandbox):
    repo, remote = sandbox
    assert run_verify(repo, "tests").returncode == 0
    assert run_verify(repo, "publish", "--branch", "phase-x", "--no-ci-check").returncode == 0
    env = dict(os.environ, DKP_PYTHON=sys.executable)
    git(repo, "commit", "-q", "--amend", "-m", "rewritten")                # переписанная история
    r = git(repo, "push", "--force", "origin", "HEAD:refs/heads/phase-x", check=False, env=env)
    assert r.returncode != 0 and "non-fast-forward" in r.stderr
    git(repo, "tag", "-a", "v9.9.9", "-m", "x")
    r = git(repo, "push", "origin", "refs/tags/v9.9.9", check=False, env=env)
    assert r.returncode != 0 and "после приёмки" in r.stderr


def test_stable_tag_requires_acceptance_file(sandbox):
    repo, remote = sandbox
    assert run_verify(repo, "tests").returncode == 0
    r = run_verify(repo, "release-tag", "--tag", "v1.0.0")
    assert r.returncode != 0 and "приёмки" in r.stderr
    (repo / "ACCEPTANCE.md").write_text("Приёмка v1.0.0: Level 1/2/3, решение основателя.\n", encoding="utf-8")
    git(repo, "add", "ACCEPTANCE.md")
    git(repo, "commit", "-qm", "acceptance")
    assert run_verify(repo, "tests").returncode == 0
    r = run_verify(repo, "release-tag", "--tag", "v1.0.0", "--acceptance", "ACCEPTANCE.md")
    assert r.returncode == 0, r.stderr
    assert remote_ref(remote, "refs/tags/v1.0.0") is not None
    r = run_verify(repo, "release-tag", "--tag", "v1.0.1-rc.1")
    assert r.returncode == 0, r.stderr                                       # кандидат — без приёмки


def test_secret_in_outgoing_commit_blocks_publication(sandbox):
    repo, remote = sandbox
    (repo / "notes.md").write_text("key " + "AKIA" + "ABCDEFGHIJKLMNOP" + "\n", encoding="utf-8")
    git(repo, "add", "notes.md")
    git(repo, "commit", "-qm", "notes")
    assert run_verify(repo, "tests").returncode == 0
    p = run_verify(repo, "publish", "--branch", "phase-x", "--no-ci-check")
    assert p.returncode != 0 and "секреты" in p.stderr
    assert remote_ref(remote, "refs/heads/phase-x") is None


def test_platform_capability_skips_are_reported_but_do_not_block(tmp_path):
    """Пропуск «нет возможности ОС» (причина PLATFORM:) виден отдельно и не блокирует; любой другой
    пропуск блокирует как раньше."""
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuites><testsuite tests="3" failures="0" errors="0" skipped="2">'
        '<testcase classname="t" name="ok"/>'
        '<testcase classname="t" name="link"><skipped type="pytest.skip" message="PLATFORM: no symlinks"/></testcase>'
        '<testcase classname="t" name="other"><skipped type="pytest.skip" message="no tool"/></testcase>'
        '</testsuite></testsuites>', encoding="utf-8")
    jr = V.parse_junit(junit)
    assert jr["platform_skips"] == ["t::link: PLATFORM: no symlinks"]
    assert jr["skip_reasons"] == ["t::other: no tool"]
    ok = V.parse_summary("1 passed, 2 skipped in 0.1s")
    assert any("пропуск" in p for p in V.verdict(0, ok, jr, False))           # обычный пропуск блокирует
    jr["skip_reasons"] = []
    assert V.verdict(0, ok, jr, False) == []                                    # платформенный — нет


def test_ci_annotate_summary_lists_skips(tmp_path, capsys):
    # итог в аннотации CI показывает, что пропущенные в Windows тесты выполнены на Linux (D-039)
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import ci_annotate
    finally:
        sys.path.pop(0)
    x = tmp_path / "j.xml"
    x.write_text('<testsuite><testcase classname="a" name="ok"/>'
                 '<testcase classname="a" name="sym"><skipped message="PLATFORM: symlinks"/></testcase>'
                 '<testcase classname="a" name="xf"><skipped type="pytest.xfail" message="x"/></testcase>'
                 '<testcase classname="a" name="bad"><failure message="boom"/></testcase></testsuite>',
                 encoding="utf-8")
    assert ci_annotate.main(str(x)) == 0
    out = capsys.readouterr().out
    assert "::error title=failure: a::bad::boom" in out
    assert "::notice title=Test summary" in out
    assert "4 tests, 1 passed, 1 failing, 1 xfailed, 1 skipped" in out
    assert "a::sym: PLATFORM: symlinks" in out
