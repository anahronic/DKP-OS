# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.agents.roles — the eight court roles (ТЗ §11.1–§11.8).

All roles produce *structured* outputs built by the deterministic
engines; the optional LLM provider only phrases explanations around
them.  The AI Legal Auditor (§11.6) verifies every cited norm and
precedent against the corpus (real verification, not generation).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..core.epistemic import OutputState
from .base import Agent, AgentAccessLog, ContextFilter
from .llm_provider import AIProvider


# ---------------------------------------------------------------------------
# §11.1 / §11.2 — AI Lawyer A / B
# ---------------------------------------------------------------------------

class AILawyer(Agent):
    """Represents one side.  In one-sided mode (§11.2, hypothetical position)
    use ``hypothetical=True``: outputs are explicitly labelled HYPOTHETICAL
    and never presented as statements of the absent party."""

    def __init__(self, side: str, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None,
                 hypothetical: bool = False):
        role = {"A": "lawyer_a", "B": "lawyer_b"}[side]
        super().__init__(role, provider, log)
        self.side = side
        self.hypothetical = hypothetical

    def build_argument(self, case: Case, evidence: EvidenceGraph,
                       strategy: dict) -> dict:
        """Structure the party's position: claims, supporting evidence,
        applicable norms, expected counter-arguments, risks."""
        claims = [c for c in case.claims if c.party == self.side]
        supported = []
        for c in claims:
            for sid in c.supports_statement_ids:
                st = case.statements.get(sid)
                if st is None:
                    continue
                corr = evidence.independent_corroboration(sid, self.side)
                supported.append({
                    "statement": sid,
                    "text": st.text,
                    "evidence_count": corr,
                    "state": st.state.value,
                })
        return {
            "role": self.role,
            "mode": "HYPOTHETICAL" if self.hypothetical else "REPRESENTATION",
            "claims": [{
                "claim_id": c.claim_id, "kind": c.kind, "amount": c.amount,
                "legal_basis": c.legal_basis} for c in claims],
            "supported_statements": supported,
            "strategy_id": strategy.get("strategy_id"),
            "warning": ("hypothetical position of the absent party; "
                        "NOT a statement of a real person") if self.hypothetical else None,
        }

    def cross_examine(self, opponent_statements: List[dict]) -> List[dict]:
        """Questions/objections to the opponent's statements: one question
        per statement whose state is not ESTABLISHED."""
        out = []
        for s in opponent_statements:
            if s.get("state") != "ESTABLISHED":
                out.append({"statement": s.get("id"),
                            "question": f"how is '{s.get('text', '')[:60]}' "
                                        f"substantiated by admissible evidence?"})
        return out


# ---------------------------------------------------------------------------
# §11.3 — AI Judge
# ---------------------------------------------------------------------------

class AIJudge(Agent):
    """In Legal Court mode applies legislation and precedent rules.
    In DKP Justice mode it has NO authority to change the computational
    result (structurally impossible: it only formats JusticeEngine output)."""

    def __init__(self, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        super().__init__("judge", provider, log)

    def render_legal_court_verdict(self, computation: dict) -> dict:
        """Format the deterministic rules-engine verdict with full grounds."""
        return {
            "role": "judge",
            "mode": "legal_court",
            "verdict": computation.get("verdict"),
            "established_facts": computation.get("established_facts"),
            "applicable_norms": computation.get("applicable_norms"),
            "rejected_evidence": computation.get("rejected_evidence"),
            "reasoning_steps": computation.get("reasoning_steps"),
            "uncertainty": computation.get("uncertainty"),
            "note": ("judge renders the deterministic computation; it cannot "
                     "alter it in DKP mode"),
        }

    def render_dkp_verdict(self, consequence_vector_dict: dict) -> dict:
        """DKP mode: present the Consequence Vector; no discretionary power."""
        return {
            "role": "judge",
            "mode": "dkp_justice",
            "consequence_vector": consequence_vector_dict,
            "note": "DKP Justice is computed, not adjudicated",
        }


# ---------------------------------------------------------------------------
# §11.4 — AI Prosecutor / Opposition
# ---------------------------------------------------------------------------

class AIOpposition(Agent):
    """Independent critic of the strategy / hypothetical prosecutor."""

    def __init__(self, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        super().__init__("opposition", provider, log)

    def critique(self, case: Case, strategy: dict) -> dict:
        weaknesses = []
        for sid, st in sorted(case.statements.items()):
            if st.state.value in ("ASSERTED", "UNKNOWN") and st.party != "neutral":
                weaknesses.append({
                    "statement": sid,
                    "issue": "uncorroborated party assertion; opponent will "
                             "demand proof",
                    "severity": "high" if st.is_fact_claim else "medium",
                })
        limit_issues = [c for c in case.claims
                       if c.amount is not None and c.amount > 39900]
        for c in limit_issues:
            weaknesses.append({
                "claim": c.claim_id,
                "issue": "claim above small-claims monetary limit "
                         "(IL Courts Law s.60, 39,900 ILS as of 2025-12-22)",
                "severity": "procedural",
            })
        return {"role": "opposition", "critique_of": strategy.get("strategy_id"),
                "weaknesses": weaknesses}


# ---------------------------------------------------------------------------
# §11.5 — AI Evidence Examiner
# ---------------------------------------------------------------------------

class AIEvidenceExaminer(Agent):
    """Analyses evidence and contradictions (ТЗ §11.5)."""

    def __init__(self, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        super().__init__("examiner", provider, log)

    def examine(self, evidence: EvidenceGraph) -> dict:
        items = [evidence.items[k] for k in sorted(evidence.items)]
        findings = []
        for it in items:
            if it.admissibility == "ADMISSIBLE" and not it.sha256:
                findings.append({"evidence": it.evidence_id,
                                "finding": "no integrity hash registered"})
            if it.synthetic_flag:
                findings.append({"evidence": it.evidence_id,
                                 "finding": f"synthetic-content flag present "
                                            f"({it.synthetic_flag}); indication only, "
                                            f"not a finding of forgery"})
        contradictions = [
            {"from": e.from_ev, "to": e.to_ev} for e in evidence.edges
            if e.relation == "contradicts"]
        duplicates = [
            {"from": e.from_ev, "to": e.to_ev} for e in evidence.edges
            if e.relation == "duplicates"]
        return {
            "role": "examiner",
            "total": len(items),
            "admissible": sum(1 for i in items if i.admissibility == "ADMISSIBLE"),
            "findings": findings,
            "contradiction_pairs": contradictions,
            "duplicate_pairs": duplicates,
        }


# ---------------------------------------------------------------------------
# §11.6 — AI Legal Auditor
# ---------------------------------------------------------------------------

class AILegalAuditor(Agent):
    """Verifies existence and applicability of every cited norm, article
    and precedent against the corpus (ТЗ §24).  A citation that does not
    resolve to a VERIFIED corpus document is marked UNVERIFIED and the
    conclusion resting on it is blocked or explicitly flagged."""

    def __init__(self, corpus, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        super().__init__("auditor", provider, log)
        self.corpus = corpus   # LegalSearch

    def audit_citations(self, citations: List[dict]) -> dict:
        results = []
        for c in citations:
            citation_text = c.get("text") or c.get("title", "")
            # structured doc_uid citation (IL-LAW-..., DKP-PROTOCOL-...):
            # resolve directly through the corpus store — exact lookup
            stripped = citation_text.strip()
            if stripped.startswith(("IL-", "DKP-")):
                doc_uid = stripped.split()[0]
                doc = (self.corpus.store.get(doc_uid)
                       if hasattr(self.corpus, "store") else None)
                verified = bool(doc and
                                doc.verification_status == "VERIFIED_OFFICIAL")
                results.append({
                    "citation": citation_text,
                    "resolved": doc is not None,
                    "verified": verified,
                    "doc_uids": [doc_uid] if doc else [],
                    "action": "OK" if verified else
                              ("FLAG_UNVERIFIED" if doc else
                               "BLOCK_OR_FLAG_NONEXISTENT"),
                })
                continue
            res = self.corpus.exact_reference(citation_text)
            if not res.hits:
                res = self.corpus.full_text(citation_text, limit=5)
            verified = any(h.verification_status == "VERIFIED_OFFICIAL"
                           for h in res.hits)
            results.append({
                "citation": citation_text,
                "resolved": bool(res.hits),
                "verified": verified,
                "doc_uids": [h.doc_uid for h in res.hits],
                "action": "OK" if verified else
                          ("FLAG_UNVERIFIED" if res.hits else "BLOCK_OR_FLAG_NONEXISTENT"),
            })
        return {
            "role": "auditor",
            "total": len(results),
            "verified": sum(1 for r in results if r["verified"]),
            "unresolved": sum(1 for r in results if not r["resolved"]),
            "results": results,
            "invariant": ("no legal conclusion may rely on an unresolved "
                          "citation (ТЗ §24)"),
        }


# ---------------------------------------------------------------------------
# §11.7 — AI Mediator
# ---------------------------------------------------------------------------

class AIMediator(Agent):
    """Helps the parties reach a voluntary agreement (ТЗ §16)."""

    def __init__(self, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        super().__init__("mediator", provider, log)

    def propose_options(self, case: Case, forecast: dict) -> List[dict]:
        """Deterministic settlement options from case data."""
        opts = []
        claims = [c for c in case.claims if c.party == "A"]
        total = sum(c.amount or 0 for c in claims)
        if total > 0:
            opts.append({"option_id": "full_compensation",
                         "amount": total,
                         "terms": "full payment of the claimed amount"})
            opts.append({"option_id": "partial_compensation",
                         "amount": round(total * 0.6, 2),
                         "terms": "partial payment, release of claims"})
            opts.append({"option_id": "payment_schedule",
                         "amount": total,
                         "terms": "full amount in instalments over 3-6 months"})
        opts.append({"option_id": "re_performance",
                     "amount": None,
                     "terms": "the service/good is re-performed or replaced"})
        for o in opts:
            o["expected_court_alternative"] = forecast
            o["note"] = ("settlement proposals are informational; the system "
                         "does not execute or enforce them")
        return opts


# ---------------------------------------------------------------------------
# §11.8 — AI Appeal Reviewer
# ---------------------------------------------------------------------------

class AIAppealReviewer(Agent):
    """Independently checks grounds for revisiting a result (ТЗ §25)."""

    GROUNDS = ["new_evidence", "error_found", "wrong_edition_of_law",
               "wrong_responsibility_attribution", "source_contradiction",
               "procedural_violation", "epistemic_boundary_violation",
               "computation_integrity_violation"]

    def __init__(self, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        super().__init__("appeal_reviewer", provider, log)

    def review(self, grounds: List[str], evidence: dict) -> dict:
        valid = [g for g in grounds if g in self.GROUNDS]
        if not valid:
            return {"role": "appeal_reviewer", "admissible": False,
                    "reason": "no recognised ground (DKP-4-ERROR-001)"}
        return {
            "role": "appeal_reviewer",
            "admissible": True,
            "grounds": valid,
            "note": ("previous results are never overwritten; the dispute "
                     "creates a new evaluation event (EB §7.2)"),
            "required_next": "file_dispute",
        }
