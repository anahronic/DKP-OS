# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP Court (2Q): набор тестов модуля — только в изолированной среде Sandbox Manager.

DKP Court — исходная реализация поставщика (Z.ai). До приёмки её код и тесты в процессе DKP OS не
выполняются (S-26: тесты недоверенных проектов — только при необходимом уровне изоляции). Набор
копируется в сеанс песочницы уровня «изолированная среда» (нет сети, файлов пользователя, хранилища
секретов) вместе с корпусом законодательства (``tools/court_corpus.py prepare``). Результат разбирается
по отчёту JUnit: провал любого теста Court — провал здесь; пропуски допустимы только с причиной ``PLATFORM:``.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from dkpreadeditor.core import sandbox as S

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "modules" / "dkp-court"
MIN_TESTS = 350          # меньше — набор собрался не полностью
HINT = "нет корпуса законодательства DKP Court: выполните `python tools/court_corpus.py prepare`"


def corpus_dir() -> Path | None:
    p = Path(os.environ.get("DKP_COURT_CORPUS") or ROOT / ".court-data" / "corpus")
    return p if (p / "register").is_dir() else None


def parse_junit(path: Path) -> dict:
    out = {"tests": 0, "failed": [], "platform_skips": [], "other_skips": []}
    for case in ET.parse(path).getroot().iter("testcase"):
        out["tests"] += 1
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        if case.find("failure") is not None or case.find("error") is not None:
            node = case.find("failure") if case.find("failure") is not None else case.find("error")
            out["failed"].append(f"{name}: {(node.get('message') or '')[:300]}")
        for sk in case.findall("skipped"):
            msg = sk.get("message") or ""
            (out["platform_skips"] if "PLATFORM:" in msg else out["other_skips"]).append(f"{name}: {msg[:200]}")
    return out


@pytest.mark.timeout(1500)
def test_court_suite_passes_in_isolated_sandbox():
    corpus = corpus_dir()
    if corpus is None:
        pytest.fail(HINT, pytrace=False)
    # короткий базовый каталог: внутри сеанса тесты Court создают глубокие пути (версии данных), а предел
    # длины пути Windows — 260 символов
    base = Path(tempfile.mkdtemp(prefix="dkpc-"))
    try:
        _run_suite(base, corpus)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _run_suite(tmp_path: Path, corpus: Path):
    stage = tmp_path / "court"
    shutil.copytree(MODULE, stage, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    shutil.copytree(corpus, stage / "corpus")
    manager = S.SandboxManager(tmp_path / "sbx")
    env = (("DKP_COURT_TESTS_ISOLATED", "1"), ("DKP_COURT_CORPUS", "corpus"), ("PYTHONUTF8", "1"))
    profile = S.Profile("dkp-court-tests", S.ISOLATED,
                        S.Limits(wall_seconds=1400, memory_mb=6144, processes=64, output_bytes=8_000_000),
                        runtime=S.python_runtime(), inputs=((str(stage), "."),), env=env)
    argv = [S.python_executable(), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
            "--timeout=300", "--junitxml=court-junit.xml", "dkp_court_tests"]
    res = manager.run(profile, argv, owner="dkp-os:tests", title="DKP Court: тесты модуля",
                      outputs=("court-junit.xml",), output_dest=tmp_path / "out")
    tail = (res.stdout[-3000:] + "\n" + res.stderr[-2000:]).strip()
    assert res.status in ("finished", "failed"), f"песочница: {res.status}: {res.reason}\n{tail}"
    assert res.level == S.ISOLATED, res.level
    report = tmp_path / "out" / "court-junit.xml"
    assert report.is_file(), f"набор Court не дал отчёта (код {res.exit_code})\n{tail}"
    rep = parse_junit(report)
    assert not rep["failed"], "провалы тестов DKP Court:\n" + "\n".join(rep["failed"]) + "\n" + tail
    assert not rep["other_skips"], "пропуски без причины PLATFORM:\n" + "\n".join(rep["other_skips"])
    assert rep["tests"] >= MIN_TESTS, f"собрано тестов Court: {rep['tests']} (< {MIN_TESTS})\n{tail}"
    assert res.exit_code == 0, tail
    for s in rep["platform_skips"]:
        print("пропуск Court (PLATFORM):", s)


def test_court_suite_refuses_to_run_outside_isolation():
    """Прямой запуск pytest по тестам Court отклоняется до импорта кода поставщика."""
    env = {k: v for k, v in os.environ.items() if k != "DKP_COURT_TESTS_ISOLATED"}
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
                        str(MODULE / "dkp_court_tests" / "test_corpus.py")],
                       cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120)
    assert r.returncode == 4, r.stdout[-2000:] + r.stderr[-2000:]
    assert "только в изолированной среде" in r.stdout + r.stderr


def test_court_corpus_tool_pins_fixture_statutes():
    """Тексты законов для тестов закреплены контрольными суммами: подменённый файл корпус не соберёт."""
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import court_corpus
    finally:
        sys.path.remove(str(ROOT / "tools"))
    files = court_corpus.fixture_files()
    assert [f.name for f in files] == sorted(court_corpus.FIXTURE_SHA256)
    assert court_corpus.DEFAULT_DEST == ROOT / ".court-data"


def test_parse_junit_classifies_results(tmp_path):
    p = tmp_path / "j.xml"
    p.write_text('<testsuites><testsuite>'
                 '<testcase classname="a" name="ok"/>'
                 '<testcase classname="a" name="bad"><failure message="boom"/></testcase>'
                 '<testcase classname="a" name="plat"><skipped message="PLATFORM: posix"/></testcase>'
                 '<testcase classname="a" name="other"><skipped message="no reason"/></testcase>'
                 '</testsuite></testsuites>', encoding="utf-8")
    rep = parse_junit(p)
    assert rep["tests"] == 4 and rep["failed"] == ["a::bad: boom"]
    assert len(rep["platform_skips"]) == 1 and len(rep["other_skips"]) == 1
