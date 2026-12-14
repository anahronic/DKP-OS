# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Единый каталог критериев приёмки DKP Audio Studio (DKP-DEV-011 D9, AS8R-09).

Источники критериев — исходные ТЗ DEV-001…007 (``docs/specifications``, хеши — входной комплект f6fcd94f…) и
AS8R-01…09, D10…D13 из S-30. Статусы и доказательства — только из ``docs/catalog_status.json`` (проверено в
DKP OS); всё, чего там нет, — ``NOT_REVERIFIED``: заявления поставщика (docs/upstream/ACCEPTANCE_MATRIX) не
переносятся. Результат — ``docs/ACCEPTANCE_CATALOG.json`` и ``.md``; тест ``dkpas_tests/test_catalog.py``
сверяет их с источниками и проверяет, что у каждого PASS есть существующие тесты.

    python modules/dkp-as/tools/build_catalog.py [--check]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1]
SPECS = MODULE / "docs" / "specifications"
STATUS = MODULE / "docs" / "catalog_status.json"
OUT_JSON = MODULE / "docs" / "ACCEPTANCE_CATALOG.json"
OUT_MD = MODULE / "docs" / "ACCEPTANCE_CATALOG.md"
STATUSES = ("PASS", "PARTIAL", "FAIL", "NOT_IMPLEMENTED", "NOT_RUN_HARDWARE", "NOT_RUN", "NOT_REVERIFIED")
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


def build() -> dict:
    status = json.loads(STATUS.read_text(encoding="utf-8"))
    rows = []
    for r in parse_specs():
        st = status.get(f"{r['source']}:{r['id']}") or status.get(r["id"]) or {}
        rows.append({**r, "status": st.get("status", "NOT_REVERIFIED"), "evidence": st.get("evidence", []),
                     "note": st.get("note", "заявление поставщика не перепроверено в DKP OS"
                                       if "status" not in st else "")})
    counts = {s: sum(1 for x in rows if x["status"] == s) for s in STATUSES}
    return {"schema": 1, "module": "dkp-as", "version": "0.7.0+dkp1", "counts": counts, "criteria": rows}


def render_md(cat: dict) -> str:
    lines = ["# DKP Audio Studio — каталог критериев приёмки (DKP-DEV-011, D9)", "",
             "Сгенерировано `tools/build_catalog.py` из `docs/specifications/DKP-AS-DEV-001…007.md` и S-30; статусы — "
             "`docs/catalog_status.json` (проверено в DKP OS). `NOT_REVERIFIED` — заявление поставщика не "
             "перепроверено и не принимается.", "",
             "Итог: " + ", ".join(f"**{k}** {v}" for k, v in cat["counts"].items() if v), "",
             "| ID | Источник | Приоритет | Требование | Статус | Доказательства / примечание |",
             "|----|----------|-----------|------------|--------|-----------------------------|"]
    for r in cat["criteria"]:
        req = r["requirement"].replace("|", "/")[:160]
        ev = "; ".join(f"`{e}`" for e in r["evidence"])
        note = (r["note"] or "").replace("|", "/")
        lines.append(f"| {r['id']} | {r['source']} | {r['priority']} | {req} | {r['status']} | "
                     f"{ev}{' — ' if ev and note else ''}{note} |")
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
