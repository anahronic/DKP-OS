# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.jurisdictions.israel.provider — IL jurisdiction package (ТЗ §21, §29).

All parameters below are grounded in verified sources (see
data/corpus/verified/il_facts.json; each MonetaryLimit carries its sources).

Primary normative basis for small claims (from the original Reshumot text
of חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, corpus doc IL-LAW-2000140):
  s.59  minister designates small claims courts;
  s.60(a) jurisdiction: civil claim by an individual up to the ordered sum
        (currently 39,900 ILS, per צו בתי המשפט (שינוי סכום התביעה בתביעות
        קטנות), effective 2025-12-22) or an order to replace/repair a
        consumer product or cancel a transaction up to that sum; counter-
        claims within the limit; exclusive jurisdictions excluded;
  s.60(b) the court may refuse if unsuitable or the claimant already filed
        more than five claims that year in that court;
  s.61  right preserved to file elsewhere; separate claim for the excess;
  s.62(a) the court may accept any evidence even if inadmissible under the
        Evidence Ordinance (except state witness immunities);
  s.62(b) not bound by other courts' procedure; acts for a just and speedy
        determination;
  s.63  attorney representation only with court leave;
  s.64  appeal to the District Court only with leave;
  s.65  arbitration by the judge with the parties' consent;
  s.67  venue per regulations.

Limitation: חוק ההתיישנות, התשי"ח-1958 s.5(1): non-land claims prescribe
seven years after the cause of action arose.
"""
from __future__ import annotations

from datetime import date
from typing import List, Optional

from ..provider import (CauseOfAction, JurisdictionProvider, LimitationRule,
                        MonetaryLimit, SourceHierarchy)

# --- verified monetary limits timeline (sources in il_facts.json) -----------
SMALL_CLAIMS_LIMITS = [
    {"from": "2008-09-21", "amount": 17960.0, "verification": "VERIFIED_OFFICIAL",
     "note": "צו 2008 order series raised the amount; 17,960 ILS era begins"},
    {"from": "2021-01-01", "amount": 33300.0, "verification": "VERIFIED_SECONDARY"},
    {"from": "2022-01-01", "amount": 33800.0, "verification": "VERIFIED_SECONDARY"},
    {"from": "2023-01-01", "amount": 34000.0, "verification": "VERIFIED_SECONDARY"},
    {"from": "2025-12-22", "amount": 39900.0, "verification": "VERIFIED_OFFICIAL",
     "note": "gov.il official fees page notice (22.12.2025), corroborated by "
             "צו text on takdin and consumer organisations"},
]

FILING_FEE = {
    "percent_of_claim": 1.0,
    "minimum": 50.0,
    "verification": "VERIFIED_SECONDARY",
    "legal_basis": "תקנות בתי המשפט (אגרות), as amended — verify against the "
                   "official gazette edition before operational use",
}


class IsraelProvider(JurisdictionProvider):
    code = "IL"
    display_name = "State of Israel"

    def source_hierarchy(self) -> SourceHierarchy:
        return SourceHierarchy(levels=[
            {"level": "1", "kind": "basic_laws",
             "description": "חוקי יסוד — constitutional Basic Laws"},
            {"level": "2", "kind": "knesset_statutes",
             "description": "Knesset statutes (חוקי הכנסת), incl. consolidated versions"},
            {"level": "3", "kind": "secondary_legislation",
             "description": "regulations (תקנות), orders (צווים), by-laws"},
            {"level": "4", "kind": "precedent",
             "description": "Supreme Court (binding), District Court "
                            "(persuasive, same-judge rule in appeals)"},
            {"level": "5", "kind": "municipal",
             "description": "municipal by-laws (חוקי עזר)"},
        ])

    def monetary_limits(self, on_date: Optional[str] = None) -> List[MonetaryLimit]:
        on_date = on_date or date.today().isoformat()
        out = []
        for e in SMALL_CLAIMS_LIMITS:
            if e["from"] <= on_date:
                out.append(MonetaryLimit(
                    kind="small_claims_limit", amount=e["amount"],
                    effective_from=e["from"], currency="ILS",
                    legal_basis="IL Courts Law 5744-1984 s.60(a)(1) + "
                                "order under s.60(c)",
                    verification=e["verification"],
                    sources=[{"note": "see data/corpus/verified/il_facts.json"}]))
        out.append(MonetaryLimit(
            kind="filing_fee", amount=None,
            effective_from="2007-01-01", currency="ILS",
            legal_basis=FILING_FEE["legal_basis"],
            verification=FILING_FEE["verification"],
            sources=[{"percent": 1.0, "minimum": 50.0}]))
        return out

    def small_claims_limit_on(self, on_date: str) -> Optional[float]:
        applicable = [e["amount"] for e in SMALL_CLAIMS_LIMITS
                      if e["from"] <= on_date]
        return max(applicable) if applicable else None

    ALLOWED_CLAIM_KINDS = {
        # claim kinds (case claim kinds)
        "payment_of_debt", "unpaid_services", "refund", "damages",
        "replace_or_repair_product", "cancel_transaction",
        # cause-of-action ids (jurisdiction provider coa set)
        "unpaid_services", "refund_defective_goods", "unjust_enrichment",
        "property_damage",
    }

    def small_claims_eligibility(self, claim: dict, filing_date: str,
                                 claimant_claims_this_year: int = 0) -> dict:
        limit = self.small_claims_limit_on(filing_date)
        amount = claim.get("amount") or 0
        checks = {
            "claimant_is_individual": claim.get("claimant_kind") == "individual",
            "amount_within_limit": (amount <= limit) if limit is not None else False,
            "claim_type_allowed": claim.get("kind") in self.ALLOWED_CLAIM_KINDS,
            "not_exclusive_jurisdiction": not claim.get("exclusive_jurisdiction", False),
            # s.60(a): claims on rights assigned/transferred to the claimant
            # (not in another court's exclusive jurisdiction) are excluded
            # from the small claims forum
            "not_assigned_right": not claim.get("assigned_right", False),
            "yearly_claims_ok": claimant_claims_this_year <= 5,
        }
        eligible = all(checks.values())
        return {
            "eligible": eligible,
            "checks": checks,
            "limit_applied": limit,
            "legal_basis": "IL Courts Law 5744-1984 s.59-60 (corpus IL-LAW-2000140)",
            "consequence_if_ineligible": (
                "claim may proceed as an ordinary Magistrates Court claim "
                "(s.61: filing elsewhere is preserved); over-limit counterclaim "
                "excess must be filed separately (s.60(a)); the court may "
                "transfer an unsuitable claim (s.60(b))"),
            "monetary_limit_note": "the limit changes by ministerial order; "
                                   "timeline recorded with verification levels",
        }

    def limitation(self, action_id: str, cause_of_action_date: str) -> LimitationRule:
        return LimitationRule(
            years=7.0,
            legal_basis="חוק ההתיישנות, התשי\"ח-1958 s.5(1) (non-land claims)",
            notes="running from the accrual of the cause of action; "
                  "suspension rules of the Law apply and are not modelled "
                  "automatically")

    def causes_of_action(self) -> List[CauseOfAction]:
        return [
            CauseOfAction(
                action_id="unpaid_services",
                name="Claim for payment of an unpaid invoice / debt",
                elements=[
                    {"id": "contract", "description":
                     "a contract was formed (offer, acceptance, intention; "
                     "Contracts Law (General Part) 5733-1973 s.1, 5-9)",
                     "doc_uid": "IL-LAW-2000292", "article": "1"},
                    {"id": "performance", "description":
                     "claimant performed its obligations",
                     "doc_uid": "IL-LAW-2000292", "article": "13"},
                    {"id": "non_payment", "description":
                     "respondent did not pay the agreed consideration",
                     "doc_uid": "IL-LAW-2000293", "article": "1"},
                ],
                typical_remedies=["payment of debt", "interest and linkage"]),
            CauseOfAction(
                action_id="refund_defective_goods",
                name="Refund / replacement for defective goods or services",
                elements=[
                    {"id": "transaction", "description":
                     "a consumer transaction took place (Sale Law 5728-1968)",
                     "doc_uid": "IL-LAW-2000390", "article": "1"},
                    {"id": "defect", "description":
                     "the good/service does not conform to the contract or is "
                     "defective (Sale Law s.11-12; Consumer Protection Law "
                     "5741-1981)",
                     "doc_uid": "IL-LAW-2000390", "article": "11"},
                    {"id": "notice", "description":
                     "defect notified within reasonable time (Sale Law s.16)",
                     "doc_uid": "IL-LAW-2000390", "article": "16"},
                ],
                typical_remedies=["repair", "replacement", "refund",
                                   "cancellation of transaction"]),
            CauseOfAction(
                action_id="unjust_enrichment",
                name="Unjust enrichment",
                elements=[
                    {"id": "enrichment", "description":
                     "respondent was enriched (Unjust Enrichment Law 5739-1979 s.1)",
                     "doc_uid": "IL-LAW-2001155", "article": "1"},
                    {"id": "at_claimants_expense", "description":
                     "the enrichment came at the claimant's expense",
                     "doc_uid": "IL-LAW-2001155", "article": "1"},
                    {"id": "no_legal_basis", "description":
                     "there is no legal basis for the enrichment",
                     "doc_uid": "IL-LAW-2001155", "article": "1"},
                ],
                typical_remedies=["restitution", "payment of value"]),
            CauseOfAction(
                action_id="property_damage",
                name="Compensation for property damage (negligence)",
                elements=[
                    {"id": "duty", "description":
                     "respondent owed a duty of care (Civil Wrongs Ordinance "
                     "[New Version] s.35)",
                     "doc_uid": "IL-LAW-2000884", "article": "35"},
                    {"id": "breach", "description": "breach of the duty",
                     "doc_uid": "IL-LAW-2000884", "article": "35"},
                    {"id": "causation", "description":
                     "causal link between breach and damage",
                     "doc_uid": "IL-LAW-2000884", "article": "60"},
                    {"id": "damage", "description": "measurable damage",
                     "doc_uid": "IL-LAW-2000884", "article": "35"},
                ],
                typical_remedies=["monetary compensation", "repair costs"]),
        ]

    def procedure_model(self) -> List[str]:
        """IL small claims procedure adapted from the ТЗ §12 general model
        and the Courts Law s.62 (just and speedy determination)."""
        return [
            "registration", "competence", "claims", "defence",
            "evidence_submission", "disputed_matters", "admissibility",
            "clarifications", "arguments", "objections", "closing",
            "fact_finding", "norm_application", "decision", "audit", "review",
        ]

    def evidence_rules(self) -> dict:
        return {
            "default": "ADMISSIBLE",
            "legal_basis": "IL Courts Law 5744-1984 s.62(a): the small claims "
                           "court may accept any evidence even if inadmissible "
                           "under the Evidence Ordinance (state witness "
                           "immunities excepted)",
            "rules": [
                {"applies": lambda it: it.kind == "witness_statement"
                                       and it.submitted_by == "neutral",
                 "verdict": "ADMISSIBLE",
                 "reason": "witness statements are admissible (s.62(a))"},
                {"applies": lambda it: bool(it.synthetic_flag),
                 "verdict": "ADMISSIBLE",
                 "reason": "admissible with an explicit reliability limit: "
                           "the detector flag is an indication, never a "
                           "finding of forgery"},
            ],
        }

    def currency(self) -> str:
        return "ILS"

    def document_forms(self) -> List[dict]:
        return [
            {"form_id": "claim_statement",
             "title": "כתב תביעה — תביעה קטנה",
             "fields": ["parties", "amount", "cause of action",
                        "facts chronology", "evidence list"],
             "note": "small claims are filed digitally; the fee is 1% of the "
                     "claim (minimum ~50 ILS) — verify the current official "
                     "schedule before filing"},
            {"form_id": "settlement_agreement",
             "title": "הסכם פשרה/גישור",
             "fields": ["parties", "obligations", "payment schedule",
                        "release clause"],
             "note": "the system exports the draft; electronic signature "
                     "validity must be confirmed per law (see "
                     "LEGAL_COMPLIANCE_REPORT.md)"},
        ]

    def applicability_limits(self) -> List[str]:
        return [
            "Criminal matters: excluded from autonomous processing (ТЗ §29).",
            "Family disputes: excluded (ТЗ §29).",
            "Cases involving risk to life, violence or severe power "
            "imbalance: excluded from autonomous public resolution; only "
            "informational analysis with human counsel referral.",
            "Only small civil disputes of the categories in §29 (refund, "
            "unpaid services, unreturned debts, property damage, simple "
            "contract breaches, consumer disputes, selected tenancy "
            "disputes) are processed autonomously.",
        ]
