# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Финальный прогон тестов DKP-CE с сохранением логов и coverage в evidence/.

Запуск: python tools/run_evidence.py <project_root>
Создаёт:
  evidence/test-logs/test_run_<ts>.txt   — полный лог pytest (passed/failed/skipped)
  evidence/test-logs/coverage_summary.txt — сводка покрытия
  evidence/coverage/coverage.json        — машинный отчёт покрытия
  evidence/screenshots/*.png             — скриншоты экранов UI (offscreen grab)
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def main() -> int:
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.setdefault("DKP_CE_PROFILE_DIR", os.path.join(ROOT, ".tmp_evidence_profile"))
    if "LD_LIBRARY_PATH" not in env:
        # headless-окружение без libEGL: chromium-бандл содержит совместимые библиотеки
        candidates = [
            os.path.expanduser("~/.local/qt-libs"),
            os.path.expanduser("~/.cache/ms-playwright/chromium-1200/chrome-linux64"),
        ]
        for candidate in candidates:
            if os.path.isdir(candidate) and os.path.exists(
                    os.path.join(candidate, "libEGL.so.1")):
                env["LD_LIBRARY_PATH"] = candidate
                break
    logs_dir = os.path.join(ROOT, "evidence", "test-logs")
    os.makedirs(logs_dir, exist_ok=True)
    os.makedirs(os.path.join(ROOT, "evidence", "coverage"), exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = os.path.join(logs_dir, f"test_run_{ts}.txt")

    cmd = [sys.executable, "-m", "pytest", "tests", "--no-header", "-v", "-rs",
           "--cov=dkp_ce.domain", "--cov=dkp_ce.application",
           "--cov=dkp_ce.policy", "--cov-report=term-missing:skip-covered",
           f"--cov-report=json:evidence/coverage/coverage.json"]
    with open(log_path, "w", encoding="utf-8") as log:
        log.write(f"# DKP-CE test run {ts}\n")
        log.write(f"# command: {' '.join(cmd)}\n")
        log.write(f"# python: {sys.version.split()[0]}\n\n")
        proc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=log,
                              stderr=subprocess.STDOUT)
    print(f"log saved: {log_path} (exit={proc.returncode})")

    # скриншоты UI
    shots_dir = os.path.join(ROOT, "evidence", "screenshots")
    os.makedirs(shots_dir, exist_ok=True)
    shot_code = f"""
import sys, os
sys.path.insert(0, {os.path.join(ROOT, 'src')!r})
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ['DKP_CE_PROFILE_DIR'] = {os.path.join(ROOT, '.tmp_evidence_profile')!r}
from PySide6.QtWidgets import QApplication
app = QApplication([])
from dkp_ce.application import Services, build_context
from dkp_ce.ui.main_window import CEWindow
from dkp_ce.ui.theme import apply_theme
ctx = build_context()
svc = Services(ctx)
w = CEWindow(svc)
apply_theme(app, ctx.theme)
w.resize(1100, 700)
w.show()
names = ['home', 'catalog', 'idea', 'workspace', 'review', 'hub',
         'portfolio', 'skills', 'settings']
for i, name in enumerate(names):
    w._nav.setCurrentRow(i)
    app.processEvents()
    out = {shots_dir!r} + '/' + name + '.png'
    w.grab().save(out, 'PNG')
    print('saved', out)
w.shutdown()
"""
    shot_path = os.path.join(ROOT, "evidence", "_shots.py")
    with open(shot_path, "w", encoding="utf-8") as fh:
        fh.write(shot_code)
    shots = subprocess.run([sys.executable, shot_path], cwd=ROOT, env=env,
                           capture_output=True, text=True)
    print(shots.stdout)
    if shots.returncode != 0:
        print(shots.stderr[-2000:])
    os.unlink(shot_path)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
