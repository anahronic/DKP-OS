# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loudness meter compliance report (DKP-DEV-011-R1, stage F).

Default: the minimum-requirements cases of EBU Tech 3341 (1-6, 9-23) and Tech 3342 (1-4) synthesised from their
published definitions (dkpas_tests/ebu_signals.py), measured by the file meter (dkpas/mastering/loudness.py) and by
the engine's live meter (fx.loudness); writes measured values, expected values, tolerances and pass/fail as JSON.

``--ebu-dir DIR``: runs the OFFICIAL 'EBU Loudness test set' (tech.ebu.ch, v5.0) from a folder where the owner has
downloaded it. The EBU terms of use (July 2019) allow use only for internal R&D, not for business use, and forbid
redistribution: the files are never copied into the repository, and running this mode means the owner accepted
those terms (``--accept-ebu-terms``). Files are matched by the case numbers in their names (``3341-<n>``,
``3342-<n>``), which also covers the authentic-programme cases 3341 #7/#8 and 3342 #5/#6 that only exist there;
unmatched files are listed, not guessed. The SHA-256 of every file is recorded.

Usage:  python -I tools/loudness_compliance.py [--out FILE] [--ebu-dir DIR --accept-ebu-terms]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = os.path.dirname(HERE)
sys.path.insert(0, MODULE)

EXPECT_3341 = {1: {"I": -23.0}, 2: {"I": -33.0}, 3: {"I": -23.0}, 4: {"I": -23.0}, 5: {"I": -23.0}, 6: {"I": -23.0},
               7: {"I": -23.0}, 8: {"I": -23.0}}
EXPECT_3342 = {1: 10.0, 2: 5.0, 3: 20.0, 4: 15.0, 5: 5.0, 6: 15.0}


def synthetic(meters):
    import numpy as np
    from dkpas_tests import ebu_signals as E
    from dkpas_tests.test_ebu_loudness import NativeMeter, check_3341, py_meter
    out = []
    for name, factory in meters:
        for case in E.CASES_3341:
            x, exp = E.signal_3341(case)
            bad = check_3341(case, factory)
            row = {"meter": name, "document": "EBU Tech 3341 (2023)", "case": case, "pass": not bad,
                   "failures": [list(map(str, b)) for b in bad], "expected": {k: v for k, v in exp.items()
                                                                              if k not in ("bounds",)}}
            if case not in (10, 13):
                r = factory(x).result()
                row["measured"] = {"I": round(r.integrated_lufs, 3), "maxM": round(r.max_momentary_lufs, 3),
                                   "maxS": round(r.max_short_term_lufs, 3), "TP": round(r.true_peak_dbtp, 3)}
            out.append(row)
        for case in E.CASES_3342:
            x, exp = E.t3342(case)
            lra = factory(x).loudness_range() if name == "live engine meter (fx.loudness)" else py_meter(x).loudness_range()
            out.append({"meter": name, "document": "EBU Tech 3342 (2023)", "case": case,
                        "expected": exp, "measured": {"LRA": round(float(lra), 3)},
                        "pass": abs(lra - exp["LRA"]) <= exp["tol"]})
    return out


def official(folder, meters):
    import numpy as np
    import soundfile as sf
    rows, unmatched = [], []
    for fn in sorted(os.listdir(folder)):
        if not fn.lower().endswith((".wav", ".flac")):
            continue
        c41 = [int(n) for n in re.findall(r"3341-(\d+)", fn)]
        c42 = [int(n) for n in re.findall(r"3342-(\d+)", fn)]
        path = os.path.join(folder, fn)
        if not c41 and not c42:
            unmatched.append(fn)
            continue
        x, sr = sf.read(path, dtype="float64", always_2d=True)
        sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
        for name, factory in meters:
            if sr != 48000 and name.startswith("live"):
                continue
            m = factory(x.T)
            r = m.result()
            for c in c41:
                exp = EXPECT_3341.get(c)
                if exp is None:
                    continue                         # M/S/TP cases are covered by the synthetic definitions
                rows.append({"meter": name, "file": fn, "sha256": sha, "case": f"3341-{c}", "expected_I": exp["I"],
                             "measured_I": round(r.integrated_lufs, 3), "pass": abs(r.integrated_lufs - exp["I"]) <= 0.1})
            for c in c42:
                exp = EXPECT_3342.get(c)
                lra = m.loudness_range()
                rows.append({"meter": name, "file": fn, "sha256": sha, "case": f"3342-{c}", "expected_LRA": exp,
                             "measured_LRA": round(float(lra), 3), "pass": abs(lra - exp) <= 1.0})
    return rows, unmatched


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(MODULE)), "docs", "acceptance",
                                                  "evidence", "loudness_compliance.json"))
    ap.add_argument("--ebu-dir")
    ap.add_argument("--accept-ebu-terms", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    from dkpas_tests.test_ebu_loudness import NativeMeter, py_meter
    from dkpas.native_bridge import is_available
    meters = [("file meter (dkpas.mastering.loudness)", py_meter)]
    if is_available():
        meters.append(("live engine meter (fx.loudness)", NativeMeter))
    report = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "signals": "synthesised from the published definitions of EBU Tech 3341/3342 (not the EBU files)",
              "not_reproducible_without_official_files": ["3341-7", "3341-8", "3342-5", "3342-6"]}
    if a.ebu_dir:
        if not a.accept_ebu_terms:
            print("the official EBU test set is for internal R&D only (EBU terms of use, July 2019): pass "
                  "--accept-ebu-terms to confirm the owner accepted them", file=sys.stderr)
            return 2
        rows, unmatched = official(a.ebu_dir, meters)
        report.update({"signals": "official EBU Loudness test set (owner's copy; not redistributed) © EBU",
                       "results": rows, "unmatched_files": unmatched})
    else:
        report["results"] = synthetic(meters)
    report["all_pass"] = all(r["pass"] for r in report["results"])
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{sum(r['pass'] for r in report['results'])}/{len(report['results'])} pass -> {a.out}")
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
