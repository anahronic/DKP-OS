# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.ports.mcp — MCP-style JSON-RPC interface (ТЗ §20, ТЗ-002 §11).

Versioned tool surface (v1) over the same engine the REST API uses, so MCP
clients and the web UI exercise identical code paths.  v0.2.0: every tool
that touches case data requires the caller's bearer token (session or API
key) — the MCP interface cannot bypass the authorisation model; the token
is injected server-side from the Authorization header (dkp_court.api.server).
"""
from __future__ import annotations

import json
from typing import Callable, Dict

from ..security.auth import AuthError, Principal


class MCPServer:
    PROTOCOL_VERSION = "dkp-court-mcp/1"

    def __init__(self, app=None):
        self.app = app  # dkp_court.api.app.CourtApp
        self.tools: Dict[str, Callable] = {
            "corpus.search": self._corpus_search,
            "corpus.document": self._corpus_document,
            "corpus.coverage": self._corpus_coverage,
            "auth.whoami": self._whoami,
            "case.create": self._case_create,
            "case.evaluate": self._case_evaluate,
            "dkp.justice": self._dkp_justice,
            "simulation.run": self._simulation_run,
            "forecast.reliable": self._reliable_forecast,
            "strategy.report": self._strategy_report,
            "settlement.options": self._settlement_options,
            "adversarial.round": self._adversarial_round,
            "audit.verify_citation": self._audit_citation,
            "system.integration_matrix": self._integration_matrix,
        }

    def handle(self, request_json: str) -> str:
        try:
            req = json.loads(request_json)
        except json.JSONDecodeError as e:
            return self._error(None, -32700, f"parse error: {e}")
        method = req.get("method")
        params = dict(req.get("params", {}))
        req_id = req.get("id")
        token = params.pop("_auth_token", None) or ""
        tool = self.tools.get(method)
        if tool is None:
            return self._error(req_id, -32601, f"method not found: {method}")
        try:
            result = tool(params, token)
            return json.dumps({"jsonrpc": "2.0", "id": req_id,
                               "result": result}, ensure_ascii=False,
                              default=str)
        except AuthError as e:
            return self._error(req_id, -32001, f"authentication: {e}")
        except PermissionError as e:
            return self._error(req_id, -32003, f"authorisation: {e}")
        except Exception as e:
            return self._error(req_id, -32000, f"server error: {e}")

    @staticmethod
    def _error(req_id, code, message):
        return json.dumps({"jsonrpc": "2.0", "id": req_id,
                           "error": {"code": code, "message": message}},
                          ensure_ascii=False)

    def list_tools(self) -> dict:
        return {"protocol": self.PROTOCOL_VERSION,
                "tools": sorted(self.tools),
                "auth": "Authorization: Bearer <session-or-api-key> for all "
                        "case tools; public: corpus.search, "
                        "corpus.document, corpus.coverage, "
                        "audit.verify_citation, system.integration_matrix"}

    # ------------------------------------------------------------- principal

    def _principal(self, token: str) -> Principal:
        if not token:
            raise AuthError("MCP call requires a bearer token "
                            "(session or api key)")
        return self.app.principal_from_token(token)

    # -- tool implementations (delegate to the app, authorized) -------------

    def _corpus_search(self, p, _t):
        return self.app.corpus_search(p.get("query", ""), p.get("mode", "fts"))

    def _corpus_document(self, p, _t):
        return self.app.corpus_document(p["doc_uid"])

    def _corpus_coverage(self, p, _t):
        return self.app.coverage_report(p.get("category"))

    def _whoami(self, p, token):
        pr = self._principal(token)
        return {"user_id": pr.user_id, "username": pr.username,
                "memberships": self.app.auth.memberships_of(pr)}

    def _case_create(self, p, token):
        pr = self._principal(token)
        return self.app.create_case(pr, p.get("title"),
                                    p.get("description", ""),
                                    p.get("language", "he"))

    def _case_evaluate(self, p, token):
        pr = self._principal(token)
        return self.app.analyze_case(pr, p["case_id"])

    def _dkp_justice(self, p, token):
        pr = self._principal(token)
        return self.app.dkp_justice(pr, p["case_id"])

    def _simulation_run(self, p, token):
        pr = self._principal(token)
        return self.app.run_simulation(pr, p["case_id"], p.get("n_runs", 1))

    def _reliable_forecast(self, p, token):
        pr = self._principal(token)
        return self.app.reliable_forecast(pr, p["case_id"], p.get("n_runs", 10))

    def _strategy_report(self, p, token):
        pr = self._principal(token)
        return self.app.strategy_report(pr, p["case_id"])

    def _settlement_options(self, p, token):
        pr = self._principal(token)
        return self.app.settlement_options(pr, p["case_id"])

    def _adversarial_round(self, p, token):
        pr = self._principal(token)
        case = self.app._require_case(pr, p["case_id"], "run_simulation")
        proc = self.app._adversarial(p["case_id"])
        return proc.run_round(case, self.app._load_evidence(p["case_id"]))

    def _audit_citation(self, p, _t):
        return self.app.verify_citation(p.get("citation", ""))

    def _integration_matrix(self, _p, _t):
        from .adapters import integration_matrix
        return integration_matrix()
