# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.api.routes — versioned REST API (FastAPI), auth-enforced.

v0.2.0 (ТЗ-002 §11): every case endpoint requires an authenticated
principal (``Authorization: Bearer <session-or-api-key>``).  The party role
is ALWAYS derived server-side from case membership; request bodies carry no
authorisation-bearing fields.  Unauthenticated and cross-case access is
rejected (case isolation).
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..security.auth import AuthError, PermissionDenied, Principal
from ..security.validation import ValidationError


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=1024)


class LoginIn(BaseModel):
    username: str
    password: str


class CaseIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=1, max_length=20000)
    language: str = "auto"


class EvidenceIn(BaseModel):
    case_id: str
    kind: str
    title: str = Field(min_length=1, max_length=300)
    content_text: Optional[str] = Field(default=None, max_length=200000)
    content_b64: Optional[str] = Field(default=None, max_length=8_000_000)


class LinkIn(BaseModel):
    case_id: str
    evidence_id: str
    supports: Optional[List[str]] = None
    contradicts: Optional[List[str]] = None
    relation_to: Optional[str] = None
    relation: str = "corroborates"


class SimIn(BaseModel):
    case_id: str
    n_runs: int = Field(default=1, ge=1, le=1000)


class RespondIn(BaseModel):
    case_id: str
    token: str
    accept: bool


class SettlementIn(BaseModel):
    case_id: str
    term_ids: Optional[List[str]] = None
    terms: Optional[List[dict]] = None


class DisputeIn(BaseModel):
    case_id: str
    trigger: str
    new_data_summary: str


class AnswerIn(BaseModel):
    case_id: str
    question_id: str
    answer: str = Field(max_length=2000)


def make_router(app) -> APIRouter:
    r = APIRouter(prefix="/api/v1")

    # ---- auth dependency -------------------------------------------------

    def principal(request: Request) -> Principal:
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token:
            raise HTTPException(401, "missing bearer credentials")
        try:
            return app.principal_from_token(token)
        except AuthError as e:
            raise HTTPException(401, str(e))

    def _err(status: int, message: str, kind: str = "error"):
        raise HTTPException(status_code=status,
                            detail={"kind": kind, "message": message})

    # ---- auth endpoints ----------------------------------------------------

    @r.post("/auth/register")
    def register(body: RegisterIn):
        try:
            p = app.auth.register(body.username, body.password)
            token = app.auth.login(body.username, body.password)
            return {"user_id": p.user_id, "username": p.username,
                    "session_token": token}
        except AuthError as e:
            _err(422, str(e), "auth")

    @r.post("/auth/login")
    def login(body: LoginIn):
        try:
            token = app.auth.login(body.username, body.password)
            p = app.principal_from_token(token)
            return {"session_token": token, "user_id": p.user_id,
                    "username": p.username, "is_admin": p.is_admin}
        except AuthError as e:
            _err(401, str(e), "auth")

    @r.post("/auth/logout")
    def logout(request: Request, principal: Principal = Depends(principal)):
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        app.auth.logout(token)
        return {"ok": True}

    @r.get("/auth/me")
    def me(principal: Principal = Depends(principal)):
        return {"user_id": principal.user_id, "username": principal.username,
                "is_admin": principal.is_admin,
                "memberships": app.auth.memberships_of(principal)}

    @r.post("/auth/api-key")
    def api_key(label: str = "", principal: Principal = Depends(principal)):
        return {"api_key": app.auth.create_api_key(principal, label)}

    # ---- system ------------------------------------------------------------

    @r.get("/system/health")
    def health():
        return {"status": "ok", "version": "0.2.0"}

    @r.get("/system/integration-status")
    def integration_status():
        return app.integration_status()

    # ---- corpus (public legal corpus) ---------------------------------------

    @r.get("/corpus/stats")
    def corpus_stats():
        return app.corpus_stats()

    @r.get("/corpus/search")
    def corpus_search(q: str, mode: str = "fts"):
        return app.corpus_search(q, mode)

    @r.get("/corpus/document/{doc_uid}")
    def corpus_document(doc_uid: str):
        d = app.corpus_document(doc_uid)
        if "error" in d:
            raise HTTPException(404, d)
        return d

    @r.get("/corpus/graph")
    def corpus_graph():
        return app.knowledge_graph()

    @r.get("/corpus/coverage")
    def corpus_coverage(category: Optional[str] = None):
        return app.coverage_report(category)

    # ---- cases --------------------------------------------------------------

    @r.post("/cases")
    def create_case(body: CaseIn, principal: Principal = Depends(principal)):
        try:
            return app.create_case(principal, body.title, body.description,
                                   body.language)
        except ValidationError as e:
            _err(422, str(e), "validation")

    @r.get("/cases")
    def my_cases(principal: Principal = Depends(principal)):
        return {"cases": app.case_store.list_cases_for(
            principal.user_id, app.auth.memberships_of(principal))}

    @r.get("/cases/{case_id}/analysis")
    def analyze_case(case_id: str, principal: Principal = Depends(principal)):
        try:
            return app.analyze_case(principal, case_id)
        except ValidationError as e:
            _err(404, str(e), "not_found")
        except PermissionDenied as e:
            _err(403, str(e), "forbidden")

    @r.post("/evidence")
    def add_evidence(body: EvidenceIn,
                     principal: Principal = Depends(principal)):
        try:
            return app.add_evidence(principal, body.case_id, body.kind,
                                    body.title, body.content_b64,
                                    body.content_text)
        except (ValidationError, PermissionDenied) as e:
            _err(422 if isinstance(e, ValidationError) else 403,
                 str(e), "validation" if isinstance(e, ValidationError)
                 else "forbidden")

    @r.post("/evidence/link")
    def link_evidence(body: LinkIn, principal: Principal = Depends(principal)):
        try:
            return app.link_evidence(principal, body.case_id, body.evidence_id,
                                     body.supports, body.contradicts,
                                     body.relation_to, body.relation)
        except PermissionDenied as e:
            _err(403, str(e), "forbidden")

    # ---- court ----------------------------------------------------------------

    @r.post("/simulation/run")
    def run_simulation(body: SimIn, principal: Principal = Depends(principal)):
        try:
            return app.run_simulation(principal, body.case_id, body.n_runs)
        except (ValidationError, PermissionDenied) as e:
            _err(422 if isinstance(e, ValidationError) else 403, str(e),
                 "validation" if isinstance(e, ValidationError) else "forbidden")

    @r.post("/forecast/reliable")
    def reliable_forecast(body: SimIn,
                          principal: Principal = Depends(principal)):
        try:
            return app.reliable_forecast(principal, body.case_id, body.n_runs)
        except PermissionDenied as e:
            _err(403, str(e), "forbidden")

    @r.get("/dkp-justice/{case_id}")
    def dkp_justice(case_id: str, principal: Principal = Depends(principal)):
        try:
            return app.dkp_justice(principal, case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.get("/comparative/{case_id}")
    def comparative(case_id: str, n_simulations: int = 10,
                    principal: Principal = Depends(principal)):
        try:
            return app.comparative_justice(principal, case_id, n_simulations)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.get("/strategy/{case_id}")
    def strategy(case_id: str, principal: Principal = Depends(principal)):
        try:
            return app.strategy_report(principal, case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.get("/settlement/options/{case_id}")
    def settlement_options(case_id: str,
                           principal: Principal = Depends(principal)):
        try:
            return app.settlement_options(principal, case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.post("/adversarial/round/{case_id}")
    def adversarial_round(case_id: str,
                          principal: Principal = Depends(principal)):
        try:
            case = app._require_case(principal, case_id, "run_simulation")
            proc = app._adversarial(case_id)
            return proc.run_round(case, app._load_evidence(case_id))
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.get("/adversarial/state/{case_id}")
    def adversarial_state(case_id: str,
                          principal: Principal = Depends(principal)):
        try:
            app._require_case(principal, case_id, "run_simulation")
            return app._adversarial(case_id).snapshot()
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.post("/adversarial/answer")
    def adversarial_answer(body: AnswerIn,
                           principal: Principal = Depends(principal)):
        try:
            app._require_case(principal, body.case_id, "answer_question")
            proc = app._adversarial(body.case_id)
            q = next((t for t in proc.pending_questions
                      if t.turn_id == body.question_id), None)
            if q is None:
                _err(404, "question not pending", "not_found")
            proc.user_answer(q, body.answer)
            return {"ok": True, "transcript": proc.snapshot()}
        except (ValidationError, PermissionDenied) as e:
            _err(403, str(e), "forbidden")

    # ---- two-party flow ----------------------------------------------------

    @r.post("/dispute/invite")
    def invite(body: SimIn, principal: Principal = Depends(principal)):
        try:
            return app.invite_party_b(principal, body.case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(403 if isinstance(e, PermissionDenied) else 422, str(e),
                 "forbidden" if isinstance(e, PermissionDenied) else "validation")

    @r.post("/dispute/respond")
    def respond(body: RespondIn, principal: Principal = Depends(principal)):
        try:
            return app.respond_invitation(principal, body.case_id,
                                          body.token, body.accept)
        except (ValidationError, AuthError, PermissionDenied) as e:
            _err(422, str(e), "validation")

    @r.get("/dispute/{case_id}/state")
    def dispute_state(case_id: str, principal: Principal = Depends(principal)):
        try:
            return app.negotiation_state(principal, case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.get("/dispute/{case_id}/joint-facts")
    def joint_facts(case_id: str, principal: Principal = Depends(principal)):
        try:
            return app.joint_facts(principal, case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")

    @r.post("/dispute/settlement/propose")
    def propose_settlement(body: SettlementIn,
                           principal: Principal = Depends(principal)):
        try:
            return app.propose_settlement(principal, body.case_id,
                                           body.term_ids, body.terms)
        except (ValidationError, PermissionDenied) as e:
            _err(422 if isinstance(e, ValidationError) else 403, str(e),
                 "validation" if isinstance(e, ValidationError) else "forbidden")

    @r.post("/dispute/settlement/confirm")
    def confirm_settlement(body: SimIn,
                            principal: Principal = Depends(principal)):
        try:
            return app.confirm_settlement(principal, body.case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(422 if isinstance(e, ValidationError) else 403, str(e),
                 "validation" if isinstance(e, ValidationError) else "forbidden")

    @r.post("/dispute/file")
    def file_dispute(body: DisputeIn, principal: Principal = Depends(principal)):
        try:
            return app.file_dispute(principal, body.case_id, body.trigger,
                                     body.new_data_summary)
        except (ValidationError, PermissionDenied) as e:
            _err(422 if isinstance(e, ValidationError) else 403, str(e),
                 "validation" if isinstance(e, ValidationError) else "forbidden")

    # ---- audit ----------------------------------------------------------------

    @r.get("/audit/verify-citation")
    def verify_citation(citation: str, event_date: Optional[str] = None,
                        proposition: Optional[str] = None,
                        conclusion: Optional[str] = None):
        return app.verify_citation(citation, event_date=event_date,
                                   proposition=proposition,
                                   conclusion=conclusion)

    @r.get("/report/{case_id}")
    def export_report(case_id: str, fmt: str = "json",
                      principal: Principal = Depends(principal)):
        try:
            report = app.export_report(principal, case_id)
        except (ValidationError, PermissionDenied) as e:
            _err(404 if isinstance(e, ValidationError) else 403, str(e),
                 "not_found" if isinstance(e, ValidationError) else "forbidden")
        if fmt == "text":
            import json as _json
            return PlainTextResponse(
                _json.dumps(report, ensure_ascii=False, indent=2,
                            default=str))
        return report

    return r
