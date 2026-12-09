# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.api.app — the application service wiring all subsystems.

v0.2.0: every case operation is executed by an authenticated Principal
(ТЗ-002 §11).  The REST API, MCP interface and CLI all authorise through
AuthService.authorize — no interface bypasses the model.  The party role of
the actor is derived from case MEMBERSHIP, never from client input.

Local research mode (single-user, explicit): CourtApp(local_mode=True)
creates a synthetic local principal for CLI/local deployments (§24: до
завершения независимого аудита разрешён только локальный исследовательский
режим; сервер по умолчанию требует реальную аутентификацию).  The same
authorisation path is used — the local principal must be a member of the
case, exactly like any other principal.

Encryption by default (§13): case payloads and evidence files are stored
as AES-256-GCM blobs (SecureCaseStore).  Case materials never enter the
corpus FTS index (only the public legal corpus is indexed) and never enter
diagnostics.
"""
from __future__ import annotations

import base64
import json
import os
import time
from typing import Dict, List, Optional

from ..agents.analyzer import analyze_intake
from ..agents.llm_provider import RuleBasedProvider
from ..agents.providers import ProviderRegistry
from ..agents.roles import AILegalAuditor, AIOpposition
from ..audit.article_verifier import ArticleVerifier
from ..audit.report import AuditReportBuilder
from ..audit.verifier import CitationVerifier, FabricatedDecisionDetector
from ..case.case_builder import Case, Claim, DamageAssessment, Party
from ..case.evidence import (EvidenceGraph, assess_admissibility,
                             register_evidence)
from ..case.semantic import parse_case_assertions
from ..corpus.builder import (CorpusBuilder, FullTextLawSource,
                              ProtocolSource, RegisterSource,
                              VerifiedFactsSource)
from ..corpus.coverage import CoverageReportBuilder
from ..corpus.graph import LegalKnowledgeGraph
from ..corpus.search import LegalSearch
from ..corpus.store import CorpusStore
from ..court.comparative import ComparativeJustice
from ..court.legal_il import IsraelSmallClaimsEngine
from ..court.simulation import CourtSimulator
from ..court.strategy import StrategyOptimizer
from ..jurisdictions.israel.provider import IsraelProvider
from ..ports.adapters import (AIProviderAdapter, ComputeEngineAdapter,
                              IdentityAdapter, IntegrationStatus,
                              JusticeEngineAdapter, OracleAdapter,
                              integration_matrix)
from ..privacy.casestore import SecureCaseStore
from ..privacy.crypto import AccessJournal
from ..security.auth import AuthError, PermissionDenied, Principal, AuthService
from ..security.validation import ContentScreen, ValidationError, \
    validate_text
from ..settlement.engine import SettlementEngine
from ..settlement.negotiation import DisputeRoom

# The bundled seed (hand-verified facts only) ships with the package; the
# legal corpus itself (register, protocols, statute texts) is NOT part of the
# code: it is obtained from permitted sources by the legal data store
# (corpus/acquisition.py, S-26) or given as an assembled corpus directory
# (``corpus_source`` / env DKP_COURT_CORPUS).
BUNDLED_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
# DKP OS: runtime data never goes into the package directory (read-only in an
# installed application); default — the user's profile.
DATA_DIR = os.environ.get("DKP_COURT_DATA",
                          os.path.join(os.path.expanduser("~"), ".dkp-court",
                                       "data"))
CORPUS_KINDS = ("register", "protocols", "texts", "verified", "files",
                "open_texts")

LOCAL_USER = "local-research"


class CourtApp:
    """Facade over the whole product (used by REST + MCP + CLI + tests)."""

    def __init__(self, data_dir: Optional[str] = None,
                 db_path: Optional[str] = None,
                 build_corpus: bool = True,
                 local_mode: bool = False,
                 corpus_source: Optional[str] = None,
                 pdf_extractor=None,
                 key_store=None):
        self.data_dir = os.path.abspath(data_dir or DATA_DIR)
        # DKP OS: assembled corpus to seed from; PDF text extractor
        # ((path) -> (text, name)); key store for the case master keys
        # (DKP OS Secret Store, see privacy.casestore.KeyRing)
        self.corpus_source = corpus_source or os.environ.get(
            "DKP_COURT_CORPUS") or None
        self.pdf_extractor = pdf_extractor
        self._legal_data = None
        os.makedirs(self.data_dir, exist_ok=True)
        self.db_path = db_path or os.path.join(self.data_dir, "corpus.db")
        self.store = CorpusStore(self.db_path)
        self.search = LegalSearch(self.store)
        self.verifier = CitationVerifier(self.search)
        self.article_verifier = ArticleVerifier(self.search, self.store)
        self.decision_detector = FabricatedDecisionDetector(self.search)
        self.jurisdiction = IsraelProvider()
        self.engine = IsraelSmallClaimsEngine(self.jurisdiction)
        self.simulator = CourtSimulator(self.engine)
        self.comparative = ComparativeJustice(self.engine, self.simulator)
        self.auditor = AILegalAuditor(self.search)
        self.audit_builder = AuditReportBuilder(self.verifier,
                                                self.decision_detector)
        self.screen = ContentScreen()
        self.journal = AccessJournal(os.path.join(self.data_dir, "access_log.jsonl"))
        self.ports = {
            "simulation": None, "justice": JusticeEngineAdapter(),
            "oracle": OracleAdapter(), "ai": None,
            "compute": ComputeEngineAdapter(), "identity": IdentityAdapter(),
        }
        # --- v0.2.0 security & storage --------------------------------------
        self.auth = AuthService(os.path.join(self.data_dir, "users.db"))
        self.case_store = SecureCaseStore(
            os.path.join(self.data_dir, "cases.db"), self.data_dir,
            key_store=key_store)
        self.providers = ProviderRegistry(RuleBasedProvider())
        self.ports["ai"] = AIProviderAdapter(RuleBasedProvider())
        self.coverage = CoverageReportBuilder(self.store, self.jurisdiction)
        self.local_mode = bool(local_mode)
        self._local_principal: Optional[Principal] = None
        # serialise case mutations (parallel-submission red-team fix, §25)
        import threading as _threading
        self._case_write_lock = _threading.RLock()
        if build_corpus:
            self.ensure_corpus()

    # ------------------------------------------------------------------ auth

    def principal_from_token(self, token: Optional[str]) -> Principal:
        return self.auth.principal_for_token(token or "")

    def _actor(self, principal: Optional[Principal]) -> Principal:
        """Resolve the acting principal.  In local research mode the local
        principal is used (same authorisation path); on the server, a
        missing principal is an authentication error."""
        if principal is not None:
            return principal
        if self.local_mode:
            self._init_local()
            return self._local_principal  # type: ignore[return-value]
        raise AuthError("authentication required (no principal)")

    _local_password = "local-research-mode"

    def _init_local(self) -> None:
        if self._local_principal is None:
            try:
                self.auth.register(LOCAL_USER, self._local_password)
            except AuthError:
                pass
            token = self.auth.login(LOCAL_USER, self._local_password)
            self._local_principal = self.auth.principal_for_token(token)

    # ------------------------------------------------------------------ corpus

    def ensure_corpus(self, force: bool = False) -> dict:
        stats = self.store.stats()
        if stats["documents"] > 0 and not force:
            return {"status": "already_built", "stats": stats}
        import shutil
        bundled = os.path.normpath(os.path.join(BUNDLED_DATA_DIR, "corpus"))
        target = os.path.join(self.data_dir, "corpus")
        # seed parts missing in the data directory: the assembled corpus
        # first, the bundled verified facts always
        for seed in (self.corpus_source, bundled):
            if not seed or os.path.abspath(seed) == os.path.abspath(target):
                continue
            for sub in CORPUS_KINDS:
                src = os.path.join(seed, sub)
                if os.path.isdir(src) and \
                        not os.path.isdir(os.path.join(target, sub)):
                    shutil.copytree(src, os.path.join(target, sub))
            prov = os.path.join(seed, "provenance.json")
            if os.path.isfile(prov) and not os.path.exists(
                    os.path.join(target, "provenance.json")):
                shutil.copyfile(prov, os.path.join(target, "provenance.json"))
        reg = os.path.join(target, "register")
        prot = os.path.join(target, "protocols")
        builder = CorpusBuilder(self.store, target)
        if os.path.isdir(reg):
            builder.add_source(RegisterSource(reg))
        if os.path.isdir(prot):
            builder.add_source(ProtocolSource(
                prot, os.path.join(prot, "SHA256SUMS.txt"),
                repo_commit="aad3e86ca293d61c7c6d3a0a05741d23676f0e18",
                repo_url="https://github.com/anahronic/World"))
        texts = os.path.join(target, "texts")
        if os.path.isdir(texts):
            builder.add_source(FullTextLawSource(texts, target,
                                                 self.pdf_extractor))
        open_texts = os.path.join(target, "open_texts")
        if os.path.isdir(open_texts):
            from ..corpus.builder import OpenConsolidatedTextSource
            builder.add_source(OpenConsolidatedTextSource(open_texts))
        facts = os.path.join(target, "verified", "il_facts.json")
        if os.path.exists(facts):
            builder.add_source(VerifiedFactsSource(facts))
        return builder.build()

    # ------------------------------------------------------------ legal data
    @property
    def legal_data(self):
        """Versioned legal data obtained from permitted sources (S-26)."""
        if self._legal_data is None:
            from ..corpus.acquisition import LegalDataStore
            self._legal_data = LegalDataStore(
                os.path.join(self.data_dir, "legal_data"))
        return self._legal_data

    def refresh_corpus(self) -> dict:
        """Assemble the active verified data versions into the corpus
        directory and rebuild the index.  Integrity failure — refusal; the
        previous corpus stays in place."""
        target = os.path.join(self.data_dir, "corpus")
        assembled = self.legal_data.assemble(target)
        report = self.ensure_corpus(force=True)
        return {"assembled": assembled, "report": report}

    def corpus_stats(self) -> dict:
        return self.store.stats()

    def corpus_search(self, query: str, mode: str = "fts") -> dict:
        if mode == "reference":
            res = self.search.exact_reference(query)
        elif mode == "temporal":
            res = self.search.applicable_laws(query, "2026-12-03")
        else:
            res = self.search.full_text(query)
        return {"mode": res.mode, "query": res.query, "note": res.note,
                "hits": [h.__dict__ for h in res.hits]}

    def corpus_document(self, doc_uid: str) -> dict:
        d = self.store.get(doc_uid)
        if d is None:
            return {"error": "not found", "doc_uid": doc_uid}
        return d.as_dict()

    def knowledge_graph(self) -> dict:
        return LegalKnowledgeGraph().build_from_store(self.store).stats()

    def coverage_report(self, category: Optional[str] = None) -> dict:
        return self.coverage.report(category)

    # ------------------------------------------------------------------ cases

    def create_case(self, principal: Optional[Principal], title: Optional[str],
                    description: str, language: str = "auto") -> dict:
        actor = self._actor(principal)
        title = validate_text(title, "title", 300)  # empty title rejected
        description = validate_text(description, "description", 20000)
        screening = self.screen.screen(description)
        analysis = analyze_intake(description, self.jurisdiction)
        case_count = self.case_store.db.execute(
            "SELECT COUNT(*) FROM cases").fetchone()[0]
        case = Case(
            case_id=f"CASE-{int(time.time())}-{case_count + 1:04d}",
            title=title, user_description=description,
            case_type=analysis.category if analysis.category != "needs_clarification"
            else "small_claim")
        case.add_party(Party("A", actor.username))
        case.add_party(Party("B", "Respondent", represented_by_ai="lawyer_b"))
        for fact in analysis.facts:
            case.add_statement(fact, party="A")
        for i, d in enumerate(analysis.dates_found[:20]):
            case.add_event(d, f"user-provided event {i + 1}")
        amounts = analysis.amounts_found
        main_amount = max(amounts) if amounts else None
        if analysis.category != "needs_clarification":
            for coa in analysis.possible_claims:
                case.add_claim(Claim(
                    claim_id=f"CL-{len(case.claims) + 1:03d}", party="A",
                    kind=coa["action_id"], amount=main_amount,
                    legal_basis=[{"doc_uid": e["doc_uid"],
                                  "article": e["article"]}
                                 for e in coa["elements"]][:3]))
        if main_amount:
            case.damages.append(DamageAssessment(
                kind="material", description="claimed damages",
                amount=main_amount))
        # membership: creator becomes party A; store encrypted (§13)
        self.auth.create_case_membership(actor, case.case_id, "A")
        ev = EvidenceGraph()
        self._persist(actor, case, ev)
        self.journal.record(actor.user_id, case.case_id, "create_case")
        return {
            "case_id": case.case_id,
            "screening": {"injection_risk": screening.injection_risk,
                          "matches": screening.matches[:10]},
            "analysis": analysis.as_dict(),
            "case_summary": case.summary(),
        }

    def get_case(self, case_id: str) -> Optional[Case]:
        return self.case_store.load_case(case_id)

    def analyze_case(self, principal: Optional[Principal],
                     case_id: str) -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "read_case")
        analysis = analyze_intake(case.user_description, self.jurisdiction)
        citations = []
        for coa in analysis.possible_claims:
            for el in coa["elements"]:
                doc = self.store.get(el["doc_uid"])
                citations.append({
                    "text": f"{el['doc_uid']} section {el['article']}",
                    "doc_uid": el["doc_uid"],
                    "article": el["article"],
                    "resolved": doc is not None,
                    "verified": (doc is not None
                                 and doc.verification_status == "VERIFIED_OFFICIAL"),
                })
        verified = sum(1 for c in citations if c["verified"])
        resolved = sum(1 for c in citations if c["resolved"])
        audit = {"total": len(citations), "verified": verified,
                 "resolved": resolved,
                 "results": [{"citation": c["text"],
                              "resolved": c["resolved"],
                              "verified": c["verified"],
                              "doc_uids": [c["doc_uid"]] if c["resolved"] else [],
                              "action": "OK" if c["verified"] else
                              ("FLAG_UNVERIFIED" if c["resolved"]
                               else "BLOCK_OR_FLAG_NONEXISTENT")}
                             for c in citations],
                 "invariant": "no legal conclusion may rely on an unresolved "
                              "citation (ТЗ §24)"}
        self.journal.record(actor.user_id, case_id, "analyze_case")
        return {"case_id": case_id, "analysis": analysis.as_dict(),
                "citation_audit": audit}

    def add_evidence(self, principal: Optional[Principal], case_id: str,
                     kind: str, title: str,
                     content_b64: Optional[str] = None,
                     content_text: Optional[str] = None,
                     party_asserted: Optional[str] = None) -> dict:
        """Register evidence.  The submitting party is DERIVED from the
        actor's membership; a client-supplied party value is only checked
        for consistency (and rejected on mismatch) — never trusted."""
        actor = self._actor(principal)
        party = self.auth.authorize(actor, case_id, "submit_evidence")
        if party_asserted is not None and party_asserted != party:
            raise PermissionDenied(
                f"client-supplied party '{party_asserted}' contradicts the "
                f"membership-derived role '{party}' — party parameters are "
                "never trusted (ТЗ-002 §11)")
        if content_b64:
            data = base64.b64decode(content_b64)
        elif content_text is not None:
            data = content_text.encode("utf-8")
        else:
            raise ValidationError("either content_b64 or content_text required")
        if len(data) > 5_000_000:
            raise ValidationError("evidence too large (>5MB)")
        screening = self.screen.screen(data.decode("utf-8", errors="replace")
                                       [:5000])
        item = register_evidence(data, kind, title, party)
        if screening.injection_risk:
            item.reliability_limits.append(
                "embedded instruction-like content detected and neutralised "
                "for LLM contexts; original stored unchanged")
        assess_admissibility(item, self.jurisdiction.evidence_rules())
        # serialise the load-modify-persist cycle: the case is reloaded
        # INSIDE the lock (parallel-submission red-team fix, §25)
        with self._case_write_lock:
            case = self._require_case(actor, case_id, "submit_evidence")
            ev = self._load_evidence(case_id)
            ev.add(item)
            case.evidence_ids.append(item.evidence_id)
            # encrypted evidence file storage (§13)
            self.case_store.save_evidence_file(
                case_id, item.evidence_id, title, data)
            self._persist(actor, case, ev)
        self.journal.record(actor.user_id, case_id,
                            "submit_evidence", item.evidence_id)
        return item.as_dict()

    def link_evidence(self, principal: Optional[Principal], case_id: str,
                      evidence_id: str,
                      supports: Optional[List[str]] = None,
                      contradicts: Optional[List[str]] = None,
                      relation_to: Optional[str] = None,
                      relation: str = "corroborates") -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "link_evidence")
        ev = self._load_evidence(case_id)
        if evidence_id not in ev.items:
            return {"error": "unknown evidence id"}
        item = ev.items[evidence_id]
        item.supports_statement_ids = supports or []
        item.contradicts_statement_ids = contradicts or []
        if relation_to:
            ev.link(evidence_id, relation_to, relation)
        states = {}
        for sid in set(item.supports_statement_ids + item.contradicts_statement_ids):
            if sid not in case.statements:
                continue
            corr = ev.independent_corroboration(sid, case.statements[sid].party)
            contra = ev.contradictions_of(sid)
            states[sid] = case.evaluate_statement(
                sid, corr, contra,
                admissible=item.admissibility == "ADMISSIBLE").value
        with self._case_write_lock:
            self._persist(actor, case, ev)
        return {"evidence_id": evidence_id, "statement_states": states}

    # ------------------------------------------------------------------ court

    def run_simulation(self, principal: Optional[Principal], case_id: str,
                       n_runs: int = 1) -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "run_simulation")
        if n_runs < 1 or n_runs > 1000:
            raise ValidationError("n_runs must be within [1, 1000]")
        report = self.simulator.run_series(
            case, self._load_evidence(case_id), n_runs=n_runs)
        self.journal.record(actor.user_id, case_id, "run_simulation",
                           {"n_runs": n_runs})
        return report.as_dict()

    def dkp_justice(self, principal: Optional[Principal],
                    case_id: str) -> dict:
        """DKP Justice for a civil case (§16 audited).

        v0.2.0: no jurisdictional threshold (39,900 ILS) inside DKP
        Justice.  The economic-channel mapping is an EXPERIMENTAL research
        mapping with an explicitly supplied bound parameter; the normative
        δίκη output carries its own provenance and the research mapping is
        marked as such, separated from the normative result."""
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "dkp_justice")
        from ..core.axioms import evaluate_axioms
        from ..core.identity import AttributionBinding, bind_responsibility
        from ..court.comparative import build_civil_impact_set
        amounts = [c.amount for c in case.claims if c.amount]
        if not amounts:
            return {
                "case_id": case_id,
                "state": "INDETERMINATE",
                "reason": "no measurable impact quantities in the case model "
                          "(SPECIFICATION_GAP: no PTL-verified impact data)",
            }
        amount = max(amounts)
        iset, bound_used = build_civil_impact_set(amount)
        resp = {
            "economic_assets": bind_responsibility(
                "economic_assets",
                [AttributionBinding(
                    channel="economic_assets", subject_id="B",
                    weight=1.0,
                    causal_chain="user-asserted attribution (NOT PTL-verified); "
                                 "research mapping only")],
                confidence=0.6),
        }
        cv = self.ports["justice"].compute(
            action_id=f"case:{case_id}", impact=iset,
            responsibility=resp, axioms=evaluate_axioms(),
            simulation_context=True)
        restitution = cv.domain("Restitution")
        ils_equivalent = None
        if restitution and restitution.magnitude is not None:
            ils_equivalent = float(restitution.magnitude) * bound_used
        return {
            "case_id": case_id,
            "consequence_vector": cv.as_dict(),
            "digest": cv.digest(),
            "unit_note": (
                "restitution is in normalised channel units (|I| * weight); "
                f"with the EXPERIMENTAL research bound of {bound_used:,.0f} "
                "units the equivalent is approximately "
                f"{round(ils_equivalent, 2):,}" if ils_equivalent is not None
                else "restitution expressed in normalised channel units"),
            "research_mapping": {
                "experimental": True,
                "note": ("the economic_assets channel mapping of a civil "
                         "claim is an EXPERIMENTAL RESEARCH MAPPING with a "
                         "caller-supplied bound; it is NOT a Dikenocracy "
                         "normative rule and carries no jurisdictional "
                         "threshold (v0.1.0's use of the Israeli small-claims "
                         "limit as a bound was removed per ТЗ-002 §16); the "
                         "normative δίκη output requires PTL-verified impact "
                         "measurements which are INTEGRATION_PENDING"),
            },
            "oracle_note": self.ports["oracle"].verify_measurement({})["reason"],
        }

    def comparative_justice(self, principal: Optional[Principal],
                            case_id: str, n_simulations: int = 10) -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "comparative")
        result = self.comparative.compare(
            case, self._load_evidence(case_id),
            filing_date=time.strftime("%Y-%m-%d"),
            n_simulations=n_simulations)
        return result.as_dict()

    def strategy_report(self, principal: Optional[Principal],
                        case_id: str) -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "strategy")
        analysis = analyze_intake(case.user_description, self.jurisdiction)
        optimizer = StrategyOptimizer(analysis.strategies)
        return optimizer.report().as_dict()

    def settlement_options(self, principal: Optional[Principal],
                           case_id: str) -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "settlement_options")
        forecast = self.run_simulation(actor, case_id, n_runs=1)
        engine = SettlementEngine()
        options = engine.generate_options(case, forecast)
        return {
            "case_id": case_id,
            "options": [o.__dict__ for o in options],
            "consequence_view": engine.consequences_view(
                options[0] if options else None, forecast),
        }

    # ------------------------------------------------------- forecast gating

    def reliable_forecast(self, principal: Optional[Principal],
                          case_id: str, n_runs: int = 10) -> dict:
        """Forecast with corpus-coverage gating (§5): when the normative
        coverage for the dispute category is insufficient, the reliable
        forecast is BLOCKED and the missing sources are reported."""
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "run_simulation")
        report = self.coverage.report(case.case_type)
        cat = report["categories"].get(case.case_type)
        if cat is None:
            return {"case_id": case_id, "blocked": True,
                    "reason": f"no normative coverage data is registered "
                              f"for category '{case.case_type}' (ТЗ-002 §5)",
                    "coverage": report}
        if not cat["sufficient_for_reliable_forecast"]:
            return {"case_id": case_id, "blocked": True,
                    "reason": "insufficient normative coverage for a "
                              "reliable legal forecast (ТЗ-002 §5)",
                    "coverage": {"category": cat,
                                 "insufficient_categories":
                                     report["insufficient_categories"]}}
        sim = self.run_simulation(actor, case_id, n_runs)
        return {"case_id": case_id, "blocked": False,
                "coverage": {"category": cat}, "forecast": sim}

    # ---------------------------------------------------------------- dispute flow

    def invite_party_b(self, principal: Optional[Principal],
                       case_id: str) -> dict:
        actor = self._actor(principal)
        self._require_case(actor, case_id, "invite_party")
        token = self.auth.issue_invite(actor, case_id, party="B")
        room = self._room(case_id)
        return {"case_id": case_id, "status": "issued",
                "token": token,
                "note": "single-use, time-limited invitation; declining is "
                        "NOT an admission of liability"}

    def respond_invitation(self, principal: Optional[Principal],
                           case_id: str, token: str,
                           accept: bool) -> dict:
        actor = self._actor(principal)
        if accept:
            case_id_r, party = self.auth.accept_invite(actor, token)
            if case_id_r != case_id:
                raise ValidationError("invitation is for a different case")
            return {"case_id": case_id, "status": "accepted",
                    "party_b_joined": True, "party": party}
        self.auth.decline_invite(token)
        return {"case_id": case_id, "status": "declined",
                "party_b_joined": False,
                "note": "declining is NOT an admission of liability"}

    def joint_facts(self, principal: Optional[Principal], case_id: str) -> dict:
        actor = self._actor(principal)
        self._require_case(actor, case_id, "joint_facts")
        return self._room(case_id).joint_fact_matrix()

    def propose_settlement(self, principal: Optional[Principal], case_id: str,
                           term_ids: Optional[List[str]] = None,
                           terms: Optional[List[dict]] = None) -> dict:
        actor = self._actor(principal)
        party = self.auth.authorize(actor, case_id, "propose_settlement")
        case = self._require_case(actor, case_id, "propose_settlement")
        room = self._room(case_id)
        from ..settlement.engine import SettlementTerm
        options = SettlementEngine().generate_options(
            case, self.run_simulation(actor, case_id, 1))
        by_id = {o.term_id: o for o in options}
        chosen: List[SettlementTerm] = []
        if terms:
            chosen = [SettlementTerm(term_id=t.get("term_id", "OPT-custom"),
                                     kind=t.get("kind", "other"),
                                     description=t.get("description", ""),
                                     amount=t.get("amount"),
                                     schedule=t.get("schedule", []))
                      for t in terms]
        else:
            chosen = [by_id[i] for i in (term_ids or []) if i in by_id]
        if not chosen:
            return {"error": "no terms selected"}
        v = room.propose_settlement(party, chosen)
        self._save_room(actor, case_id, room)
        return {"version": v.as_dict(),
                "export_he": room.settlement.export_text("he"),
                "export_ru": room.settlement.export_text("ru"),
                "export_en": room.settlement.export_text("en")}

    def confirm_settlement(self, principal: Optional[Principal],
                           case_id: str, party: Optional[str] = None) -> dict:
        actor = self._actor(principal)
        derived = self.auth.authorize(actor, case_id, "confirm_settlement")
        room = self._room(case_id)
        room.confirm_settlement(derived)   # party derived from membership
        self._save_room(actor, case_id, room)
        return {"concluded": room.settlement.is_concluded(),
                "export_he": room.settlement.export_text("he"),
                "export_ru": room.settlement.export_text("ru"),
                "export_en": room.settlement.export_text("en")}

    def negotiation_state(self, principal: Optional[Principal],
                          case_id: str) -> dict:
        actor = self._actor(principal)
        self._require_case(actor, case_id, "negotiation_state")
        room = self._room(case_id)
        return {
            "members": self.auth.members_of_case(case_id),
            "negotiation_log": room.negotiation_log,
            "symmetry": room.symmetry_check(),
            "settlement_versions": [v.as_dict() for v in room.settlement.versions],
        }

    # ------------------------------------------------------------------ appeals

    def file_dispute(self, principal: Optional[Principal], case_id: str,
                     trigger: str, new_data_summary: str) -> dict:
        from ..core.error import DisputeEvent, JusticeLedger
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "file_dispute")
        ledger = JusticeLedger()
        ledger.record(case_id, {"snapshot": case.summary()})
        ev = DisputeEvent(
            dispute_id=f"DIS-{case_id}-{int(time.time())}",
            trigger=trigger, new_data_summary=new_data_summary)
        try:
            rec = ledger.file_dispute(
                case_id, ev,
                recompute=lambda inputs: self.run_simulation(actor, case_id, 3),
                base_inputs={})
        except Exception as e:
            return {"filed": False, "reason": str(e)}
        return {"filed": True, "dispute_id": ev.dispute_id,
                "delta": rec.delta,
                "note": "original outputs preserved; new evaluation event "
                        "created (EB §7.2, DKP-4-ERROR-001)"}

    # ------------------------------------------------------------------ audit

    def export_report(self, principal: Optional[Principal],
                      case_id: str) -> dict:
        actor = self._actor(principal)
        case = self._require_case(actor, case_id, "export_report")
        verdict = self.engine.evaluate(
            case, self._load_evidence(case_id),
            filing_date=time.strftime("%Y-%m-%d"))
        report = self.audit_builder.build(
            case, self._load_evidence(case_id), verdict,
            corpus_version=self.corpus_version())
        self.journal.record(actor.user_id, case_id, "export_report")
        return report

    def corpus_version(self) -> str:
        """The legal data a report relies on: the source versions of the
        assembled corpus (its provenance record), otherwise the bundled
        seed facts.  DKP OS: a report must name the register version its
        citations were checked against."""
        docs = self.store.stats()["documents"]
        path = os.path.join(self.data_dir, "corpus", "provenance.json")
        try:
            with open(path, encoding="utf-8") as f:
                kinds = json.load(f).get("kinds") or {}
        except (OSError, ValueError, AttributeError):
            kinds = {}
        parts = [f"{v['source']}@{v['version']}"
                 for _, v in sorted(kinds.items())
                 if isinstance(v, dict) and v.get("source") and v.get("version")]
        return f"{'; '.join(parts) or 'seed-0.2.0'} docs={docs}"

    def verify_citation(self, citation: str, event_date: Optional[str] = None,
                        proposition: Optional[str] = None,
                        conclusion: Optional[str] = None) -> dict:
        v = self.article_verifier.verify(citation, event_date=event_date,
                                         proposition=proposition,
                                         conclusion=conclusion)
        return v.as_dict()

    def integration_status(self) -> dict:
        m = integration_matrix()
        m["llm_providers"] = self.providers.integration_status()
        return m

    # ---------------------------------------------------------------- internals

    def _adversarial(self, case_id: str):
        """Per-case adversarial process (§15), persisted with the case."""
        case = self.case_store.load_case(case_id)
        if case is None:
            raise ValidationError(f"unknown case {case_id}")
        from ..court.adversarial import AdversarialProcess
        proc = getattr(self, "_adversarial_procs", {}).get(case_id)
        if proc is None:
            proc = AdversarialProcess(self.engine)
            self._adversarial_procs = getattr(self, "_adversarial_procs", {})
            self._adversarial_procs[case_id] = proc
        return proc

    def _require_case(self, actor: Principal, case_id: str,
                      action: str) -> Case:
        self.auth.authorize(actor, case_id, action)   # isolation + actions
        case = self.case_store.load_case(case_id)
        if case is None:
            raise ValidationError(f"unknown case: {case_id}")
        return case

    def _persist(self, actor: Principal, case: Case, ev: EvidenceGraph) -> None:
        case._evidence_snapshot = {
            "items": [self._evidence_item_dict(i) for i in
                      (ev.items[k] for k in sorted(ev.items))],
            "edges": [{"from": e.from_ev, "to": e.to_ev,
                       "relation": e.relation} for e in ev.edges],
        }
        self.case_store.save_case(case, actor.user_id)

    @staticmethod
    def _evidence_item_dict(item) -> dict:
        return item.as_dict()

    def _load_evidence(self, case_id: str) -> EvidenceGraph:
        case = self.case_store.load_case(case_id)
        ev = EvidenceGraph()
        if case is None:
            return ev
        snapshot = getattr(case, "_evidence_snapshot", None) or \
            {"items": [], "edges": []}
        from ..case.evidence import EvidenceItem
        for d in snapshot.get("items", []):
            it = EvidenceItem(
                evidence_id=d["evidence_id"], kind=d["kind"],
                title=d["title"], submitted_by=d["submitted_by"],
                sha256=d.get("sha256"), origin=d.get("origin", ""),
                relevance=d.get("relevance", ""))
            it.admissibility = d.get("admissibility", "UNDETERMINED")
            it.admissibility_reason = d.get("admissibility_reason", "")
            it.reliability_limits = d.get("reliability_limits", [])
            it.synthetic_flag = d.get("synthetic_flag")
            it.supports_statement_ids = d.get("supports", [])
            it.contradicts_statement_ids = d.get("contradicts", [])
            ev.add(it)
        for e in snapshot.get("edges", []):
            try:
                ev.link(e["from"], e["to"], e["relation"])
            except (KeyError, ValueError):
                continue
        return ev

    def _room(self, case_id: str) -> DisputeRoom:
        case = self.case_store.load_case(case_id)
        if case is None:
            raise ValidationError(f"unknown case {case_id}")
        room = DisputeRoom(case, self._load_evidence(case_id))
        # restore persisted settlement state if present
        snapshot = getattr(case, "_settlement_state", None)
        if snapshot:
            from ..settlement.engine import SettlementTerm
            for v in snapshot.get("versions", []):
                terms = [SettlementTerm(t["term_id"], t["kind"],
                                        t["description"], t.get("amount"),
                                        t.get("due_date"),
                                        t.get("schedule", []))
                         for t in v.get("terms", [])]
                from ..settlement.engine import SettlementVersion
                sv = SettlementVersion(
                    version_id=v["version_id"], version=v["version"],
                    author=v["author"], terms=terms,
                    note=v.get("note"),
                    confirmed_by=dict(v.get("confirmed_by", {})))
                room.settlement.versions.append(sv)
            uid_b = self.members_any_user_b(case_id)
            if uid_b:
                room.party_b_joined = bool(self.auth.party_for(
                    Principal(uid_b, "party-b", False), case_id))
        return room

    def members_any_user_b(self, case_id: str) -> Optional[str]:
        for uid, party in self.auth.members_of_case(case_id).items():
            if party == "B":
                return uid
        return None

    def _save_room(self, actor: Principal, case_id: str,
                   room: DisputeRoom) -> None:
        case = self.case_store.load_case(case_id)
        if case is None:
            return
        case._settlement_state = {
            "versions": [v.as_dict() for v in room.settlement.versions]}
        self.case_store.save_case(case, actor.user_id)
