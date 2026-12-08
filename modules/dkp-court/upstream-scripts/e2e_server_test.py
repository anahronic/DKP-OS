#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Live server E2E check: boot uvicorn, hit the API + static UI + MCP."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
from dkp_court.api.server import create_app
import threading
import uvicorn

tmp = tempfile.mkdtemp(prefix="dkp-e2e-")
app = create_app(data_dir=tmp)
config = uvicorn.Config(app, host="127.0.0.1", port=8612, log_level="error")
server = uvicorn.Server(config)
th = threading.Thread(target=server.run, daemon=True)
th.start()
time.sleep(1.5)

c = httpx.Client(base_url="http://127.0.0.1:8612", timeout=60)
fails = []

def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" | {detail}" if detail else ""))
    if not cond:
        fails.append(name)

# health + integration
r = c.get("/api/v1/system/health"); check("health", r.status_code == 200 and r.json()["status"] == "ok")
r = c.get("/api/v1/system/integration-status"); check("integration-status", r.status_code == 200 and "DKPOSAdapter" in r.json())

# corpus
r = c.get("/api/v1/corpus/stats"); stats = r.json()
check("corpus-built", stats["documents"] > 2000, f"docs={stats['documents']}")
r = c.get("/api/v1/corpus/search?q=חוק החוזים")
check("corpus-search", r.status_code == 200 and len(r.json()["hits"]) >= 1, str(r.json()["hits"])[:100])
r = c.get("/api/v1/corpus/document/IL-LAW-2000292")
check("corpus-document", r.status_code == 200 and "החוזים" in r.json()["title"])

# create case
r = c.post("/api/v1/cases", json={
    "title": "Тест: неоплаченная услуга",
    "description": "Я выполнил ремонтные работы в мае 2026, договорились о 5500 шекелей, заказчик не оплатил. Есть переписка в вотсапе и договор. Начало: 2026-05-03."})
case = r.json()
check("create-case", r.status_code == 200 and case["analysis"]["category"] == "unpaid_services",
      case["analysis"]["category"])
cid = case["case_id"]

# analysis + citation audit
r = c.get(f"/api/v1/cases/{cid}/analysis")
check("analyze-case", r.status_code == 200 and r.json()["citation_audit"]["verified"] >= 3,
      f"verified={r.json()['citation_audit']['verified']}/{r.json()['citation_audit']['total']}")

# evidence
r = c.post("/api/v1/evidence", json={
    "case_id": cid, "party": "A", "kind": "contract", "title": "Договор подряда",
    "content_text": "Подрядчик выполнит ремонт за 5500 шекелей, оплата в течение 7 дней после завершения."})
check("add-evidence", r.status_code == 200 and r.json()["admissibility"] == "ADMISSIBLE")
eid = r.json()["evidence_id"]

# link evidence
r = c.post("/api/v1/evidence/link", json={"case_id": cid, "evidence_id": eid,
                                          "supports": list(case["case_summary"]["statements"].keys())[:1]})
check("link-evidence", r.status_code == 200)

# simulation
r = c.post("/api/v1/simulation/run", json={"case_id": cid, "n_runs": 10})
sim = r.json()
check("simulation", r.status_code == 200 and sim["runs"] == 10 and "disclaimer" in sim,
      str(sim["outcome_frequency"]))

# dkp justice
r = c.get(f"/api/v1/dkp-justice/{cid}")
dj = r.json()
check("dkp-justice", r.status_code == 200 and any(
    d["domain"] == "Restitution" and d["triggered"] for d in dj["consequence_vector"]["domains"]),
    dj.get("unit_note", "")[:60])

# comparative
r = c.get(f"/api/v1/comparative/{cid}?n_simulations=5")
cp = r.json()
check("comparative", r.status_code == 200 and "legal_court" in cp and "dimensions" in cp)

# strategy
r = c.get(f"/api/v1/strategy/{cid}")
check("strategy", r.status_code == 200 and len(r.json()["pareto_frontier"]) >= 1)

# settlement options
r = c.get(f"/api/v1/settlement/options/{cid}")
check("settlement-options", r.status_code == 200 and len(r.json()["options"]) >= 5)

# dispute flow
r = c.post("/api/v1/dispute/invite", json={"case_id": cid})
inv = r.json(); check("invite", r.status_code == 200 and inv["status"] == "pending")
r = c.post("/api/v1/dispute/respond", json={"case_id": cid, "token": inv["token"], "accept": True})
check("respond", r.status_code == 200 and r.json()["party_b_joined"] is True)
r = c.get(f"/api/v1/dispute/{cid}/joint-facts")
check("joint-facts", r.status_code == 200 and "agreed_facts" in r.json())
r = c.post("/api/v1/dispute/settlement/propose", json={"case_id": cid, "party": "A", "term_ids": ["OPT-schedule"]})
check("propose", r.status_code == 200 and "export" in r.json())
r = c.post("/api/v1/dispute/settlement/confirm", json={"case_id": cid, "party": "A"})
check("confirm-a", r.status_code == 200)
r = c.post("/api/v1/dispute/settlement/confirm", json={"case_id": cid, "party": "B"})
check("confirm-b", r.status_code == 200 and r.json()["concluded"] is True)

# dispute filing (re-examination)
r = c.post("/api/v1/dispute/file", json={"case_id": cid, "trigger": "new_admissible_data",
                                          "new_data_summary": "появилось банковское подтверждение перевода части суммы"})
check("file-dispute", r.status_code == 200 and r.json()["filed"] is True)

# audit report
r = c.get(f"/api/v1/report/{cid}")
rep = r.json()
check("report", r.status_code == 200 and rep["report_digest"] and len(rep["applied_norms"]) >= 3)

# citation verifier
r = c.get("/api/v1/audit/verify-citation", params={"citation": 'חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60'})
check("verify-citation", r.status_code == 200 and r.json()["action"] == "OK", str(r.json())[:80])

# MCP endpoint
r = c.get("/mcp/v1/tools")
check("mcp-tools", r.status_code == 200 and "corpus.search" in r.json()["tools"])
r = c.post("/mcp/v1", content='{"jsonrpc":"2.0","id":1,"method":"corpus.search","params":{"query":"חוק המכר"}}')
check("mcp-call", r.status_code == 200 and "result" in r.json())

# static UI
r = c.get("/")
check("ui-index", r.status_code == 200 and b"DKP Court" in r.content)
r = c.get("/app.js")
check("ui-js", r.status_code == 200 and b"I18N" in r.content)
r = c.get("/style.css")
check("ui-css", r.status_code == 200 and b"--panel" in r.content)

# validation errors
r = c.post("/api/v1/cases", json={"title": "", "description": "x"})
check("validation-422", r.status_code == 422)
r = c.get("/api/v1/cases/NOPE/analysis")
check("404", r.status_code == 404)

print()
if fails:
    print("FAILED:", fails); sys.exit(1)
print("ALL E2E CHECKS PASSED")
