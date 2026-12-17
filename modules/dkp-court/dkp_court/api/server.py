# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.api.server — FastAPI application factory.

Serves the versioned REST API (/api/v1, auth-enforced), the MCP JSON-RPC
endpoint (/mcp/v1, auth-enforced) and the static web UI (/, RTL-aware,
trilingual).

Deployment safety (ТЗ-002 §24): the DEFAULT bind address is loopback
(127.0.0.1).  Binding a non-loopback interface requires the explicit env
opt-in DKP_COURT_ALLOW_REMOTE=1 together with an explicit host — an
unprotected API is never published by accident.  The secure VPS deployment
template (HTTPS, rate limiting, backups, secrets) is in deploy/vps/.
"""
from __future__ import annotations

import os
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from ..ports.mcp import MCPServer
from ..security.auth import AuthError, PermissionDenied
from ..security.validation import ValidationError
from .app import CourtApp
from .routes import make_router

WEB_DIR = os.path.join(os.path.dirname(__file__), "..", "web")


def create_app(app: Optional[CourtApp] = None,
               data_dir: Optional[str] = None,
               local_mode: bool = False) -> FastAPI:
    court = app or CourtApp(data_dir=data_dir, local_mode=local_mode)
    api = FastAPI(
        title="DKP Court API",
        version="0.2.0",
        description="Universal judicial simulation & dispute resolution "
                    "system. Legal Court / DKP Justice / Comparative modes.",
    )
    # Same-origin UI + API by default; CORS is NOT wildcard in v0.2.0
    # (deployment safety, ТЗ-002 §24).
    allowed = os.environ.get("DKP_COURT_CORS_ORIGINS", "").split(",")
    allowed = [o.strip() for o in allowed if o.strip()]
    if allowed:
        api.add_middleware(
            CORSMiddleware, allow_origins=allowed, allow_methods=["*"],
            allow_headers=["Authorization", "Content-Type"])

    @api.exception_handler(ValidationError)
    async def _validation_handler(request: Request, exc: ValidationError):
        return JSONResponse(status_code=422,
                            content={"kind": "validation",
                                     "message": str(exc)})

    @api.exception_handler(PermissionDenied)
    async def _forbidden_handler(request: Request, exc: PermissionDenied):
        return JSONResponse(status_code=403,
                            content={"kind": "forbidden",
                                     "message": str(exc)})

    @api.exception_handler(AuthError)
    async def _auth_handler(request: Request, exc: AuthError):
        return JSONResponse(status_code=401,
                            content={"kind": "auth", "message": str(exc)})

    api.include_router(make_router(court))

    # ---- MCP-style JSON-RPC endpoint (auth-enforced, §11) -----------------
    mcp = MCPServer(court)

    @api.get("/mcp/v1/tools")
    def mcp_tools():
        return mcp.list_tools()

    @api.post("/mcp/v1")
    async def mcp_call(request: Request):
        body = await request.body()
        # Authorization: Bearer <token> (session or API key) — the MCP
        # interface cannot bypass the authorisation model (ТЗ-002 §11)
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        import json
        try:
            data = json.loads(body)
        except json.JSONDecodeError as e:
            return JSONResponse(status_code=400, content={
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": f"parse error: {e}"}})
        if isinstance(data, dict):
            # inject the server-derived token INTO params (never trust a
            # client-supplied _auth_token)
            params = dict(data.get("params") or {})
            params["_auth_token"] = token
            data = dict(data)
            data["params"] = params
        result = json.loads(mcp.handle(json.dumps(data, ensure_ascii=False)))
        return JSONResponse(content=result)

    # ---- static web UI -----------------------------------------------------
    web = os.path.normpath(WEB_DIR)
    if os.path.isdir(web):
        api.mount("/", StaticFiles(directory=web, html=True), name="web")
    return api


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    import ipaddress
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False        # a host name may resolve anywhere


def resolve_bind_host(explicit_host: Optional[str] = None) -> str:
    """Loopback by default (§24); non-loopback needs BOTH an explicit host
    AND the env opt-in DKP_COURT_ALLOW_REMOTE=1."""
    host = explicit_host or os.environ.get("DKP_COURT_HOST", "127.0.0.1")
    # DKP OS: every non-loopback address needs the opt-in, not only the
    # wildcard ones (a LAN address published the API without it)
    if not _is_loopback(host) and \
            os.environ.get("DKP_COURT_ALLOW_REMOTE") != "1":
        raise SystemExit(
            "DEPLOYMENT SAFETY (ТЗ-002 §24): refusing to bind a non-loopback "
            "interface. Local research mode is the default until independent "
            "security audit completes. To run locally: no action needed "
            f"(bind 127.0.0.1). To publish on {host} explicitly, set "
            "DKP_COURT_ALLOW_REMOTE=1 AND use the secure VPS deployment "
            "template in deploy/vps/ (HTTPS, rate limiting, secrets).")
    if not _is_loopback(host):
        import warnings
        warnings.warn("DKP_COURT_ALLOW_REMOTE=1: publishing the API beyond "
                      "loopback requires the secure VPS template "
                      "(deploy/vps/) — HTTPS, rate limiting, backups, "
                      "secret management.")
    return host


def main() -> None:  # pragma: no cover
    import uvicorn
    port = int(os.environ.get("DKP_COURT_PORT", "8600"))
    host = resolve_bind_host()
    local = os.environ.get("DKP_COURT_LOCAL_MODE", "1") == "1"
    api = create_app(local_mode=local)
    uvicorn.run(api, host=host, port=port)


if __name__ == "__main__":  # pragma: no cover
    main()
