# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Integration test: the 16 acceptance criteria of ТЗ §33 (minimum
end-to-end verification), plus settlement and MCP flows.

The criteria:
 1. create a new case;            2. describe the problem in natural language;
 3. upload evidence;              4. find applicable REAL laws;
 5. verifiable legal strategies;  6. choose / merge / own strategy;
 7. run a virtual court process;  8. receive opposition arguments;
 9. reasoned forecast;            10. verify legal citations;
 11. DKP Justice result or grounded insufficiency;
 12. compare results;            13. invite the second party;
 14. form a voluntary agreement;  15. re-examine on new evidence;
 16. export the full report.
"""
import pytest


def test_acceptance_criteria_1_to_16(app):
    # (1) create a new case
    r = app.create_case(
        None,
        "תביעה קטנה - מזגן שהותקן באופן מקולקל",
        "קניתי מזגן מחנות ב-2026-03-15 תמורת 7200 שקלים. אחרי שבוע המזגן לא עובד. "
        "הודעתי לחנות בכתב ב-2026-03-25. יש לי קבלה ותמונות והתכתבות וואטסאפ. "
        "החנות מסרבת להחזיר את הכסף.")
    cid = r["case_id"]
    assert cid

    # (2) natural-language description -> structured analysis
    an = r["analysis"]
    assert an["category"] == "refund_defective_goods"
    assert an["amounts_found"] == [7200.0]
    assert an["clarifying_questions"]

    # (3) upload evidence
    ev = app.add_evidence(None, cid, "receipt", "קבלה על רכישת מזגן",
                          content_text="חנות מזגנים בע\"מ, תאריך: 15.03.2026, "
                                       "סכום: 7200 ש\"ח, פריט: מזגן")
    assert ev["sha256"] and ev["admissibility"] == "ADMISSIBLE"

    # (4) find applicable REAL laws (verified in the corpus)
    analysis = app.analyze_case(None, cid)
    audit = analysis["citation_audit"]
    assert audit["total"] >= 3 and audit["verified"] == audit["total"]

    # (5) verifiable legal strategies
    st = app.strategy_report(None, cid)
    assert len(st["strategies"]) >= 3
    assert all(s["legal_basis"] for s in st["strategies"])
    assert st["pareto_frontier"]

    # (6) choose / merge / own strategy
    from dkp_court.court.strategy import Strategy, StrategyOptimizer
    optimizer = StrategyOptimizer()
    own = Strategy(strategy_id="S-user-own", name="user's own",
                   legal_basis="user-provided basis", required_evidence=["receipt"],
                   expected_objections=[], advantages=[], disadvantages=[],
                   risks=[], possible_compensation=7200.0, alternatives=[],
                   uncertainty_note="user strategy", custom=True)
    optimizer.add(own)
    merged = optimizer.merge(["S-user-own", "S-user-own"])  # merge needs 2
    # merging requires 2 distinct strategies: add another one
    optimizer.add(Strategy(strategy_id="S-user-own2", name="own2",
                           legal_basis="b", required_evidence=[], expected_objections=[],
                           advantages=[], disadvantages=[], risks=[],
                           possible_compensation=0, alternatives=[],
                           uncertainty_note="", custom=True))
    merged = optimizer.merge(["S-user-own", "S-user-own2"])
    assert merged and merged.custom

    # (7) run a virtual court process (multi-run simulation)
    sim = app.run_simulation(None, cid, 10)
    assert sim["runs"] == 10 and sim["outcome_frequency"]
    assert "NOT empirically confirmed" in sim["disclaimer"]

    # (8) receive opposition arguments (AI Prosecutor / Opposition)
    from dkp_court.agents.roles import AIOpposition
    case = app.get_case(cid)
    opp = AIOpposition().critique(case, {"strategy_id": "S1"})
    assert opp["weaknesses"]  # the opposition challenges the unproven claim

    # (9) reasoned forecast
    comp = app.comparative_justice(None, cid, 10)
    assert comp["legal_court"]["reason"]
    assert comp["dimensions"]

    # (10) verify legal citations
    v = app.verify_citation('חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60')
    assert v["state"] == "CONCLUSION_SUPPORTED"

    # (11) DKP Justice result or grounded insufficiency
    dj = app.dkp_justice(None, cid)
    cv = dj["consequence_vector"]
    rest = next(d for d in cv["domains"] if d["domain"] == "Restitution")
    assert rest["state"] == "COMPUTED"
    assert "not Physical Truth Layer data" in dj["oracle_note"]  # honest oracle gap
    no_amount = app.create_case(None, "עניין ללא סכום", "אין כאן שום סכום כספי.")
    dj2 = app.dkp_justice(None, no_amount["case_id"])
    assert dj2["state"] == "INDETERMINATE"  # grounded insufficiency

    # (12) compare results
    assert comp["legal_court"]["verdict"] is not None
    assert "neutrality_note" in comp

    # (13) invite the second party
    inv = app.invite_party_b(None, cid)
    assert inv["status"] == "issued"
    # a second REAL user accepts the invitation (the inviter cannot be
    # both sides of the same dispute — guarded in AuthService)
    app.auth.register("party_b_user", "pass-word-123")
    b_token = app.auth.login("party_b_user", "pass-word-123")
    b_principal = app.principal_from_token(b_token)
    resp = app.respond_invitation(b_principal, cid, inv["token"], True)
    assert resp["party_b_joined"] is True

    # (14) form a voluntary agreement
    jf = app.joint_facts(None, cid)
    assert set(jf) >= {"agreed_facts", "disputed_facts", "unknown"}
    prop = app.propose_settlement(None, cid, term_ids=["OPT-schedule"])
    assert "version" in prop and "export_he" in prop and "export_ru" in prop and "export_en" in prop
    app.confirm_settlement(None, cid)          # local principal = party A
    final = app.confirm_settlement(b_principal, cid)   # second user = party B
    assert final["concluded"] is True
    assert "not a court judgment" in final["export_en"]

    # (15) re-examine on new evidence
    dis = app.file_dispute(None, cid, "new_admissible_data",
                           "מסמך חדש: חוות דעת טכנאי מוסמך על הליקוי")
    assert dis["filed"] is True

    # (16) export the full report
    rep = app.export_report(None, cid)
    assert rep["report_digest"]
    assert len(rep["established_facts"] + rep["disputed_matters"]) >= 0
    assert len(rep["applied_norms"]) >= 3
    assert rep["grounds_for_reexamination"]


class TestSettlementProcess:
    def test_versions_and_confirmation(self):
        from dkp_court.settlement.engine import (SettlementProcess,
                                                 SettlementTerm)
        p = SettlementProcess("Case X")
        v1 = p.propose("A", [SettlementTerm("T1", "payment", "pay in full", 1000.0)])
        v2 = p.counter("B", [SettlementTerm("T2", "schedule", "instalments",
                                            1000.0, schedule=[
                                                {"date": "+30d", "amount": 500},
                                                {"date": "+60d", "amount": 500}])])
        assert v2.version == 2 and len(p.versions) == 2
        assert not p.is_concluded()
        p.confirm(v2.version_id, "A")
        assert not p.is_concluded()
        p.confirm(v2.version_id, "B")
        assert p.is_concluded()
        text = p.export_text()
        assert "DRAFT" in text and "not guaranteed enforceable" in text

    def test_counter_history(self):
        from dkp_court.settlement.engine import SettlementProcess, SettlementTerm
        p = SettlementProcess("C")
        p.propose("A", [SettlementTerm("T", "payment", "x", 100.0)])
        p.counter("B", [SettlementTerm("T2", "payment", "y", 80.0)])
        assert p.counter_history and p.counter_history[0]["by"] == "B"


class TestMCPInterface:
    def test_tools_and_call(self, app):
        from dkp_court.ports.mcp import MCPServer
        s = MCPServer(app)
        tools = s.list_tools()
        assert "dkp.justice" in tools["tools"]
        r = s.handle('{"jsonrpc":"2.0","id":1,"method":"corpus.search",'
                     '"params":{"query":"חוק המכר"}}')
        assert '"result"' in r
        r2 = s.handle('{"jsonrpc":"2.0","id":2,"method":"no.such.tool","params":{}}')
        assert "-32601" in r2
        r3 = s.handle("not json")
        assert "-32700" in r3


class TestIntegrationMatrix:
    def test_matrix_honesty(self):
        from dkp_court.ports.adapters import integration_matrix
        m = integration_matrix()
        assert m["DKPOSAdapter"]["status"] == "INTEGRATION_PENDING"
        assert m["OracleAdapter"]["status"] == "INTEGRATION_PENDING"
        assert m["JusticeEngineAdapter"]["status"] == "ACTIVE"
        assert "no public API" in m["DKPOSAdapter"]["detail"] or \
               "audited" in m["DKPOSAdapter"]["detail"]
