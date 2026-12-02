# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка лицензий фактического дистрибутива DKP OS (D-060, S-21 §2; шаг приёмки выпуска ADR-0011).

    python tools/license_check.py            # окружение, из которого запущен инструмент
    python tools/license_check.py --report docs/acceptance/LICENSE_CHECK.md

Проверяется **установленное** окружение, а не список в файлах:
1. замыкание зависимостей ``requirements.txt`` (с учётом маркеров платформы) — каждая установленная
   поставка есть в ``docs/LICENSE_MATRIX.md``;
2. лицензия каждой поставки (метаданные пакета) — из списка совместимых с AGPL-3.0-or-later при
   связывании, иначе поставка обязана быть компонентом отдельного процесса из
   ``core/components.py`` (``never_import``);
3. модули таких компонентов не импортируются кодом DKP OS (анализ ``import`` во всём пакете);
4. уведомления о лицензиях компонентов (``notices``) присутствуют в установленном пакете;
5. у каждого компонента отдельного процесса указан источник исходного кода.
Код завершения 0 — замечаний нет. Только стандартная библиотека и ``packaging``.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dkpreadeditor.core import components  # noqa: E402

# Лицензии, совместимые с AGPL-3.0-or-later при связывании (подстроки SPDX-выражений и классификаторов)
COMPATIBLE = ("MIT", "BSD", "APACHE", "PSF", "PYTHON SOFTWARE FOUNDATION", "MPL-2.0", "MOZILLA PUBLIC LICENSE 2.0",
              "LGPL", "LESSER GENERAL PUBLIC", "GPL-3.0", "AGPL", "AFFERO", "ISC", "TCL", "HPND", "UNLICENSE",
              "ZLIB", "0BSD", "CC0")
INCOMPATIBLE = ("EPL", "ECLIPSE", "CDDL", "SSPL", "BUSL", "PROPRIETARY", "GPL-2.0-ONLY")
# поставки, которые учитываются в LICENSE_MATRIX под общим именем
ALIASES = {"pyside6-addons": "pyside6", "pyside6-essentials": "pyside6", "shiboken6": "pyside6",
           "pyhanko-certvalidator": "pyhanko", "python-lsp-jsonrpc": "python-lsp-jsonrpc"}


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_closure(requirements: Path) -> dict:
    """{нормализованное имя: Distribution} для requirements.txt и их зависимостей (без extras)."""
    from packaging.requirements import Requirement

    out, missing = {}, []
    stack = []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            stack.append(Requirement(line))
    while stack:
        req = stack.pop()
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        n = norm(req.name)
        if n in out:
            continue
        try:
            dist = metadata.distribution(req.name)
        except metadata.PackageNotFoundError:
            missing.append(req.name)
            continue
        out[n] = dist
        for r in dist.requires or []:
            stack.append(Requirement(r))
    return out, missing


def license_of(dist) -> str:
    m = dist.metadata
    parts = [m.get("License-Expression") or ""]
    lic = (m.get("License") or "").strip()
    if lic and len(lic) < 200:                 # некоторые пакеты кладут сюда полный текст
        parts.append(lic)
    parts += [c.split("::")[-1].strip() for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
    return " | ".join(p for p in parts if p)


def classify(lic: str) -> str:
    up = lic.upper()
    if not up.strip():
        return "unknown"
    if any(t in up for t in INCOMPATIBLE) and not any(t in up for t in ("LGPL", "OR GPL-3.0", "GPL-3.0-ONLY")):
        return "incompatible"
    return "compatible" if any(t in up for t in COMPATIBLE) else "unknown"


def imported_modules(package_dir: Path) -> set:
    mods = set()
    for py in package_dir.rglob("*.py"):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods.add(node.module)
    return mods


def check(root: Path = ROOT):
    problems, rows = [], []
    matrix = (root / "docs" / "LICENSE_MATRIX.md").read_text(encoding="utf-8").lower()
    matrix_norm = re.sub(r"[-_.]+", "-", matrix)
    dists, missing = runtime_closure(root / "requirements.txt")
    for name in missing:
        problems.append(f"{name}: зависимость не установлена — проверяется неполный дистрибутив")
    process_only = {norm(c.distribution): c for c in components.COMPONENTS if c.distribution}
    imports = imported_modules(root / "dkpreadeditor")
    for n, dist in sorted(dists.items()):
        lic = license_of(dist)
        kind = classify(lic)
        comp = process_only.get(n)
        listed = ALIASES.get(n, n) in matrix_norm
        rows.append((dist.metadata["Name"], dist.version, lic, kind, "процесс" if comp else "импорт", listed))
        if not listed:
            problems.append(f"{n}: нет в docs/LICENSE_MATRIX.md")
        if kind == "unknown":
            problems.append(f"{n}: лицензия не распознана ({lic!r})")
        if comp is not None and comp.never_import:
            top = comp.module.split(".")[0]
            bad = sorted(m for m in imports if m == top or m.startswith(top + "."))
            if bad:
                problems.append(f"{n}: модуль импортируется в DKP OS ({', '.join(bad)}), допустим только отдельный процесс")
            for rel in comp.notices:
                if not any(str(f).replace("\\", "/") == rel for f in dist.files or ()):
                    problems.append(f"{n}: нет уведомления о лицензиях {rel} в установленном пакете")
            if not comp.source:
                problems.append(f"{n}: не указан источник исходного кода")
        elif kind == "incompatible":
            problems.append(f"{n}: лицензия {lic!r} несовместима со связыванием, а пакет не объявлен "
                            "компонентом отдельного процесса (core/components.py)")
    # вложенные компоненты с несовместимой лицензией, которые метаданные пакета не показывают
    for comp in components.COMPONENTS:
        if comp.never_import and comp.distribution and norm(comp.distribution) not in dists:
            problems.append(f"{comp.distribution}: объявлен в core/components.py, но не установлен")
    return problems, rows


def report(problems, rows) -> str:
    lines = ["# Проверка лицензий дистрибутива (tools/license_check.py)", "",
             f"Python {sys.version.split()[0]}, {sys.platform}; поставок: {len(rows)}.", "",
             "| Поставка | Версия | Лицензия (метаданные) | Оценка | Граница | В LICENSE_MATRIX |",
             "|----------|--------|-----------------------|--------|---------|------------------|"]
    for name, ver, lic, kind, boundary, listed in rows:
        lines.append(f"| {name} | {ver} | {lic.replace('|', '/')} | {kind} | {boundary} | {'да' if listed else 'НЕТ'} |")
    lines += ["", "## Замечания", ""] + ([f"* {p}" for p in problems] or ["Нет."])
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", help="записать отчёт Markdown")
    a = ap.parse_args(argv)
    problems, rows = check()
    if a.report:
        Path(a.report).write_text(report(problems, rows), encoding="utf-8", newline="\n")
    for p in problems:
        print("ERROR:", p)
    print(f"поставок проверено: {len(rows)}; замечаний: {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
