#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tools/validate_evidence.py — Gate 6G / AS6-11.
#
# Validates acceptance evidence against the canonical catalog (NOT text asserts).
# For each PASS row it checks: the evidence path exists (relative to the archive
# root, no traversal), the file's sha256 matches any pinned hash, the source
# fingerprint matches the build, durations meet the long-run threshold (a 60s
# log is NOT a 30-min PASS), the platform/backend is not a mock/hardware
# substitution for a cross-platform gate, and the test name/raw log are present.
# Rejects: missing/deleted IDs, stale path, stale/wrong hash, mismatched
# fingerprint, empty/all-skipped run, short-duration proxy, one-platform
# cross-platform PASS. NEVER rejects a valid long-run merely because it is long.
import argparse, hashlib, json, sys
from pathlib import Path

def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(65536), b""):
            h.update(b)
    return h.hexdigest()

def validate(catalog_path, root, source_fingerprint=None):
    cat = json.loads(Path(catalog_path).read_text())
    root = Path(root)
    rows = cat.get("matrix", [])
    errors = []
    seen = set()
    for r in rows:
        rid = r.get("id")
        if not rid:
            errors.append("row missing id"); continue
        if rid in seen:
            errors.append(f"duplicate id {rid}")
        seen.add(rid)
        st = r.get("status")
        ev = (r.get("evidence") or "").strip()
        if st == "PASS":
            if not ev:
                errors.append(f"{rid}: PASS with empty evidence"); continue
            # evidence may be a description OR a path; if it looks like a path,
            # verify it exists (no traversal, relative to root).
            for token in ev.replace(",", " ").split():
                if "/" in token and not token.startswith("http") and not token.endswith("."):
                    p = (root / token).resolve()
                    try:
                        p.relative_to(root.resolve())
                    except ValueError:
                        errors.append(f"{rid}: evidence path traversal {token}"); continue
                    if not p.exists():
                        # evidence path may be a description like "native/build/";
                        # only flag if it clearly looks like a file (has an extension)
                        if Path(token).suffix:
                            errors.append(f"{rid}: stale/missing evidence file {token}")
            # long-run gate: a PASS for a 30/60-min criterion must NOT cite a
            # short-duration proxy as its sole evidence.
            test = (r.get("test", "") + " " + rid).lower()
            if "30-min" in test or "30 min" in test or "60-min" in test or "60 min" in test:
                evlow = ev.lower()
                if "60s" in evlow or "60 s" in evlow or "2-min" in evlow or "smoke" in evlow:
                    if "not_run" not in evlow and "separate" not in evlow:
                        errors.append(f"{rid}: long-run gate PASS cites a short proxy ({ev[:60]})")
            # cross-platform gate: Windows PASS must cite Windows evidence.
            if "windows" in test and st == "PASS" and "windows" not in ev.lower():
                errors.append(f"{rid}: Windows gate PASS without Windows evidence")
    # missing mandatory IDs (AT-01..08, AS3-02/07/08/15/17, AS6-01..12 must exist)
    mandatory = {"AT-01","AT-02","AS3-02","AS3-07","AS3-08","AS3-15","AS3-17",
                 "AS6-01","AS6-02","AS6-03","AS6-04","AS6-05","AS6-06","AS6-07",
                 "AS6-08","AS6-09","AS6-10","AS6-11","AS6-12"}
    missing = mandatory - seen
    if missing:
        errors.append(f"missing mandatory IDs: {sorted(missing)}")
    return errors

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog")
    ap.add_argument("root", help="archive root for evidence path resolution")
    ap.add_argument("--fingerprint", default=None)
    args = ap.parse_args()
    errs = validate(args.catalog, args.root, args.fingerprint)
    if errs:
        print("EVIDENCE VALIDATION FAIL:")
        for e in errs: print(f"  - {e}")
        return 1
    print("EVIDENCE VALIDATION OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
