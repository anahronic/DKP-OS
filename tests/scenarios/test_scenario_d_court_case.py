# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий D (S-25 §10): «Пользователь создаёт экспериментальное судебное дело, импортирует материалы,
запускает разрешённый анализ и получает воспроизводимый результат с нормативными ссылками и указанием
неопределённости».

DKP Court включён в DKP OS и исполняется только отдельным процессом в изолированной среде (S-26). Правовые
данные получает пользователь (``tools/court_corpus.py prepare`` — реестр Кнессета и тексты законов) и
импортирует их в Court командой DKP OS; в репозитории их нет (S-26: данные отдельно от кода). Материалы дела
открыты только пользователю; ссылки на нормы проверяются по корпусу; где данных для надёжного прогноза мало,
Court отказывает в прогнозе и называет причину."""
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from dkpreadeditor.core import sandbox as S
from dkpreadeditor.core.commands import USER, Caller, CommandError

from scenario_helpers import MODULES, require_isolated

ROOT = Path(__file__).resolve().parents[2]
STATUTES = MODULES / "dkp-court" / "dkp_court_tests" / "fixtures" / "statutes"
HINT = "нет корпуса законодательства DKP Court: выполните `python tools/court_corpus.py prepare`"
CLAIM = "Арендодатель не вернул залог 5000 шекелей после окончания аренды 01.03.2026."
LEASE = "Залог 5000 шекелей возвращается арендатору в течение 60 дней после окончания аренды."
LETTER = "15.05.2026 арендатор письменно потребовал вернуть залог; ответа не было."


def register_dir() -> Path:
    p = Path(os.environ.get("DKP_COURT_CORPUS") or ROOT / ".court-data" / "corpus") / "register"
    if not p.is_dir():
        pytest.fail(HINT, pytrace=False)
    return p


def payload(paths) -> list:
    return [{"name": p.name, "data": base64.b64encode(p.read_bytes()).decode()} for p in sorted(paths)]


def content(report: dict) -> dict:
    """Содержание отчёта без времени выпуска и печати."""
    return {k: v for k, v in report.items() if k not in ("generated_at", "report_digest")}


def digest_ok(report: dict) -> bool:
    body = {k: v for k, v in report.items() if k != "report_digest"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest() == report["report_digest"]


@pytest.mark.timeout(900)
def test_experimental_court_case_reproducible_with_norms_and_uncertainty(dkp):
    require_isolated(dkp)
    register = register_dir()
    reg = dkp.reg
    dkp.mm.enable("dkp-court", ["secret.read", "secret.write"])          # без сети: данные импортирует пользователь
    assert dkp.mm.activate("dkp-court")["state"] == "active"
    assert not any(m == "dkp_court" or m.startswith("dkp_court.") for m in sys.modules)
    [sess] = dkp.sandbox.active()
    assert sess["level"] == S.ISOLATED and sess["owner"] == "plugin:dkp-court"

    # 1. правовые данные, полученные пользователем, — импорт и сборка корпуса
    texts = reg.execute("court.legal_import", {"source_id": "knesset-texts",
                                               "files": payload(STATUTES.glob("*.pdf"))}, caller=USER)
    regs = reg.execute("court.legal_import", {"source_id": "knesset-register",
                                              "files": payload(p for p in register.iterdir() if p.is_file())},
                       caller=USER)
    assert texts["method"] == regs["method"] == "local"
    built = reg.execute("court.corpus_refresh", {}, caller=USER)
    assert built["assembled"]["sources"] == {"knesset-register": regs["version"], "knesset-texts": texts["version"]}
    assert reg.execute("court.status", {}, caller=USER)["corpus"]["documents"] > 1000

    # 2. дело и его материалы
    case = reg.execute("court.case_create", {"title": "Возврат залога", "description": CLAIM}, caller=USER)
    cid = case["case_id"]
    assert case["screening"]["injection_risk"] is False
    evidence = [reg.execute("court.evidence_add", {"case_id": cid, "kind": kind, "title": title,
                                                   "content_text": text}, caller=USER)
                for kind, title, text in (("contract", "Договор аренды", LEASE),
                                          ("correspondence", "Требование о возврате", LETTER))]
    for ev, text in zip(evidence, (LEASE, LETTER)):
        assert ev["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()   # материалы не искажены

    # 3. анализ разрешён пользователю; другим подсистемам и агентам дело не открывается (S-25 §8.1)
    for caller in (Caller("plugin", "dkp-ace", permissions=frozenset({"read", "write", "exec", "net"})),
                   Caller("agent", "assistant", permissions=frozenset({"read"}))):
        for cmd in ("court.case_analyze", "court.case_report", "court.case_get"):
            with pytest.raises(CommandError) as e:
                reg.execute(cmd, {"case_id": cid}, caller=caller)
            assert e.value.code == "permission_denied"
    analysis = reg.execute("court.case_analyze", {"case_id": cid}, caller=USER)
    assert analysis["analysis"]["category"] == "tenancy_deposit"
    assert analysis["analysis"]["possible_claims"]
    audit = analysis["citation_audit"]                       # ни один вывод не опирается на непроверенную ссылку
    assert audit["total"] > 0 and audit["verified"] == audit["resolved"] == audit["total"]
    assert {r["action"] for r in audit["results"]} == {"OK"}

    # 4. результат: нормативные ссылки проверены по корпусу, неопределённость указана явно
    report = reg.execute("court.case_report", {"case_id": cid}, caller=USER)
    assert report["report_kind"] == "dkp_court_audit_report" and digest_ok(report)
    # отчёт называет версии данных, по которым проверены ссылки (происхождение — запись сборки корпуса)
    assert {f"knesset-register@{regs['version']}", f"knesset-texts@{texts['version']}"} <= \
        set(report["corpus_version"].split(" docs=")[0].split("; "))
    norms = report["applied_norms"]
    assert norms and {n["citation_verification"] for n in norms} == {"OK"}
    assert all(n["doc_uid"].startswith("IL-LAW-") and n["verification_detail"].startswith("resolved:")
               for n in norms)
    assert {"IL-LAW-2000140"} <= {n["doc_uid"] for n in norms}              # Закон о судах (малые иски)
    assert {e["evidence_id"] for e in report["used_evidence"]} == {e["evidence_id"] for e in evidence}
    unc = report["uncertainty"]
    assert unc["verdict"] == report["verdict"]["verdict"] == "indeterminate"
    assert unc["unproven_elements"] and "NOT probability statements" in unc["note"]
    assert report["limitations"] and report["grounds_for_reexamination"]
    # прогноз — только при достаточном нормативном покрытии; иначе отказ с причиной (ТЗ-002 §5)
    forecast = reg.execute("court.case_forecast", {"case_id": cid, "n_runs": 3}, caller=USER)
    if forecast["blocked"]:
        assert "coverage" in forecast["reason"] and forecast["coverage"]["insufficient_categories"]
    else:
        assert forecast["forecast"]

    # 5. воспроизводимость: повтор и новый процесс Court (перезапуск модуля) дают тот же результат
    assert content(reg.execute("court.case_report", {"case_id": cid}, caller=USER)) == content(report)
    dkp.mm.deactivate("dkp-court")
    assert not dkp.sandbox.active()
    assert dkp.mm.activate("dkp-court")["state"] == "active"
    again = reg.execute("court.case_report", {"case_id": cid}, caller=USER)
    assert digest_ok(again) and content(again) == content(report)
    assert reg.execute("court.case_analyze", {"case_id": cid}, caller=USER) == analysis
    ops = [(r.operation, r.decision) for r in dkp.audit.query()]
    assert ops.count(("module.activate", "done")) == 2
