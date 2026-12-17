# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель DKP Court (COURT-F13): собственный интерфейс DKP OS вызывает только команды ``court.*`` — дела,
поиск, правовые данные, программа валидации; загрузка из сети — только после явного согласия пользователя (``consent=True``);
модуль, не запущенный или упавший, не роняет панель. Модуль подменён реестром с теми же командами: сам модуль
в песочнице проверяется в ``tests/test_court_module.py``."""
import base64

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from dkpreadeditor.core.commands import Command, CommandError, CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.shell import court_panel

SOURCES = [{"id": "knesset-register", "kind": "register", "title": "Реестр", "publisher": "Кнессет",
            "method": "odata", "url": "https://knesset.gov.il/Odata/ParliamentInfo.svc",
            "terms_url": "https://data.gov.il/terms-of-use", "license": "data.gov.il",
            "redistribution": "не подтверждено", "attribution": "", "network": True},
           {"id": "knesset-texts", "kind": "texts", "title": "Тексты", "publisher": "Решумот", "method": "local",
            "url": "", "terms_url": "", "license": "общественное достояние", "redistribution": "по источнику",
            "attribution": "", "network": False}]


@pytest.fixture
def court(qtbot):
    reg = CommandRegistry(EventBus())
    calls, cases = [], []

    def cmd(cid, fn):
        def handler(ctx, p):
            calls.append((cid, dict(p)))
            return fn(p)
        reg.register(Command(cid, cid, handler, params={"type": "object", "additionalProperties": True}))

    def create(p):
        cases.append({"case_id": f"CASE-1-{len(cases) + 1:04d}", "title": p["title"], "party": "A",
                      "updated_at": 1})
        return {"case_id": cases[-1]["case_id"], "analysis": {}}

    def boom(p):
        raise CommandError("failed", "модуль недоступен")
    cmd("court.case_list", lambda p: {"cases": list(reversed(cases))})
    cmd("court.case_create", create)
    cmd("court.case_get", lambda p: {"case_id": p["case_id"], "claims": []})
    for cid, _t in court_panel.CASE_ACTIONS:
        cmd(cid, lambda p, cid=cid: {"case_id": p["case_id"], "result": cid})
    cmd("court.search", lambda p: {"mode": p["mode"], "note": "", "hits": [
        {"doc_uid": "IL-LAW-1", "title": "Закон о договорах", "snippet": "статья 1"}]})
    cmd("court.document", lambda p: {"doc_uid": p["doc_uid"], "text": "текст"})
    cmd("court.legal_sources", lambda p: {"sources": SOURCES})
    cmd("court.legal_status", lambda p: {"sources": [{"id": "knesset-register", "active": "20261209T000000Z-000001"},
                                                     {"id": "knesset-texts", "active": None}]})
    cmd("court.status", lambda p: {"corpus": {"documents": 3}})
    cmd("court.legal_acquire", lambda p: {"version": "v2"})
    cmd("court.legal_import", lambda p: {"version": "t1", "files": [f["name"] for f in p["files"]]})
    cmd("court.legal_rollback", lambda p: {"active": "v1"})
    cmd("court.legal_verify", lambda p: {"ok": True})
    cmd("court.corpus_refresh", boom)
    cmd("court.validation_status", lambda p: {"status": "experimental", "cases": 0})
    cmd("court.validation_import", lambda p: {"imported": 1})
    cmd("court.validation_predict", lambda p: {"predicted": 1})
    cmd("court.validation_packet", lambda p: {"case_id": p["case_id"], "materials": {"facts": "залог"},
                                              "system_output": {"verdict": "grant"}})
    cmd("court.validation_reviews_add", lambda p: {"added": len(p["reviews"])})
    cmd("court.validation_report", lambda p: {"status": "experimental", "levels": {}})
    cmd("court.validation_reproduce", lambda p: {"reproducible": True})
    panel = court_panel.CourtPanel(None, reg)
    qtbot.addWidget(panel)
    return panel, calls, cases


def ids(calls):
    return [c[0] for c in calls]


def test_panel_loads_cases_and_data_sources(court):
    panel, calls, _ = court
    assert {"court.case_list", "court.legal_sources", "court.legal_status", "court.status"} <= set(ids(calls))
    assert panel.sources.rowCount() == 2
    assert panel.sources.item(0, 4).text() == "20261209T000000Z-000001"
    assert panel.sources.item(1, 4).text() == "—"
    assert panel.sources.item(0, 3).text() == "не подтверждено"


def test_panel_creates_and_analyses_a_case(court, monkeypatch):
    panel, calls, _ = court
    monkeypatch.setattr(court_panel.NewCaseDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(court_panel.NewCaseDialog, "values",
                        lambda self: {"title": "Залог", "description": "Не вернули залог"})
    panel.new_case()
    assert ("court.case_create", {"title": "Залог", "description": "Не вернули залог"}) in calls
    assert panel.cases.count() == 1
    panel.cases.setCurrentRow(0)
    assert calls[-1] == ("court.case_get", {"case_id": "CASE-1-0001"})
    panel.case_buttons[0].click()
    assert calls[-1] == ("court.case_analyze", {"case_id": "CASE-1-0001"})
    assert "court.case_analyze" in panel.case_view.toPlainText()


def test_panel_search_and_document(court):
    panel, calls, _ = court
    panel.query.setText("contract")
    panel.search()
    assert ("court.search", {"query": "contract", "mode": "fts"}) in calls
    panel.hits.setCurrentRow(0)
    assert calls[-1] == ("court.document", {"doc_uid": "IL-LAW-1"})
    assert "текст" in panel.doc_view.toPlainText()


def test_network_acquisition_needs_explicit_consent(court, dialogs):
    panel, calls, _ = court
    panel.sources.selectRow(0)
    dialogs.answer = QMessageBox.No
    panel.acquire()
    assert "court.legal_acquire" not in ids(calls)
    shown = dialogs.kinds("question")[-1]
    assert "Кнессет" in shown and "data.gov.il/terms-of-use" in shown and "не подтверждено" in shown
    dialogs.answer = QMessageBox.Yes
    panel.acquire()
    assert ("court.legal_acquire", {"source_id": "knesset-register", "consent": True}) in calls


def test_local_source_is_imported_not_downloaded(court, dialogs, monkeypatch, tmp_path):
    panel, calls, _ = court
    panel.sources.selectRow(1)
    panel.acquire()
    assert "court.legal_acquire" not in ids(calls) and dialogs.kinds("information")
    pdf = tmp_path / "law__ilid_2000140.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    monkeypatch.setattr(court_panel.QFileDialog, "getOpenFileNames", lambda *a, **k: ([str(pdf)], ""))
    panel.import_files()
    cid, params = [c for c in calls if c[0] == "court.legal_import"][-1]
    assert params["source_id"] == "knesset-texts"
    assert params["files"] == [{"name": pdf.name, "data": base64.b64encode(b"%PDF-1.4 test").decode()}]


def test_module_failure_is_shown_not_raised(court):
    panel, calls, _ = court
    panel.refresh_corpus()
    assert "модуль недоступен" in panel.status.text()
    panel.registry.unregister("court.case_list")       # модуль отключён: команды сняты
    panel.refresh_cases()
    assert panel.status.text().startswith("Ошибка")


def test_panel_states_experimental_status(court):
    panel, _calls, _ = court
    from PySide6.QtWidgets import QLabel
    texts = " ".join(lbl.text() for lbl in panel.findChildren(QLabel))
    assert "Экспериментальный инструмент" in texts and "не юридическая консультация" in texts


def test_validation_tab_imports_predicts_exports_and_reveals_only_on_confirmation(court, dialogs, monkeypatch,
                                                                                  tmp_path):
    import json
    panel, calls, _ = court
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"cases": [{"case_id": "V-1"}]}), encoding="utf-8")
    monkeypatch.setattr(court_panel.QFileDialog, "getOpenFileName", lambda *a, **k: (str(cases), ""))
    panel.validation_import()
    cid, params = [c for c in calls if c[0] == "court.validation_import"][-1]
    assert json.loads(base64.b64decode(params["data"])) == {"cases": [{"case_id": "V-1"}]}
    panel.validation_predict()
    assert calls[-1] == ("court.validation_predict", {})
    panel.validation_packet()                                   # без псевдонима дела — подсказка, не вызов
    assert "court.validation_packet" not in ids(calls) and dialogs.kinds("information")
    panel.validation_case.setText("V-1")
    out = tmp_path / "packet.json"
    monkeypatch.setattr(court_panel.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    panel.validation_packet()
    assert json.loads(out.read_text(encoding="utf-8"))["system_output"] == {"verdict": "grant"}
    reviews = tmp_path / "reviews.json"
    reviews.write_text(json.dumps({"reviews": [{"case_id": "V-1", "reviewer": "lawyer-a"}]}), encoding="utf-8")
    monkeypatch.setattr(court_panel.QFileDialog, "getOpenFileName", lambda *a, **k: (str(reviews), ""))
    panel.validation_reviews()
    assert calls[-1] == ("court.validation_reviews_add", {"reviews": [{"case_id": "V-1", "reviewer": "lawyer-a"}]})
    dialogs.answer = QMessageBox.No                             # раскрытие решений — только после согласия
    panel.validation_report()
    assert "court.validation_report" not in ids(calls) and "раскрывает решения" in dialogs.kinds("question")[-1]
    dialogs.answer = QMessageBox.Yes
    panel.validation_report()
    assert calls[-1] == ("court.validation_report", {}) and "experimental" in panel.validation_view.toPlainText()
    panel.validation_reproduce()
    assert calls[-1] == ("court.validation_reproduce", {"case_id": "V-1"})
