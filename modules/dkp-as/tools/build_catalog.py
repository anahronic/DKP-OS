# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Единый каталог критериев приёмки DKP Audio Studio (DKP-DEV-011 D9, AS8R-09; DKP-DEV-011-R1 этап A).

Источники критериев — исходные ТЗ DEV-001…007 (``docs/specifications``, хеши — входной комплект f6fcd94f…) и
AS8R-01…09, D10…D13 из S-30. Статус и поля инвентаризации (реализация, расположение, способ проверки, дефекты,
исправления, доказательства) — только из ``docs/inventory/current.json`` (проверено в DKP OS); исходный статус
на базовом коммите R1 — ``docs/inventory/baseline_4a65cc0.json``. Заявления поставщика (docs/upstream) не
переносятся. Результат — ``docs/ACCEPTANCE_CATALOG.json`` и ``.md``; тест ``dkpas_tests/test_catalog.py`` сверяет
их с источниками и проверяет, что у каждого PASS есть существующие тесты.

    python modules/dkp-as/tools/build_catalog.py [--check]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1]
SPECS = MODULE / "docs" / "specifications"
INVENTORY = MODULE / "docs" / "inventory" / "current.json"
BASELINE = MODULE / "docs" / "inventory" / "baseline_4a65cc0.json"
OUT_JSON = MODULE / "docs" / "ACCEPTANCE_CATALOG.json"
OUT_MD = MODULE / "docs" / "ACCEPTANCE_CATALOG.md"
STATUSES = ("PASS", "PARTIAL", "FAIL", "BLOCKED", "NOT_TESTED")   # словарь DKP-DEV-011-R1
ID_RE = re.compile(r"^\|\s*((?:AT|AS\d+R?|AS-QA-\d{3})-\d{2})\s*\|(.*)\|\s*$")
PRIO = {"P0", "P1", "P2", "HIGH", "MEDIUM", "LOW", "CRITICAL"}
S30 = [
    ("AS8R-01", "P0", "Ownership, shutdown и crash: граф передаётся движку ровно один раз, безопасный порядок остановки"),
    ("AS8R-02", "P0", "Транзакции сохранения, импорт и безопасность путей (ProjectStore)"),
    ("AS8R-03", "P0", "Настоящий звук и однозначный жизненный цикл устройства, без скрытой подмены"),
    ("AS8R-04", "P0", "Единый контроллер, ревизии и микшер (живые параметры, без перестройки графа)"),
    ("AS8R-05", "P0", "Общий экспорт и форматы для GUI, CLI и хоста"),
    ("AS8R-06", "P0", "Запись в проект и целостность данных"),
    ("AS8R-07", "P0", "SessionCompiler и настоящий граф проекта"),
    ("AS8R-08", "P0", "Настоящая интеграция с DKP OS и защита данных"),
    ("AS8R-09", "P0", "Чистая сборка, версии и доказательства"),
    ("D10", "P0", "VST3 и CLAP (AS7-13/14/15)"),
    ("D11", "P1", "Live, расширенное редактирование, встроенные инструменты и эффекты"),
    ("D12", "P1", "Мастеринг, реставрация и форматы"),
    ("D13", "P0", "Контрольная точка Audio Studio"),
]


def parse_specs() -> list:
    out, seen = [], set()
    for f in sorted(SPECS.glob("DKP-AS-DEV-*.md")):
        source = f.stem.replace("DKP-AS-", "")
        for line in f.read_text(encoding="utf-8").splitlines():
            m = ID_RE.match(line.strip())
            if not m:
                continue
            cid = m.group(1)
            cells = [c.strip() for c in m.group(2).split("|")]
            prio = next((c for c in cells if c.upper() in PRIO), "")
            text = " — ".join(c for c in cells if c and c != prio)
            key = (source, cid)
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": cid, "source": source, "priority": prio, "requirement": text[:400]})
    for cid, prio, text in S30:
        out.append({"id": cid, "source": "S-30", "priority": prio, "requirement": text})
    return out


FIELDS = ("implementation", "location", "verification", "defects", "fixes", "evidence", "work_package")


def build() -> dict:
    inv = json.loads(INVENTORY.read_text(encoding="utf-8"))["criteria"]
    base = json.loads(BASELINE.read_text(encoding="utf-8"))["criteria"]
    rows = []
    for r in parse_specs():
        st = inv.get(f"{r['source']}:{r['id']}") or inv.get(r["id"])
        if st is None:
            raise SystemExit(f"{r['id']}: no inventory entry in {INVENTORY.name}")
        b = base.get(f"{r['source']}:{r['id']}") or base.get(r["id"]) or {}
        rows.append({**r, "baseline_status": b.get("status", ""), "status": st["status"],
                     **{k: st.get(k, [] if k in ("location", "evidence") else "") for k in FIELDS}})
    counts = {s: sum(1 for x in rows if x["status"] == s) for s in STATUSES}
    return {"schema": 2, "module": "dkp-as", "version": "0.7.0+dkp1", "counts": counts, "criteria": rows}


def _cell(text) -> str:
    if isinstance(text, list):
        text = "; ".join(f"`{e}`" for e in text)
    return str(text or "").replace("|", "/").replace("\n", " ")


def render_md(cat: dict) -> str:
    lines = ["# DKP Audio Studio — каталог критериев приёмки (DKP-DEV-011-R1)", "",
             "Сгенерировано `tools/build_catalog.py` из `docs/specifications/DKP-AS-DEV-001…007.md` и S-30; статусы и "
             "поля — `docs/inventory/current.json` (проверено в DKP OS), «Было» — базовая инвентаризация на 4a65cc0. "
             "Статусы: PASS, FAIL, PARTIAL, BLOCKED, NOT_TESTED. Число тестов не считается доказательством полноты.", "",
             "Итог: " + ", ".join(f"**{k}** {v}" for k, v in cat["counts"].items() if v), "",
             "| ID | Источник | Требование | Было → статус | Реализация и расположение | Проверка и доказательства "
             "| Дефекты → исправления |",
             "|----|----------|------------|---------------|---------------------------|---------------------------"
             "|------------------------|"]
    for r in cat["criteria"]:
        req = r["requirement"].replace("|", "/")[:160]
        impl = _cell(r["implementation"]) + (" — " + _cell(r["location"]) if r["location"] else "")
        ver = _cell(r["verification"]) + (" — " + _cell(r["evidence"]) if r["evidence"] else "")
        fix = _cell(r["defects"]) + " → " + _cell(r["fixes"]) + (f" ({r['work_package']})"
                                                                  if r["work_package"] not in ("", "—") else "")
        lines.append(f"| {r['id']} | {r['source']} | {req} | {r['baseline_status']} → **{r['status']}** | {impl} | "
                     f"{ver} | {fix} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cat = build()
    text_json = json.dumps(cat, ensure_ascii=False, indent=1) + "\n"
    text_md = render_md(cat)
    if "--check" in argv:
        ok = (OUT_JSON.read_text(encoding="utf-8") == text_json and OUT_MD.read_text(encoding="utf-8") == text_md)
        print("catalog up to date" if ok else "catalog is stale: run tools/build_catalog.py")
        return 0 if ok else 1
    OUT_JSON.write_text(text_json, encoding="utf-8", newline="\n")
    OUT_MD.write_text(text_md, encoding="utf-8", newline="\n")
    print(f"{len(cat['criteria'])} criteria: {cat['counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
