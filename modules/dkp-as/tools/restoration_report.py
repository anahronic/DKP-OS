# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restoration metrics report (DKP-DEV-011-R1, stage F; AS-RST "separate report for speech vs music, false positives
on clean fixture"): seeded synthetic speech-like and music-like fixtures (dkpas_tests/restoration_fixtures.py) with
noise, hum, clicks and clipping; every metric is measured against the clean reference. Objective measurements only:
no listening test is claimed.

Usage:  python -I tools/restoration_report.py [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = os.path.dirname(HERE)
sys.path.insert(0, MODULE)


def r(v, n=2):
    return round(float(v), n)


def fixture_metrics(kind: str):
    import numpy as np
    from dkpas.restoration import ops as R
    from dkpas_tests import restoration_fixtures as F
    SR = F.SR
    clean = F.speech_like(6.0) if kind == "speech" else F.music_like(6.0)
    n = clean.shape[1]
    out = {}
    # hum 50 Hz + harmonics
    x = clean + F.hum(n, 50.0)
    y, _ = R.dehum(x, SR, 50.0, 8, 30.0)
    yc, _ = R.dehum(clean, SR, 50.0, 8, 30.0)
    mid = slice(SR, n - SR)
    out["dehum"] = {"residual_hum_db": {f"{50 * k} Hz": r(20 * np.log10(F.tone_level(y[0, mid] - yc[0, mid], 50 * k) /
                                                                       F.tone_level(x[0, mid] - clean[0, mid], 50 * k)))
                                        for k in (1, 2, 3, 5)},
                    "signal_change_snr_db": r(F.snr_db(clean[:, mid], yc[:, mid]))}
    # clicks
    xc, pos = F.add_clicks(clean, 30)
    m = R.detect_clicks(xc, SR)
    found = sum(1 for p in pos if m[max(0, p - 3):p + 6].any())
    yk, info = R.declick(xc, SR)
    red = []
    for p in pos:
        w = slice(p - 8, p + 12)
        red.append(20 * np.log10(np.max(np.abs(yk[:, w] - clean[:, w])) / np.max(np.abs(xc[:, w] - clean[:, w]))))
    y0, info0 = R.declick(clean, SR)
    out["declick"] = {"clicks": len(pos), "detected": found, "click_amplitude_change_db_median": r(np.median(red)),
                      "click_amplitude_change_db_worst": r(np.max(red)),
                      "false_positives_on_clean": info0["clicks"],
                      "false_positives_per_minute": r(info0["clicks"] * 60.0 / (n / SR)),
                      "clean_samples_changed": int(np.count_nonzero(np.any(y0 != clean, axis=0)))}
    # noise
    lead = np.zeros((2, SR))
    cl = np.concatenate([lead, clean], axis=1)
    for noise, gen in (("white", F.white), ("pink", F.pink)):
        for level in (0.01, 0.03):
            nz = gen(cl.shape[1], level)
            xn = cl + nz
            prof = R.noise_profile(xn, SR, R.Selection(0, SR))
            yn, _ = R.denoise(xn, SR, prof, 20.0)
            body = slice(SR + SR // 2, cl.shape[1] - SR // 2)
            out.setdefault("denoise", {})[f"{noise}_{level}"] = {
                "snr_in_db": r(F.snr_db(cl[:, body], xn[:, body])), "snr_out_db": r(F.snr_db(cl[:, body], yn[:, body])),
                "correlation": r(np.corrcoef(cl[0, body], yn[0, body])[0, 1], 4)}
    # clipping (bounded)
    xcl = F.clip(clean * 1.25, 0.3)
    ref = clean * 1.25
    yd, info = R.declip(xcl, SR, level=0.3)
    mk = np.abs(xcl[0]) >= 0.3
    if mk.any():
        eb = np.sqrt(np.mean((xcl[0, mk] - ref[0, mk]) ** 2))
        ea = np.sqrt(np.mean((yd[0, mk] - ref[0, mk]) ** 2))
        out["declip"] = {"clipped_fraction": r(mk.mean(), 4), "error_change_db": r(20 * np.log10(ea / eb)),
                         "runs_repaired": info["runs_repaired"], "runs_too_long": info["runs_too_long"]}
    # selection: untouched outside
    sel = R.Selection(SR, 2 * SR, fade=480)
    ys, _ = R.dehum(x, SR, 50.0, sel=sel)
    out["selection"] = {"outside_bit_identical": bool(np.array_equal(ys[:, :SR], x[:, :SR]) and
                                                      np.array_equal(ys[:, 2 * SR:], x[:, 2 * SR:])),
                        "transition_samples_each_side": 480}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(MODULE)), "docs", "acceptance",
                                                  "evidence", "restoration_metrics.json"))
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    rep = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "fixtures": "seeded synthetic speech-like and music-like signals (dkpas_tests/restoration_fixtures.py)",
           "note": "objective metrics against the clean reference; no listening test claimed; no recovery of "
                   "irreversibly lost signal claimed (clicks and clipping are re-estimated from context)",
           "speech": fixture_metrics("speech"), "music": fixture_metrics("music")}
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps({k: rep[k] for k in ("speech", "music")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
