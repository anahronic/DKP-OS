# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.audit.report — verifiable decision reports (ТЗ §24).

Every decision is accompanied by a report with: established facts,
disputed matters, used and rejected evidence, applied norms with exact
citations and versions of normative documents, grounds of conclusions,
computed results, uncertainty, limitations, and grounds for re-examination.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Dict, List, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..court.legal_il import LegalCourtVerdict
from .verifier import CitationVerifier, FabricatedDecisionDetector


class AuditReportBuilder:
    def __init__(self, verifier: Optional[CitationVerifier] = None,
                 decision_detector: Optional[FabricatedDecisionDetector] = None):
        self.verifier = verifier
        self.detector = decision_detector

    def build(self, case: Case, evidence: EvidenceGraph,
              verdict: LegalCourtVerdict,
              corpus_version: str = "seed-0.1.0") -> dict:
        used = [evidence.items[k].as_dict() for k in sorted(evidence.items)
                if evidence.items[k].admissibility == "ADMISSIBLE"]
        rejected = [evidence.items[k].as_dict() for k in sorted(evidence.items)
                    if evidence.items[k].admissibility == "INADMISSIBLE"]
        report = {
            "report_kind": "dkp_court_audit_report",
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "case": {
                "case_id": case.case_id, "title": case.title,
                "jurisdiction": case.jurisdiction,
            },
            "established_facts": [
                {"statement_id": s.statement_id, "text": s.text}
                for s in case.established_facts()],
            "disputed_matters": [
                {"statement_id": s.statement_id, "text": s.text,
                 "state": s.state.value}
                for s in case.disputed_facts()],
            "unknown_matters": [
                {"statement_id": s.statement_id, "text": s.text}
                for s in case.unknowns()],
            "used_evidence": used,
            "rejected_evidence": rejected,
            "applied_norms": self._verify_norms(verdict.applicable_norms),
            "grounds": verdict.reasoning_steps,
            "verdict": {
                "verdict": verdict.verdict,
                "state": verdict.state.value,
                "awarded_amount": verdict.awarded_amount,
                "reason": verdict.reason,
            },
            "computation": {
                "inputs_hash": None,  # filled for DKP computations
                "elements": [e.__dict__ for e in verdict.elements],
            },
            "uncertainty": verdict.uncertainty,
            "limitations": [
                "deterministic rules-engine output for the small-claims forum "
                "of the IL jurisdiction package (v0.1.0)",
                "no court-decision corpus is loaded; no precedent-based "
                "reasoning is claimed",
                "register citations are as of the corpus version below "
                "(origin and date: corpus provenance record)",
            ],
            "grounds_for_reexamination": [
                "new admissible evidence (DKP-4-ERROR-001 appeal)",
                "error found in the computation",
                "wrong edition of the law applied",
                "contradiction between sources",
                "procedural rule violation",
                "epistemic boundary violation",
            ],
            "corpus_version": corpus_version,
        }
        report["report_digest"] = self._digest(report)
        return report

    def _verify_norms(self, norms: List[dict]) -> List[dict]:
        """Structured verification: every cited norm's doc_uid must resolve
        to a corpus document; its official status is checked directly."""
        out = []
        store = self.verifier.search.store if self.verifier else None
        for n in norms or []:
            entry = dict(n)
            if store is not None and n.get("doc_uid", "").startswith(("IL-", "DKP-")):
                doc = store.get(n["doc_uid"])
                entry["citation_verification"] = (
                    "OK" if doc and doc.verification_status == "VERIFIED_OFFICIAL"
                    else ("FLAG_UNVERIFIED" if doc else "BLOCK_NONEXISTENT"))
                entry["verification_detail"] = (
                    f"resolved: {doc.title}" if doc else
                    "no corpus document with this id")
            else:
                entry["citation_verification"] = "NOT_CHECKED"
            out.append(entry)
        return out

    @staticmethod
    def _digest(report: dict) -> str:
        payload = json.dumps(report, ensure_ascii=False, sort_keys=True,
                             default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
