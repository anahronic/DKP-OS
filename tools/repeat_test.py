# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Серия повторных запусков тестов (S-28 §5): каждый повтор — отдельный процесс pytest; записываются итог,
время и нагрузка процессора. Нестабильность не скрывается: любой неуспех — код завершения 1 и запись в отчёте.

Использование:
    python tools/repeat_test.py --count 20 [--json отчёт.json] [--annotate] ТЕСТ [ТЕСТ…]

``--annotate`` — итог аннотацией GitHub Actions (видна в публичном API проверок). Только стандартная библиотека
и, если установлен, psutil (нагрузка процессора в Windows).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load() -> dict:
    out = {"cpus": os.cpu_count()}
    if hasattr(os, "getloadavg"):
        out["loadavg_1m"] = round(os.getloadavg()[0], 2)
    try:
        import psutil
        out["cpu_percent"] = psutil.cpu_percent(interval=0.3)
        out["memory_percent"] = psutil.virtual_memory().percent
    except Exception:       # noqa: BLE001 — psutil не обязателен
        pass
    return out


def run_once(tests, timeout) -> tuple[dict, float]:
    with tempfile.TemporaryDirectory(prefix="dkp-repeat-") as tmp:
        junit = Path(tmp) / "r.xml"
        t0 = time.monotonic()
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--timeout={timeout}",
                            f"--junitxml={junit}", *tests], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        took = time.monotonic() - t0
        results = {}
        if junit.exists():
            for case in ET.parse(junit).getroot().iter("testcase"):
                name = f"{case.get('classname')}::{case.get('name')}"
                if case.find("failure") is not None or case.find("error") is not None:
                    el = case.find("failure") if case.find("failure") is not None else case.find("error")
                    results[name] = {"ok": False, "time": float(case.get("time") or 0),
                                     "message": (el.get("message") or "")[:500]}
                elif case.find("skipped") is not None:
                    results[name] = {"ok": False, "skipped": True, "time": 0.0}
                else:
                    results[name] = {"ok": True, "time": float(case.get("time") or 0)}
        if not results:
            results["(pytest)"] = {"ok": False, "time": took, "message": (r.stdout + r.stderr)[-500:]}
        return results, took


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--count", type=int, default=20)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--json")
    ap.add_argument("--annotate", action="store_true")
    ap.add_argument("tests", nargs="+")
    a = ap.parse_args(argv)
    runs = []
    for k in range(a.count):
        before = load()
        results, took = run_once(a.tests, a.timeout)
        runs.append({"n": k + 1, "load": before, "seconds": round(took, 1), "results": results})
        bad = [n for n, r in results.items() if not r["ok"]]
        print(f"повтор {k + 1}/{a.count}: {'неуспех: ' + ', '.join(bad) if bad else 'успех'} · {took:.1f} с · "
              f"нагрузка {before}", flush=True)
    summary = {}
    for run in runs:
        for name, r in run["results"].items():
            s = summary.setdefault(name, {"passed": 0, "failed": 0, "max_time": 0.0, "messages": []})
            s["passed" if r["ok"] else "failed"] += 1
            s["max_time"] = max(s["max_time"], r.get("time", 0.0))
            if not r["ok"] and r.get("message"):
                s["messages"].append(f"#{run['n']}: {r['message']}")
    report = {"platform": platform.platform(), "python": platform.python_version(), "count": a.count,
              "tests": a.tests, "summary": summary, "runs": runs}
    if a.json:
        Path(a.json).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    failed = sum(s["failed"] for s in summary.values())
    lines = [f"{n}: {s['passed']}/{s['passed'] + s['failed']} успешно, макс. {s['max_time']:.1f} с"
             for n, s in summary.items()]
    print("\n".join(lines))
    if a.annotate:
        text = (f"Repeat series ({platform.system()}, {a.count} runs): " + "; ".join(lines)).replace("\n", " ")
        print(f"::{'error' if failed else 'notice'} title=Repeat series ({platform.system()})::{text}")
        for s in summary.values():
            for m in s["messages"][:5]:
                print(f"::error title=Repeat failure::{m.replace(chr(10), ' ')[:900]}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
