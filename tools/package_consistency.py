# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Согласованность пакета передачи с проверенным исходным кодом (S-23 §10).

    python tools/package_consistency.py <проверенный_коммит> <коммит_пакета> [--json]

Проверяет, что коммит пакета — потомок проверенного коммита, и перечисляет изменения между ними.
Допустимы только документы (``docs/**``, ``*.md`` в корне, ``PROJECT_STATE.json``); любое другое
изменение (код, тесты, инструменты, CI, зависимости) — непроверенное функциональное изменение, код
возврата 1. Только стандартная библиотека и ``git``.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC_PATTERNS = ("docs/*", "*.md", "PROJECT_STATE.json")


def git(*args) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def is_doc(path: str) -> bool:
    if "/" not in path:
        return path.endswith(".md") or path == "PROJECT_STATE.json"
    return any(fnmatch.fnmatch(path, p) for p in DOC_PATTERNS[:1])


def check(source: str, package: str) -> dict:
    src = git("rev-parse", source).strip()
    pkg = git("rev-parse", package).strip()
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", src, pkg], cwd=ROOT).returncode == 0
    changes = []
    for line in git("diff", "--name-status", "--no-renames", src, pkg).splitlines():
        status, _, path = line.partition("\t")
        changes.append({"status": status, "path": path, "documentation": is_doc(path)})
    functional = [c["path"] for c in changes if not c["documentation"]]
    commits = git("log", "--format=%H %s", f"{src}..{pkg}").splitlines()
    return {"source_commit": src, "package_commit": pkg, "ancestor": ancestor, "commits": commits,
            "changes": changes, "functional_changes": functional,
            "ok": ancestor and not functional}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("package")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    rep = check(a.source, a.package)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print(f"проверенный коммит: {rep['source_commit']}")
        print(f"коммит пакета:      {rep['package_commit']}")
        print(f"потомок: {'да' if rep['ancestor'] else 'НЕТ'}; коммитов между ними: {len(rep['commits'])}")
        for c in rep["changes"]:
            print(f"  {c['status']}  {c['path']}  {'документ' if c['documentation'] else 'ФУНКЦИОНАЛЬНОЕ'}")
        print("ИТОГ: " + ("только документы — непроверенных функциональных изменений нет" if rep["ok"]
                          else "ЕСТЬ непроверенные изменения или пакет не потомок проверенного коммита"))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
