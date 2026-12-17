#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Benchmark suite: determinism, reproducibility, performance (ТЗ §27, §32).

Writes benchmark results to benchmarks/benchmark_results.json in the
project root and prints a human-readable summary.
"""
import json
import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

RESULTS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benchmarks", "benchmark_results.json")


def bench(fns, repeat=5):
    """Run a callable repeatedly; return median wall time in ms."""
    times = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fns()
        times.append((time.perf_counter() - t0) * 1000)
    return round(statistics.median(times), 2)


def main():
    from dkp_court.core.axioms import evaluate_axioms
    from dkp_court.core.identity import AttributionBinding, bind_responsibility
    from dkp_court.core.impact import (ChannelBounds, ImpactSet, StateReading,
                                       measure_channel)
    from dkp_court.core.justice import compute_justice
    from dkp_court.api.app import CourtApp

    results = {"suite": "dkp-court-benchmarks", "version": "0.2.0",
               "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "benchmarks": {}}
    b = results["benchmarks"]

    # 1. deterministic kernel: 100 identical justice computations
    def justice_once():
        iset = ImpactSet()
        iset.add(measure_channel(
            "economic_assets", StateReading("economic_assets", 39900.0),
            StateReading("economic_assets", 25000.0),
            ChannelBounds("economic_assets", 39900.0, "bench"), 0.0,
            True, "monetary loss restorable"))
        resp = {"economic_assets": bind_responsibility("economic_assets", [
            AttributionBinding("economic_assets", "S1", 2.0, "chain"),
            AttributionBinding("economic_assets", "S2", 1.0, "chain")])}
        return compute_justice("bench-1", iset, resp, evaluate_axioms())

    digests = {justice_once().digest() for _ in range(100)}
    b["justice_determinism_100x"] = {
        "identical": len(digests) == 1, "distinct_results": len(digests)}
    b["justice_compute_ms"] = bench(justice_once, repeat=50)

    # 2. full application boot + corpus build (fresh dir)
    tmp = tempfile.mkdtemp(prefix="dkp-bench-")
    t0 = time.perf_counter()
    app = CourtApp(data_dir=tmp, build_corpus=True, local_mode=True)
    b["corpus_build_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    b["corpus_documents"] = app.corpus_stats()["documents"]

    # 3. case creation (deterministic intake analysis)
    r = app.create_case(
        None, "בדיקה: עבודה לא שולמה",
        "עבדתי שבועיים אצל הנתבע, התחייב לשלם 6000 שקלים ולא שילם. יש חוזה "
        "והודעות. תאריך: 2026-05-01.")
    cid = r["case_id"]
    b["case_create_ms"] = bench(lambda: app.create_case(
        None, "בדיקה: עבודה לא שולמה",
        "עבדתי שבועיים אצל הנתבע, התחייב לשלם 6000 שקלים ולא שילם. יש חוזה "
        "והודעות. תאריך: 2026-05-01."), repeat=3)

    # 4. simulation series 1 / 10 / 100
    for n in (1, 10, 100):
        key = f"simulation_{n}_runs_ms"
        b[key] = bench(lambda n=n: app.run_simulation(None, cid, n), repeat=3)
    rep1 = app.run_simulation(None, cid, 10)
    rep2 = app.run_simulation(None, cid, 10)
    b["simulation_reproducibility_10x"] = {
        "identical": rep1["runs_detail"] == rep2["runs_detail"]}

    # 5. search benchmarks
    b["fts_search_ms"] = bench(lambda: app.corpus_search("חוק החוזים", "fts"))
    b["reliable_forecast_ms"] = bench(
        lambda: app.reliable_forecast(None, cid, 10), repeat=3)
    b["adversarial_round_ms"] = bench(
        lambda: app._adversarial(cid).run_round(app.get_case(cid), app._load_evidence(cid)), repeat=3)
    b["reference_search_ms"] = bench(
        lambda: app.corpus_search(
            'חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60', "reference"))

    # 6. citation verification (fabricated + real)
    b["citation_verify_ms"] = bench(
        lambda: app.verify_citation('חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60', event_date="2026-01-01"))

    # 7. strategy + settlement + report
    b["strategy_report_ms"] = bench(lambda: app.strategy_report(None, cid))
    b["settlement_options_ms"] = bench(lambda: app.settlement_options(None, cid))
    b["export_report_ms"] = bench(lambda: app.export_report(None, cid))

    # 8. throughput: 30 case creations + analyses
    def batch():
        for i in range(30):
            c = app.create_case(
                None, f"בדיקה {i}",
                "קניתי מוצר תמורת 3000 שקלים שלא עובד. הודעתי למוכר והוא מסרב להחזיר. "
                "יש קבלה ותמונות. תאריך: 2026-06-0" + str(i % 9 + 1) + ".")
            app.analyze_case(None, c["case_id"])
    b["batch_30_cases_ms"] = bench(batch, repeat=1)

    import os
    os.makedirs(os.path.dirname(RESULTS_FILE), exist_ok=True)
    with open(RESULTS_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    ok = (b["justice_determinism_100x"]["identical"]
          and b["simulation_reproducibility_10x"]["identical"])
    print("\nBENCHMARK SUITE:", "PASS" if ok else "FAIL",
          "(determinism invariants:",
          "justice OK," if b["justice_determinism_100x"]["identical"] else "justice FAIL,",
          "simulation OK)" if b["simulation_reproducibility_10x"]["identical"]
          else "simulation FAIL)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
