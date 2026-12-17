#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Генерация FEATURE_REGISTRY.md из registry/registry.json (R1.4:
один источник, машинный счёт)."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "registry", "registry.json")
DST = os.path.join(ROOT, "FEATURE_REGISTRY.md")


def main():
    reg = json.load(open(SRC, encoding="utf-8"))
    entries = reg["entries"]
    areas = reg["areas"]
    by_status = {}
    for x in entries:
        by_status[x["status"]] = by_status.get(x["status"], 0) + 1
    lines = [
        "# Реестр функций DKP Graphics Studio v" + reg["version"],
        "",
        "**Источник:** `registry/registry.json` (этот файл сгенерирован "
        "`tools/gen_registry.py`; счёт статусов машинный, сверяется "
        "тестом `dkpgraphics_tests/test_registry_r14.py`).",
        "",
        "**Итог по статусам:** " + " · ".join(
            f"**{k}** — {by_status.get(k, 0)}" for k in reg["statuses"]),
        "",
        "Каждая подтверждённая позиция: идентификатор теста, проверяемое "
        "утверждение, пользовательский вход и путь к результату; "
        "`[API]` — доступно только через API/CLI.",
        "",
    ]
    order = list(areas)
    for area in order:
        rows = [x for x in entries if x["area"] == area]
        if not rows:
            continue
        lines.append(f"## {area} — {areas[area]}")
        lines.append("")
        for x in rows:
            tag = " **[API]**" if x.get("api_only") else ""
            tests = ", ".join(f"`{t}`" for t in x["tests"]) or "—"
            lines.append(
                f"- **{x['id']}: {x['function']} — {x['status']}**{tag}")
            if x["status"] == "подтверждено":
                lines.append(f"  - тест: {tests}")
                lines.append(f"  - проверяется: {x['assertion']}")
                lines.append(f"  - вход: {x['user_input']} → результат: "
                             f"`{x['result']}`")
            elif x.get("open_task"):
                lines.append(f"  - задача закрытия: {x['open_task']}")
        lines.append("")
    lines.append("## Отдельно разведённые операции (R1.4)")
    lines.append("")
    lines.append("| Группа | Конкретные операции | Статус |")
    lines.append("| --- | --- | --- |")
    lines.append("| PSD импорт слоёв | `import_psd` (psd-tools): "
                 "слои/маски/бленды/видимость; текст и смарт-объекты — "
                 "композитом с отчётом утрат | PSD-IMP |")
    lines.append("| PSD плоский экспорт | `export_psd`: собственный "
                 "writer (RLE, RGB+A), проверен psd-tools-ридером | "
                 "PSD-FLAT |")
    lines.append("| PSD редактируемый экспорт | послойная запись writer'ом "
                 "— задача (до неё: .dkpg/ORA) | PSD-EDIT |")
    lines.append("| RAW | демозаика LibRaw, экспозиция, ББ auto/as_shot, "
                 "света/тени, NR, резкость, виньетка, локальные маски, "
                 "sidecar; tethering — опция gphoto2 | RAW-1..9 |")
    lines.append("| Локальные алгоритмы ИИ | GrabCut-выделение, "
                 "маттинг, inpaint (Telea/NS), NL-means, Lanczos-"
                 "upscale, колоризация, патч-матчинг | AIM-1..7 |")
    lines.append("| Генеративные модели | ONNX-интерфейс + манифест "
                 "(SAM2 Apache-2.0, Real-ESRGAN BSD-3, SD — по выбору "
                 "пользователя); установка весов — явная | AIM-8 |")
    lines.append("| PDF/X | печатный PDF (вылеты, метки реза); "
                 "сертификация PDF/X — задача внешним ридером | OUT-5/6 |")
    lines.append("")
    lines.append("Миграция реестра v0.1.0: статусы пересчитаны из "
                 "реального набора тестов (см. R1-ОТЧЁТ; расхождение "
                 "«92 в отчёте против 91 в строках» v0.1.0 устранено "
                 "машинным счётом).")
    with open(DST, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("FEATURE_REGISTRY.md:", len(entries), "записей |", by_status)


if __name__ == "__main__":
    sys.exit(main())
