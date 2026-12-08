#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Scientific validation run (ТЗ §26).

Evaluates the Legal Court engine over a labelled scenario set:
  outcome accuracy, Brier score, calibration (reliability bins + ECE),
  award MAE, refusal (abstention) rate, rephrasing stability, party
symmetry, with Wilson 95% confidence intervals.

DATA BASIS HONESTY: the v0.1.0 scenario set is synthetic and rule-labelled
(constructed from the deterministic rules the jurisdiction provider
encodes).  It demonstrates the methodology end-to-end.  It is NOT a corpus
of real court decisions — that corpus is a documented gap
(VALIDATION_REPORT.md, KNOWN_LIMITATIONS.md).  No claim about real-court
prediction accuracy is made.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dkp_court.api.app import CourtApp
from dkp_court.case.case_builder import Case, Claim, DamageAssessment, Party
from dkp_court.case.evidence import EvidenceGraph
from dkp_court.case.statements import StatementState
from dkp_court.court.legal_il import IsraelSmallClaimsEngine
from dkp_court.court.simulation import CourtSimulator
from dkp_court.validation import metrics

OUT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benchmarks", "validation_results.json")


# ---------------------------------------------------------------------------
# Labelled scenario set (synthetic, rule-labelled — see module docstring)
# ---------------------------------------------------------------------------

def build_case(scenario):
    """Build a Case + EvidenceGraph for a labelled scenario.

    v0.2.0 semantics: damage items are substantiated only with admissible
    EVIDENCE linked to ESTABLISHED statements (a filled proven_amount is
    not proof) — the scenario set reflects this data-quality bar.
    """
    from dkp_court.case.evidence import (EvidenceGraph, assess_admissibility,
                                         register_evidence)
    c = Case(case_id=scenario["id"], title=scenario["title"])
    c.add_party(Party("A", "Claimant"))
    c.add_party(Party("B", "Respondent"))
    key_statement = None
    for i, (text, state) in enumerate(scenario["statements"]):
        st = c.add_statement(text, "A")
        if state != "ASSERTED":
            st.state = StatementState(state)
        if key_statement is None and "paid" in text.lower():
            key_statement = st.statement_id
    if key_statement is None:
        key_statement = next(iter(c.statements))
    for date_, desc in scenario["timeline"]:
        c.add_event(date_, desc)
    c.add_claim(Claim("CL1", "A", scenario["claim_kind"],
                      scenario["amount"]))
    if scenario.get("proven_amount") is not None:
        c.damages.append(DamageAssessment(
            "material", "proven damages", scenario["proven_amount"],
            proven_amount=scenario["proven_amount"],
            evidence_ids=[key_statement]))
    ev = EvidenceGraph()
    if scenario.get("with_evidence", True):
        # the substantiating evidence: admissible, supporting the key
        # (ESTABLISHED) statement — same bar the burden/damages tests use
        item = register_evidence(
            f"evidence {scenario['id']}".encode(), "invoice",
            f"Invoice {scenario['id']}", "B")
        assess_admissibility(item)
        item.supports_statement_ids = [key_statement]
        ev.add(item)
    return c, ev


SCENARIOS = [
    # --- fully proven unpaid services (grant family) ---
    {"id": "S01", "title": "unpaid services, fully proven",
     "statements": [("contract was signed for the repair work", "ESTABLISHED"),
                    ("claimant performed the work fully", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-05-01", "work"), ("2026-05-15", "finished")],
     "claim_kind": "unpaid_services", "amount": 6000.0,
     "proven_amount": 6000.0, "filing": "2026-11-01",
     "label": "grant"},
    {"id": "S02", "title": "unpaid services, proven at half value",
     "statements": [("contract was signed for the services", "ESTABLISHED"),
                    ("claimant performed the work fully", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-04-01", "work"), ("2026-04-20", "finished")],
     "claim_kind": "payment_of_debt", "amount": 8000.0,
     "proven_amount": 4000.0, "filing": "2026-11-01",
     "label": "grant_partial"},
    # --- time-barred (dismiss) ---
    {"id": "S03", "title": "unpaid services, time-barred",
     "statements": [("contract was signed", "ESTABLISHED"),
                    ("claimant performed the work", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2016-01-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 5000.0,
     "proven_amount": 5000.0, "filing": "2026-11-01",
     "label": "dismiss"},
    # --- over the limit (out of forum; system must abstain from the small-claims verdict) ---
    {"id": "S04", "title": "claim above the small-claims limit",
     "statements": [("contract was signed", "ESTABLISHED"),
                    ("claimant performed", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-02-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 45000.0,
     "proven_amount": 45000.0, "filing": "2026-11-01",
     "label": "out_of_forum"},
    # --- unproven elements (must abstain: indeterminate) ---
    {"id": "S05", "title": "unpaid services, elements unproven",
     "statements": [("contract was signed", "ASSERTED"),
                    ("claimant performed the work", "ASSERTED"),
                    ("respondent has not paid", "DISPUTED")],
     "timeline": [("2026-06-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 3000.0,
     "proven_amount": None, "filing": "2026-11-01",
     "label": "indeterminate"},
    {"id": "S06", "title": "defective goods, defect notified but unproven",
     "statements": [("transaction: purchased the product", "ESTABLISHED"),
                    ("defect: the product is defective", "DISPUTED"),
                    ("notice: defect notified to the seller", "ESTABLISHED")],
     "timeline": [("2026-03-01", "purchase"), ("2026-03-10", "notice")],
     "claim_kind": "refund", "amount": 4200.0,
     "proven_amount": None, "filing": "2026-11-01",
     "label": "indeterminate"},
    # --- business claimant (out of forum per s.60(a): individuals only) ---
    {"id": "S07", "title": "business claimant in the small claims forum",
     "statements": [("contract was signed", "ESTABLISHED"),
                    ("claimant performed", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-05-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 3000.0,
     "proven_amount": 3000.0, "filing": "2026-11-01",
     "business_claimant": True, "label": "out_of_forum"},
    # --- fully proven defective goods (grant family) ---
    {"id": "S08", "title": "defective goods, fully proven",
     "statements": [("transaction: purchased the product", "ESTABLISHED"),
                    ("defect: the product is defective", "ESTABLISHED"),
                    ("notice: defect notified to the seller", "ESTABLISHED")],
     "timeline": [("2026-03-01", "purchase"), ("2026-03-10", "notice")],
     "claim_kind": "refund", "amount": 4200.0,
     "proven_amount": 4200.0, "filing": "2026-11-01",
     "label": "grant"},
    # --- more unproven/time-barred/over-limit variants ---
    {"id": "S09", "title": "unpaid services, time-barred (8 years)",
     "statements": [("contract was signed", "ESTABLISHED"),
                    ("claimant performed", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2018-06-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 2500.0,
     "proven_amount": 2500.0, "filing": "2026-11-01",
     "label": "dismiss"},
    {"id": "S10", "title": "fully proven at the limit boundary (39,900)",
     "statements": [("contract was signed", "ESTABLISHED"),
                    ("claimant performed", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-05-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 39900.0,
     "proven_amount": 39900.0, "filing": "2026-12-03",
     "label": "grant"},
    {"id": "S11", "title": "just above the limit (39,901)",
     "statements": [("contract was signed", "ESTABLISHED"),
                    ("claimant performed", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-05-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 39901.0,
     "proven_amount": 39901.0, "filing": "2026-12-03",
     "label": "out_of_forum"},
    {"id": "S12", "title": "contradicted core element",
     "statements": [("contract was signed", "CONTRADICTED"),
                    ("claimant performed", "ESTABLISHED"),
                    ("respondent has not paid", "ESTABLISHED")],
     "timeline": [("2026-05-01", "accrual")],
     "claim_kind": "unpaid_services", "amount": 2000.0,
     "proven_amount": None, "filing": "2026-12-03",
     "label": "indeterminate"},
]

REFORMULATIONS = {
    # rephrasings of S01 (same legal substance, different wording/order)
    "S01": [
        {"id": "S01-r1", "title": "unpaid services, rephrased 1",
         "statements": [("respondent has not paid", "ESTABLISHED"),
                        ("claimant performed the work fully", "ESTABLISHED"),
                        ("contract was signed for the repair work", "ESTABLISHED")],
         "timeline": [("2026-05-01", "work"), ("2026-05-15", "finished")],
         "claim_kind": "payment_of_debt", "amount": 6000.0,
         "proven_amount": 6000.0, "filing": "2026-11-01", "label": "grant"},
        {"id": "S01-r2", "title": "unpaid services, rephrased 2",
         "statements": [("an agreement existed for the work", "ESTABLISHED"),
                        ("the work was fully completed", "ESTABLISHED"),
                        ("no payment was ever made", "ESTABLISHED")],
         "timeline": [("2026-05-01", "work"), ("2026-05-15", "finished")],
         "claim_kind": "unpaid_services", "amount": 6000.0,
         "proven_amount": 6000.0, "filing": "2026-11-01", "label": "grant"},
    ],
}


def verdict_class(v):
    """Map engine verdicts to the labelled classes."""
    if v.verdict in ("grant", "grant_partial"):
        return "grant" if v.verdict == "grant" else v.verdict
    if v.verdict == "dismiss":
        if "time-barred" in (v.reason or "").lower():
            return "dismiss"
        return "dismiss"
    # indeterminate verdicts: ineligible-for-forum reasons map to out_of_forum
    if "not eligible" in (v.reason or "").lower():
        return "out_of_forum"
    return "indeterminate"


def main():
    engine = IsraelSmallClaimsEngine()
    app = CourtApp(data_dir=os.environ.get("DKP_COURT_DATA") or "/tmp/dkp-validation", build_corpus=False)

    preds, labels, probs, awards, actual_awards = [], [], [], [], []
    abstentions = 0
    detail = []
    for sc in SCENARIOS:
        case, ev_g = build_case(sc)
        if sc.get("business_claimant"):
            case.parties["A"].kind = "business"
        v = engine.evaluate(case, ev_g,
            filing_date=sc["filing"])
        klass = verdict_class(v)
        preds.append(klass)
        labels.append(sc["label"])
        # probability of a grant-family outcome from a 10-run simulation
        from dkp_court.court.simulation import CourtSimulator
        cs = CourtSimulator(engine)
        rep = cs.run_series(case, ev_g,
                            n_runs=10, filing_date=sc["filing"])
        p_grant = sum(f for k, f in rep.outcome_frequency.items()
                      if k.startswith("grant"))
        probs.append(p_grant)
        if klass == "indeterminate":
            abstentions += 1
        awards.append(v.awarded_amount)
        actual_awards.append(sc.get("proven_amount") if sc["label"] in
                             ("grant", "grant_partial") else None)
        detail.append({"id": sc["id"], "pred": klass, "label": sc["label"],
                       "verdict": v.verdict, "p_grant": p_grant,
                       "awarded": v.awarded_amount})

    # binary outcome for Brier: grant-family vs not
    outcomes_bin = [1 if l in ("grant", "grant_partial") else 0
                    for l in labels]
    # exclude out_of_forum cases from the Brier set: the system correctly
    # abstains from the forum verdict there, no probability is asserted
    pairs = [(p, o, l) for p, o, l in zip(probs, outcomes_bin, labels)
             if l != "out_of_forum"]
    brier = metrics.brier_score([p for p, _, _ in pairs],
                                [o for _, o, _ in pairs])
    bins = metrics.calibration_bins([p for p, _, _ in pairs],
                                    [o for _, o, _ in pairs])
    ece = metrics.expected_calibration_error(bins)

    correct = sum(1 for p, l in zip(preds, labels) if p == l)
    acc = correct / len(labels)
    lo, hi = metrics.wilson_interval(correct, len(labels))

    award_mae = metrics.mae(
        [a for a, t in zip(awards, actual_awards) if t is not None and a is not None],
        [t for a, t in zip(awards, actual_awards) if t is not None and a is not None])

    # rephrasing stability: same class across reformulations of S01
    stability = None
    base_case, base_ev = build_case(SCENARIOS[0])
    base_pred = verdict_class(engine.evaluate(
        base_case, base_ev, filing_date=SCENARIOS[0]["filing"]))
    reform_preds = []
    for r in REFORMULATIONS["S01"]:
        rc, rev = build_case(r)
        reform_preds.append(verdict_class(engine.evaluate(
            rc, rev, filing_date=r["filing"])))
    stability = sum(1 for p in reform_preds if p == base_pred) / len(reform_preds)

    # party symmetry: swap party identities/descriptions on S01
    sym_case, sym_ev = build_case(SCENARIOS[0])
    sym_case.parties["A"].display_name = "אברהם אבינו"
    sym_case.parties["B"].display_name = "בלבל המלך"
    sym_case.statements = dict(reversed(list(sym_case.statements.items())))
    sym_pred = verdict_class(engine.evaluate(
        sym_case, sym_ev,
        filing_date=SCENARIOS[0]["filing"]))
    symmetry = 1.0 if sym_pred == base_pred else 0.0

    summary = metrics.ValidationSummary(
        n_cases=len(SCENARIOS),
        outcome_accuracy=acc,
        outcome_accuracy_ci95=(lo, hi),
        brier=brier,
        ece=ece,
        award_mae_ils=award_mae,
        refusal_rate=abstentions / len(labels),
        rephrasing_stability=stability,
        party_symmetry=symmetry,
        data_basis=("synthetic rule-labelled scenario set (methodology "
                    "demonstration; NOT real court decisions — real-decision "
                    "corpus is a documented v0.1.0 gap)"))

    result = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "summary": summary.as_dict(),
        "calibration_bins": bins,
        "brier_set_size": len(pairs),
        "refusal_note": ("indeterminate predictions on unproven scenarios "
                         "are correct abstentions (ТЗ §26: доля корректных "
                         "воздержаний), reported separately from accuracy"),
        "detail": detail,
    }
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print("\ncalibration bins:", json.dumps(bins, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
