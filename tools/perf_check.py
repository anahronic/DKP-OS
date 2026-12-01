# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Замер производительности: запуск окна и открытие документов (DKP-DEV-001.15, TEST_PLAN).

Сравнивает текущую рабочую копию с другой версией (по умолчанию — контур Stable ``.stable``,
v1.4.1). Каждый замер выполняется в отдельном процессе с изолированным профилем и offscreen Qt;
итог — медиана по ``--runs`` запускам.

Что измеряется (секунды):
* ``process`` — весь процесс: запуск интерпретатора, импорт, окно, открытие файлов, выход;
* ``import`` — импорт PySide6 и ``dkpreadeditor.mainwindow``;
* ``window`` — создание и показ ``MainWindow``;
* ``open_pdf`` — открытие PDF на 100 страниц;
* ``open_docx`` — открытие DOCX примерно на 50 страниц.

    python tools/perf_check.py [--compare .stable] [--runs 5] [--json отчёт.json]
Код завершения 0, если текущая версия не медленнее сравниваемой больше чем на ``--tolerance``
(по умолчанию 15 % и не меньше 0,05 с — шум измерения).
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRICS = ("process", "import", "window", "open_pdf", "open_docx")

CHILD = r'''
import json, os, sys, time
t0 = time.perf_counter()
sys.path.insert(0, os.getcwd())
from PySide6.QtWidgets import QApplication
app = QApplication([])
from dkpreadeditor.mainwindow import MainWindow
t1 = time.perf_counter()
w = MainWindow()
w.resize(1300, 860)
w.show()
app.processEvents()
t2 = time.perf_counter()
w.open_path(sys.argv[1])
app.processEvents()
t3 = time.perf_counter()
w.open_path(sys.argv[2])
app.processEvents()
t4 = time.perf_counter()
print(json.dumps({"import": t1 - t0, "window": t2 - t1, "open_pdf": t3 - t2, "open_docx": t4 - t3}))
sys.stdout.flush()
os._exit(0)
'''


def make_samples(folder: Path):
    import docx
    import pymupdf
    pdf = folder / "perf-100p.pdf"
    d = pymupdf.open()
    for k in range(100):
        page = d.new_page(width=595, height=842)
        for line in range(40):
            page.insert_text((60, 60 + line * 18), f"Page {k + 1}, line {line + 1}: lorem ipsum dolor sit amet")
    d.save(str(pdf))
    d.close()
    docx_path = folder / "perf-50p.docx"
    doc = docx.Document()
    for k in range(50):
        doc.add_heading(f"Section {k + 1}", level=2)
        for p in range(12):
            doc.add_paragraph("Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 3
                              + "Русский текст для проверки. ")
    doc.save(str(docx_path))
    return pdf, docx_path


def measure(root: Path, pdf: Path, docx_path: Path, child: Path):
    profile = tempfile.mkdtemp(prefix="dkp-perf-profile-")
    env = dict(os.environ, DKP_PROFILE_DIR=profile, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    if sys.platform == "win32":
        env.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    start = time.perf_counter()
    r = subprocess.run([sys.executable, str(child), str(pdf), str(docx_path)], cwd=root, env=env,
                       capture_output=True, text=True, timeout=300)
    total = time.perf_counter() - start
    if r.returncode != 0:
        raise SystemExit(f"замер в {root} не удался (код {r.returncode}):\n{r.stderr[-2000:]}")
    data = json.loads(r.stdout.strip().splitlines()[-1])
    data["process"] = total
    return data


def run(roots, runs, folder):
    pdf, docx_path = make_samples(folder)
    child = folder / "perf_child.py"
    child.write_text(CHILD, encoding="utf-8")
    results = {name: [] for name in roots}
    for _ in range(runs):
        for name, root in roots.items():  # чередование версий уменьшает влияние фоновой нагрузки
            results[name].append(measure(root, pdf, docx_path, child))
    return {name: {m: statistics.median(r[m] for r in rs) for m in METRICS} for name, rs in results.items()}


def compare(med, tolerance, floor):
    cur, base = med["current"], med.get("baseline")
    problems = []
    if base:
        for m in METRICS:
            if cur[m] > base[m] * (1 + tolerance) and cur[m] - base[m] > floor:
                problems.append(f"{m}: {cur[m]:.3f} с против {base[m]:.3f} с")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="Замер производительности DKPReadEditor (DKP-DEV-001.15)")
    ap.add_argument("--compare", default=str(ROOT / ".stable"), help="корень другой версии ('' — без сравнения)")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--tolerance", type=float, default=0.15)
    ap.add_argument("--floor", type=float, default=0.05)
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    roots = {"current": ROOT}
    if a.compare:
        base = Path(a.compare)
        if not (base / "dkpreadeditor" / "mainwindow.py").is_file():
            raise SystemExit(f"нет версии для сравнения: {base}")
        roots["baseline"] = base
    with tempfile.TemporaryDirectory(prefix="dkp-perf-") as tmp:
        med = run(roots, a.runs, Path(tmp))
    print(f"медиана по {a.runs} запускам, секунды")
    print(f"{'метрика':<10}" + "".join(f"{n:>12}" for n in med) + ("    разница" if "baseline" in med else ""))
    for m in METRICS:
        row = f"{m:<10}" + "".join(f"{med[n][m]:>12.3f}" for n in med)
        if "baseline" in med:
            d = med["current"][m] - med["baseline"][m]
            row += f"   {d:+.3f} ({d / med['baseline'][m] * 100:+.0f} %)"
        print(row)
    problems = compare(med, a.tolerance, a.floor)
    if a.json:
        Path(a.json).write_text(json.dumps({"runs": a.runs, "median": med, "problems": problems,
                                            "python": sys.version.split()[0]}, indent=2), encoding="utf-8")
    print("ИТОГ:", "не медленнее базовой версии" if not problems else "МЕДЛЕННЕЕ: " + "; ".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
