# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Зависимости DKP OS из командной строки (S-26): та же логика, что в окне «Зависимости».

    python tools/deps.py status                 состояние всех групп
    python tools/deps.py plan GROUP             что будет загружено: пакеты, размер, лицензии, конфликты со Stable
    python tools/deps.py install GROUP [--yes]  установка (группы с согласием — только с --yes); при сбое — откат

Целевое окружение — интерпретатор, которым запущен скрипт (обычно ``.venv``).
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dkpreadeditor.core.api import ContractError  # noqa: E402
from dkpreadeditor.core.deps import DependencyManager, human_size  # noqa: E402

sys.path.pop(0)


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("plan")
    p.add_argument("group")
    i = sub.add_parser("install")
    i.add_argument("group")
    i.add_argument("--yes", action="store_true", help="согласие на загрузку крупной группы")
    a = ap.parse_args(argv)
    m = DependencyManager(ROOT)
    if a.cmd == "status":
        for g in m.groups():
            st = m.status(g.id)
            mark = "установлено" if st["satisfied"] else "не хватает: " + ", ".join(st["missing"])
            print(f"{g.id:14} {'обязательная' if g.required else 'необязательная':15} {mark}")
        return 0 if not m.missing_required() else 1
    if a.cmd == "plan":
        plan = m.plan(a.group)
        for it in plan["install"]:
            print(f"{it['name']} {it['version']}  {human_size(it['size'])}  {it['license'] or '?'}  [{it['license_class']}]")
        print("итого:", human_size(plan["total_size"]), "(размер части файлов неизвестен)" if plan["unknown_sizes"] else "")
        for c in plan["conflicts"] + plan.get("incompatible", []):
            print("ОТКАЗ:", c)
        if plan["error"]:
            print("ОШИБКА:", plan["error"])
        return 0 if plan["ok"] else 1
    try:
        res = m.install(a.group, consent=a.yes)
    except ContractError as e:
        print("ОТКАЗ:", e.message or e.code)
        return 1
    print(json.dumps({k: res[k] for k in ("ok", "rolled_back")} | {"error": res.get("error", "")}, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
