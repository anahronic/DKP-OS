# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Финальный evidence-прогон DKP-ACE: тесты (лог) + эксперименты E1–E5.

Запуск: python tools/run_evidence.py <project_root>
Создаёт:
  evidence/test-logs/test_run_<ts>.txt   — полный лог pytest
  evidence/benchmarks/e<n>.json          — фактические эксперименты
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def run(cmd: list, env: dict) -> tuple[int, str]:
    started = time.monotonic()
    result = subprocess.run(cmd, cwd=ROOT, env=env,
                           capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def main() -> int:
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["PYTHONPATH"] = os.path.join(ROOT, "src")
    # headless Qt: локальные библиотеки (если нужны)
    qt_libs = os.path.join(ROOT, "..", "ace_env", "qt-libs",
                           "usr", "lib", "x86_64-linux-gnu")
    if os.path.isdir(qt_libs) and os.path.exists(
            os.path.join(qt_libs, "libEGL.so.1")):
        env["LD_LIBRARY_PATH"] = qt_libs + os.pathsep + \
                                env.get("LD_LIBRARY_PATH", "")

    logs_dir = os.path.join(ROOT, "evidence", "test-logs")
    bench_dir = os.path.join(ROOT, "evidence", "benchmarks")
    os.makedirs(logs_dir, exist_ok=True)
    os.makedirs(bench_dir, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # 1) полный тестовый прогон (лог + exit code)
    log_path = os.path.join(logs_dir, f"test_run_{ts}.txt")
    code, output = run([sys.executable, "-m", "pytest", "tests", "-q",
                        "--no-header", "-v"], env)
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write(f"# command: python -m pytest tests -q --no-header -v\n"
                 f"# exit code: {code}\n"
                 f"# env: python {sys.version.split()[0]}, "
                 f"QT_QPA_PLATFORM={env['QT_QPA_PLATFORM']}\n\n")
        fh.write(output)
    print(f"tests exit={code}; log saved: {log_path}")

    # 2) эксперименты E1–E5 (фактические измерения)
    bench_profile = os.path.join(ROOT, "evidence", ".bench_profile")
    env["DKP_ACE_PROFILE_DIR"] = bench_profile
    import shutil
    shutil.rmtree(bench_profile, ignore_errors=True)
    summary = {}
    for experiment in ("e1", "e2", "e3", "e4", "e5"):
        code, output = run(
            [sys.executable, "-m", "dkp_ace.cli.main", "benchmark",
             experiment], env)
        out_path = os.path.join(bench_dir, f"{experiment}.json")
        if code == 0:
            # CLI печатает JSON эксперимента — сохраняем фактический вывод
            try:
                data = json.loads(output.strip())
                with open(out_path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=1)
                summary[experiment] = "OK"
                print(f"{experiment}: OK ({data.get('wall_seconds')}s)")
            except json.JSONDecodeError:
                summary[experiment] = "FAILED (no json)"
                with open(out_path + ".log", "w", encoding="utf-8") as fh:
                    fh.write(output)
        else:
            summary[experiment] = f"FAILED exit={code}"
            print(f"{experiment}: {summary[experiment]}")
            with open(out_path + ".log", "w", encoding="utf-8") as fh:
                fh.write(output)

    with open(os.path.join(bench_dir, "summary.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"ts": ts, "experiments": summary,
                   "llm_evidence": "e1_llm_qwen2.5-0.5b_q4km.json "
                                   "(отдельный прогон с llama.cpp)"},
                  fh, ensure_ascii=False, indent=1)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
