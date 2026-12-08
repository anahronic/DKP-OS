#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Live server E2E check for v0.2.0: auth-enforced API + MCP + UI.

Every case endpoint is exercised WITH a session token; negative checks
verify that unauthenticated and cross-case access is rejected (ТЗ-002 §11).
"""
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
import uvicorn

from dkp_court.api.server import create_app

tmp = tempfile.mkdtemp(prefix="dkp-e2e2-")
app = create_app(data_dir=tmp, local_mode=False)
config = uvicorn.Config(app, host="127.0.0.1", port=8614, log_level="error")
server = uvicorn.Server(config)
th = threading.Thread(target=server.run, daemon=True)
th.start()
time.sleep(1.5)

c = httpx.Client(base_url="http://127.0.0.1:8614", timeout=90)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" | {detail}" if detail else ""))
    if not cond:
        fails.append(name)


# ---- auth: register + login ------------------------------------------------
r = c.post("/api/v1/auth/register", json={"username": "alice",
                                           "password": "alice-pass-123"})
check("register", r.status_code == 200 and r.json()["session_token"])
alice_token = r.json()["session_token"]
h = {"Authorization": f"Bearer {alice_token}"}

r = c.post("/api/v1/auth/register", json={"username": "bob",
                                           "password": "bob-pass-45678"})
bob_token = r.json()["session_token"]
hb = {"Authorization": f"Bearer {bob_token}"}

# unauthenticated access is rejected on case endpoints
r = c.get("/api/v1/cases")
check("401-no-token", r.status_code == 401)
r = c.get("/api/v1/system/health")
check("public-health", r.status_code == 200 and r.json()["version"] == "0.2.0")

r = c.get("/api/v1/auth/me", headers=h)
check("auth-me", r.status_code == 200 and r.json()["username"] == "alice")

# ---- corpus (public) ---------------------------------------------------------
r = c.get("/api/v1/corpus/stats")
check("corpus-built", r.status_code == 200 and r.json()["documents"] > 2000,
      f"docs={r.json()['documents']}")
r = c.get("/api/v1/corpus/coverage")
check("corpus-coverage", r.status_code == 200 and "counts" in r.json())

# ---- article verification (§6) ------------------------------------------------
r = c.get("/api/v1/audit/verify-citation",
          params={"citation": 'חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60',
                  "event_date": "2026-01-01"})
v = r.json()
check("article-verify-full-ladder",
      v["state"] == "CONCLUSION_SUPPORTED" and len(v["ladder"]) == 6,
      f"state={v['state']}")
r = c.get("/api/v1/audit/verify-citation",
          params={"citation": 'חוק בתי המשפט [נוסח משולב], התשפ"ץ-2030, סעיף 60'})
check("article-verify-wrong-edition", r.json()["state"] == "UNVERIFIED")

# ---- cases (auth-enforced) -------------------------------------------------
r = c.post("/api/v1/cases", headers=h, json={
    "title": "Тест: неоплаченная услуга",
    "description": "Я выполнил ремонтные работы в мае 2026, договорились о "
                   "5500 шекелей, заказчик не оплатил. Есть переписка и "
                   "договор. Начало: 2026-05-03."})
check("create-case", r.status_code == 200 and
      r.json()["analysis"]["category"] == "unpaid_services")
cid = r.json()["case_id"]

r = c.get("/api/v1/cases", headers=h)
check("my-cases-listed", r.status_code == 200 and
      any(x["case_id"] == cid for x in r.json()["cases"]))

# isolation: bob sees nothing of alice's case
r = c.get("/api/v1/cases", headers=hb)
check("isolation-bob-sees-nothing",
      all(x["case_id"] != cid for x in r.json()["cases"]))
r = c.post("/api/v1/simulation/run", headers=hb,
           json={"case_id": cid, "n_runs": 5})
check("isolation-bob-cannot-simulate", r.status_code == 403)
r = c.get(f"/api/v1/report/{cid}", headers=hb)
check("isolation-bob-cannot-report", r.status_code == 403)

# ---- evidence + semantic flow ---------------------------------------------
r = c.post("/api/v1/evidence", headers=h, json={
    "case_id": cid, "kind": "contract", "title": "Договор подряда",
    "content_text": "Подрядчик выполнит ремонт за 5500 шекелей, оплата в "
                    "течение 7 дней после завершения."})
check("add-evidence", r.status_code == 200 and
      r.json()["admissibility"] == "ADMISSIBLE")
eid = r.json()["evidence_id"]

r = c.get(f"/api/v1/cases/{cid}/analysis", headers=h)
check("analyze-case", r.status_code == 200)

# party assertion attack: client-supplied party is rejected
r = c.post("/api/v1/evidence", headers=hb, json={
    "case_id": cid, "kind": "contract", "title": "x",
    "content_text": "bob tries to inject as A"})
check("party-param-rejected-for-bob", r.status_code == 403)

# ---- court: simulation, reliable forecast, dkp -----------------------------
r = c.post("/api/v1/simulation/run", headers=h,
           json={"case_id": cid, "n_runs": 10})
check("simulation", r.status_code == 200 and r.json()["runs"] == 10)

r = c.post("/api/v1/forecast/reliable", headers=h,
           json={"case_id": cid, "n_runs": 5})
check("reliable-forecast-structured",
      r.status_code == 200 and "blocked" in r.json())

r = c.get(f"/api/v1/dkp-justice/{cid}", headers=h)
dj = r.json()
check("dkp-justice-research-mapping",
      r.status_code == 200 and dj["research_mapping"]["experimental"] is True)

r = c.get(f"/api/v1/comparative/{cid}?n_simulations=5", headers=h)
check("comparative", r.status_code == 200 and "dimensions" in r.json())

r = c.get(f"/api/v1/strategy/{cid}", headers=h)
check("strategy", r.status_code == 200)

r = c.post(f"/api/v1/adversarial/round/{cid}", headers=h)
check("adversarial-round", r.status_code == 200 and "turns" in r.json())

# ---- two-party flow with real users -----------------------------------------
r = c.post("/api/v1/dispute/invite", headers=h, json={"case_id": cid})
inv = r.json()
check("invite", r.status_code == 200 and inv.get("token"))

r = c.post("/api/v1/dispute/respond", headers=hb, json={
    "case_id": cid, "token": inv["token"], "accept": True})
check("bob-accepts", r.status_code == 200 and r.json()["party_b_joined"] is True)

r = c.post("/api/v1/dispute/settlement/propose", headers=h,
           json={"case_id": cid, "term_ids": ["OPT-schedule"]})
check("propose", r.status_code == 200 and "version" in r.json())

r = c.post("/api/v1/dispute/settlement/confirm", headers=h,
           json={"case_id": cid})
check("alice-confirms", r.status_code == 200)
r = c.post("/api/v1/dispute/settlement/confirm", headers=hb,
           json={"case_id": cid})
check("bob-confirms-concluded",
      r.status_code == 200 and r.json()["concluded"] is True)
check("trilingual-export",
      all(k in r.json() for k in ("export_he", "export_ru", "export_en")))

# ---- reports -----------------------------------------------------------------
r = c.get(f"/api/v1/report/{cid}", headers=h)
check("report", r.status_code == 200 and r.json()["report_digest"])

# ---- MCP (auth-enforced) -----------------------------------------------------
r = c.get("/mcp/v1/tools")
check("mcp-tools", r.status_code == 200 and "corpus.search" in r.json()["tools"])
r = c.post("/mcp/v1", content='{"jsonrpc":"2.0","id":1,'
                               '"method":"corpus.search",'
                               '"params":{"query":"חוק המכר"}}')
check("mcp-public-tool", '"result"' in r.text)
r = c.post("/mcp/v1", headers=hb, content='{"jsonrpc":"2.0","id":2,'
                                           '"method":"simulation.run",'
                                           '"params":{"case_id":"%s",'
                                           '"n_runs":5}}' % cid)
check("mcp-authorized-call", '"result"' in r.text)
r = c.post("/mcp/v1", content='{"jsonrpc":"2.0","id":3,'
                               '"method":"case.create",'
                               '"params":{"title":"x","description":"y"}}')
check("mcp-no-token-rejected", "-32001" in r.text)

# ---- static UI ----------------------------------------------------------------
r = c.get("/")
check("ui-index", r.status_code == 200 and b"DKP Court" in r.content)

# ---- logout invalidates -------------------------------------------------------
r = c.post("/api/v1/auth/logout", headers=h)
r = c.get("/api/v1/auth/me", headers=h)
check("logout-invalidates", r.status_code == 401)

print()
if fails:
    print("FAILED:", fails)
    sys.exit(1)
print("ALL v0.2.0 E2E CHECKS PASSED")
