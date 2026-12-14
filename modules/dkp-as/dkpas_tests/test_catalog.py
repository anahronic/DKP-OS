# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D9 / AS8R-09 (S-30): the acceptance catalog is generated from the original specifications and rejects false
PASS: every PASS/PARTIAL cites evidence that exists (a collected test id or a native test source), statuses come
from a closed set, every specification criterion is present, supplier claims are not carried over."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1]
REPO = MODULE.parent.parent
sys.path.insert(0, str(MODULE / "tools"))
import build_catalog as BC  # noqa: E402


def test_catalog_is_generated_from_sources():
    assert BC.main(["--check"]) == 0, "run modules/dkp-as/tools/build_catalog.py"
    cat = json.loads(BC.OUT_JSON.read_text(encoding="utf-8"))
    ids = {(r["source"], r["id"]) for r in cat["criteria"]}
    assert len(ids) == len(cat["criteria"])                       # no duplicates
    assert {("DEV-001", f"AT-{i:02d}") for i in range(1, 33)} <= ids
    assert {("S-30", f"AS8R-{i:02d}") for i in range(1, 10)} <= ids
    assert all(r["status"] in BC.STATUSES for r in cat["criteria"])
    statuses = json.loads(BC.STATUS.read_text(encoding="utf-8"))
    known = {r["id"] for r in cat["criteria"]} | {f"{r['source']}:{r['id']}" for r in cat["criteria"]}
    assert set(statuses) <= known, set(statuses) - known          # no status for a criterion that does not exist


def _collected():
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                        "-o", "addopts=", str(MODULE / "dkpas_tests"), str(REPO / "tests" / "test_audio_studio.py")],
                       capture_output=True, text=True, cwd=str(REPO), timeout=300)
    out = set()
    for line in r.stdout.splitlines():
        if "::" in line:
            node = line.strip().replace("\\", "/")
            node = node.replace("modules/dkp-as/", "")
            out.add(node)
    return out


def test_pass_entries_have_existing_tests():
    cat = json.loads(BC.OUT_JSON.read_text(encoding="utf-8"))
    collected = _collected()
    assert collected, "test collection failed"
    for r in cat["criteria"]:
        if r["status"] not in ("PASS", "PARTIAL"):
            assert r["status"] != "PASS"
            continue
        assert r["evidence"], f"{r['id']}: {r['status']} without evidence"
        for ev in r["evidence"]:
            if ev.startswith("native/"):
                assert (MODULE / ev).is_file(), f"{r['id']}: {ev} missing"
                assert ev.split("/")[-1].replace(".cpp", "") in (MODULE / "native" / "CMakeLists.txt").read_text(
                    encoding="utf-8"), f"{r['id']}: {ev} not registered in CTest"
            else:
                assert ev in collected or any(c.startswith(ev + "[") for c in collected), f"{r['id']}: {ev}"
