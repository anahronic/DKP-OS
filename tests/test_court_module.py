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


# ---------------------------------------------------------------------- модуль DKP OS в отдельном процессе (COURT-F13)
COMMIT = "aad3e86ca293d61c7c6d3a0a05741d23676f0e18"


def _protocols_archive() -> bytes:
    """Архив репозитория протоколов в виде codeload: каталог, SHA256SUMS.txt, файлы протоколов."""
    import hashlib
    import io
    import tarfile
    files = {"Dikenocracy/Protocols/DKP-0-TEST.md": "# DKP-0 test protocol\n\nПроверочный текст протокола.\n"}
    sums = "".join(f"{hashlib.sha256(t.encode()).hexdigest()}  {p}\n" for p, t in files.items())
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in list(files.items()) + [("SHA256SUMS.txt", sums)]:
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"World-{COMMIT}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Response:
    def __init__(self, url, data):
        self.url, self._data, self.status, self.headers = url, io_bytes(data), 200, {"Content-Type": "application/gzip"}

    def geturl(self):
        return self.url

    def read(self, n=-1):
        return self._data.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def io_bytes(data):
    import io
    return io.BytesIO(data)


@pytest.fixture
def court_host(tmp_path, monkeypatch):
    from dkpreadeditor.core import module_host
    from dkpreadeditor.core.audit import AuditService
    from dkpreadeditor.core.commands import CommandRegistry
    from dkpreadeditor.core.events import EventBus
    from dkpreadeditor.core.host import build_host_services
    from dkpreadeditor.core.modules import ModuleManager
    from dkpreadeditor.core.processes import ProcessRegistry
    from dkpreadeditor.core.storage import StorageService
    fetched = []

    def transport(url, headers, timeout, check):
        fetched.append((url, headers.get("User-Agent")))
        if url == f"https://codeload.github.com/anahronic/World/tar.gz/{COMMIT}":
            return _Response(url, _protocols_archive())
        raise OSError("нет сети в тесте")
    monkeypatch.setattr(module_host, "urllib_transport", transport)
    base = Path(tempfile.mkdtemp(prefix="dkpm-"))          # короткие пути (предел Windows — 260 символов)
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(base / "audit", fsync=False)
    storage = StorageService(base / "data")
    from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
    secrets = SecretStore(base / "secrets", MemoryBackend(), audit=audit)
    sandbox = S.SandboxManager(base / "sb", audit=audit, registry=ProcessRegistry())
    if not sandbox.levels()[S.ISOLATED]:
        reasons = "; ".join(f"{c.backend}: {c.reason}" for c in sandbox.capabilities() if c.level == S.ISOLATED)
        if S.ISOLATED in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail(f"уровень isolated обязателен в этом окружении, но недоступен: {reasons}")
        pytest.skip(f"PLATFORM: уровень isolated недоступен: {reasons}")

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, audit=audit, granted=granted,
                                   secrets=secrets)
    mm = ModuleManager(base / "mm", bundled_root=ROOT / "modules", services_factory=factory, audit=audit,
                       process_host=module_host.ProcessModuleHost(sandbox))
    mm.discover()
    mm.test_secrets = secrets
    try:
        yield mm, reg, bus, sandbox, audit, storage, fetched
    finally:
        mm.deactivate_all()
        sandbox.stop_all("teardown")
        shutil.rmtree(base, ignore_errors=True)


@pytest.mark.timeout(600)
def test_court_runs_as_isolated_out_of_process_module(court_host):
    mm, reg, bus, sandbox, audit, storage, fetched = court_host
    info = mm.get("dkp-court").describe()
    assert info["isolation"] == "out-of-process" and info["state"] == "verified" and not info["enabled"]
    assert info["permissions"] == ["net.connect:knesset.gov.il", "net.connect:codeload.github.com", "secret.read",
                                   "secret.write", "ai.generate"]
    mm.enable("dkp-court", ["net.connect:codeload.github.com", "secret.read", "secret.write"])  # Кнессет не одобрен
    mm.activate("dkp-court")
    assert not any(m == "dkp_court" or m.startswith("dkp_court.") for m in sys.modules)   # не в процессе DKP OS
    [sess] = sandbox.active()
    assert sess["level"] == S.ISOLATED and sess["owner"] == "plugin:dkp-court"
    assert {c.id for c in reg.list()} >= {"court.status", "court.case_create", "court.legal_acquire"}

    status = reg.execute("court.status")
    assert status["data_dir"].startswith(str(Path(storage.data_dir("court"))))
    assert status["corpus"]["documents"] >= 1                         # проверенные факты поставщика
    # мастер-ключи дел — в хранилище секретов DKP OS, не в файле рядом с данными (COURT-F10)
    assert status["key_store"] == "dkp-secrets"
    assert mm.test_secrets.get("court.case_master_keys").startswith("DKPK2:")
    assert not (Path(status["data_dir"]) / ".master_key").exists()
    sources = {s["id"]: s for s in reg.execute("court.legal_sources")["sources"]}
    assert "не подтверждено" in sources["knesset-register"]["redistribution"]

    case = reg.execute("court.case_create", {"title": "Возврат залога",
                                             "description": "Арендодатель не вернул залог 5000 шекелей "
                                                            "после окончания аренды 01.03.2026."})
    cid = case["case_id"]
    assert [c["case_id"] for c in reg.execute("court.case_list")["cases"]] == [cid]
    assert reg.execute("court.case_analyze", {"case_id": cid})["case_id"] == cid
    from dkpreadeditor.core.commands import Caller, CommandError
    # материалы дел другим подсистемам и агентам автоматически не открываются (S-25 §8.1)
    for caller in (Caller("plugin", "dkp-ace", permissions=frozenset({"read", "write", "exec", "net"})),
                   Caller("agent", "assistant", permissions=frozenset({"read"}))):
        with pytest.raises(CommandError) as e:
            reg.execute("court.case_get", {"case_id": cid}, caller=caller)
        assert e.value.code == "permission_denied"
    assert reg.get("court.legal_acquire").permissions == frozenset({"read", "write", "net"})
    with pytest.raises(CommandError) as e:
        reg.execute("court.case_get", {"case_id": "CASE-0-0000"})
    assert e.value.code in ("permission_denied", "invalid_params", "failed")

    # данные — только по согласию и только с одобренного адреса; загружает DKP OS, не модуль
    with pytest.raises(CommandError):
        reg.execute("court.legal_acquire", {"source_id": "dkp-protocols", "consent": False})
    with pytest.raises(CommandError) as e:
        reg.execute("court.legal_acquire", {"source_id": "knesset-register", "consent": True})
    assert "не одобрен" in e.value.message and not fetched
    progress = []
    bus.subscribe("court.legal.progress", lambda ev: progress.append(ev.data))
    v = reg.execute("court.legal_acquire", {"source_id": "dkp-protocols", "consent": True})
    assert v["version"] and fetched == [(f"https://codeload.github.com/anahronic/World/tar.gz/{COMMIT}",
                                         module_host_ua())]
    assert progress and progress[0]["source"] == "dkp-protocols"
    refreshed = reg.execute("court.corpus_refresh")
    assert refreshed["assembled"]["sources"] == {"dkp-protocols": v["version"]}
    assert reg.execute("court.status")["provenance"]["kinds"]["protocols"]["source"] == "dkp-protocols"
    hits = reg.execute("court.search", {"query": "Проверочный"})
    assert any("DKP-0-TEST" in json_dumps(h) for h in hits["hits"])
    ops = [(r.operation, r.decision) for r in audit.query()]
    assert ("module.net.fetch", "allow") in ops and ("module.activate", "done") in ops

    # программа юридической валидации (S-25 §8.5): обезличенные дела, слепой прогноз, сравнение с решением
    import base64
    import json
    vcase = {"case_id": "V-1", "level": 4, "category": "deposit", "filing_date": "2026-04-01",
             "facts": "Арендодатель не вернул залог 5000 шекелей после окончания аренды.",
             "chronology": ["2026-03-01 конец аренды"], "claims": ["возврат залога"], "evidence_summary": "договор",
             "decision": {"verdict": "grant", "awarded_amount": 5000, "decision_date": "2026-06-01"}}
    blob = lambda d: base64.b64encode(json.dumps(d, ensure_ascii=False).encode()).decode()   # noqa: E731
    with pytest.raises(CommandError) as e:
        reg.execute("court.validation_import",
                    {"data": blob({"cases": [dict(vcase, facts="Истец ivan@example.com")]})})
    assert "не обезличено" in e.value.message and "ivan@example.com" not in e.value.message
    assert reg.execute("court.validation_import", {"data": blob({"cases": [vcase]})})["imported"] == 1
    assert reg.execute("court.validation_predict", {"n_runs": 3})["predicted"] == 1
    packet = reg.execute("court.validation_packet", {"case_id": "V-1"})
    assert "decision" not in json_dumps(packet["materials"]) and packet["status"] == "experimental"
    report = reg.execute("court.validation_report")
    assert report["status"] == "experimental" and report["levels"]["4"]["cases_scored"] == 1
    assert reg.execute("court.validation_reproduce", {"case_id": "V-1"})["reproducible"] is True
    assert reg.get("court.validation_report").permissions == frozenset({"read", "write"})

    # данные модуля переживают перезапуск
    mm.deactivate("dkp-court")
    assert sandbox.active() == [] and reg.get("court.status") is None
    mm.activate("dkp-court")
    assert [c["case_id"] for c in reg.execute("court.case_list")["cases"]] == [cid]
    st = reg.execute("court.validation_status")
    assert st["cases"] == 1 and st["predicted"] == 1 and st["chain"]["ok"]

    # ИИ — только через DKP OS (COURT-F15, S-25 §8.4): без права ai.generate — отказ; с правом — локальный ИИ
    # DKP-ACE (команда ace.generate), материалы дела — конфиденциально, ответ — предложение с происхождением
    assert reg.execute("court.ai_status")["ai_generate"] is False
    with pytest.raises(CommandError) as e:
        reg.execute("court.ai_propose", {"case_id": cid})
    assert "ai.generate" in e.value.message
    mm.deactivate("dkp-court")
    mm.enable("dkp-court", ["net.connect:codeload.github.com", "secret.read", "secret.write", "ai.generate"])
    mm.activate("dkp-court")
    with pytest.raises(CommandError) as e:
        reg.execute("court.ai_propose", {"case_id": cid})
    assert "DKP-ACE" in e.value.message                               # локальный ИИ не включён
    from dkpreadeditor.core.commands import Command
    seen = []
    proposal = {"assertions": [{"statement_id": "S1", "subject": "B", "action": "debt_denial", "negated": False,
                                "modality": "factual", "partial": False, "quoted": False, "amount": 5000}]}

    def generate(ctx, p):
        seen.append(dict(p))
        return {"answer": json.dumps(proposal), "cancelled": False,
                "provenance": {"provider": "ngram", "model": "m1", "seed": p.get("seed"), "external": False}}
    reg.register(Command("ace.generate", "gen", generate, params={"type": "object"}))
    try:
        r = reg.execute("court.ai_propose", {"case_id": cid, "seed": 5})
    finally:
        reg.unregister("ace.generate")
    assert r["validated"] is True and r["proposals"] == proposal and r["status"] == "experimental"
    assert r["provenance"] == {"provider": "ngram", "model": "m1", "seed": 5, "external": False}
    assert seen[-1]["allow_external"] is False and seen[-1]["seed"] == 5 and seen[-1]["prompt"]
    assert ("module.ai.generate", "allow") in [(x.operation, x.decision) for x in audit.query()]


def module_host_ua():
    from dkpreadeditor.core.module_host import FETCH_UA
    return FETCH_UA


def json_dumps(v):
    import json
    return json.dumps(v, ensure_ascii=False)
