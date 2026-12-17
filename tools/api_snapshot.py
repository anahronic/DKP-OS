# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Снимок публичных сигнатур контрактов ядра (контракт 17, CT-API-003).

    python tools/api_snapshot.py           сравнить код со снимком (код возврата 1 — расхождение)
    python tools/api_snapshot.py --write   обновить снимок

``--write`` отказывается обновлять снимок, если сигнатуры контракта изменились, а его версия в
``core/api.py`` (``CONTRACTS``) — нет: изменение контракта сопровождается новой версией (MINOR —
обратно совместимое добавление, MAJOR — остальное) и записью в журнале совместимости
``docs/architecture/integration/CONTRACT_COMPATIBILITY_LOG.md``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "tests" / "contracts" / "api_snapshot.json"


def current() -> dict:
    sys.path.insert(0, str(ROOT))
    from dkpreadeditor.core.api import signature_snapshot
    return signature_snapshot()


def diff(old: dict, new: dict) -> list[str]:
    """Расхождения: [строка]; ``!`` — сигнатуры изменились без новой версии."""
    out = []
    for name in sorted(set(old) | set(new)):
        o, n = old.get(name), new.get(name)
        if o is None or n is None:
            out.append(f"  {name}: контракт {'добавлен' if o is None else 'удалён'}")
            continue
        if o["signatures"] != n["signatures"]:
            changed = sorted(k for k in set(o["signatures"]) | set(n["signatures"])
                             if o["signatures"].get(k) != n["signatures"].get(k))
            mark = "!" if o["version"] == n["version"] else " "
            out.append(f"{mark} {name} {o['version']} -> {n['version']}: {', '.join(changed)}")
        elif o["version"] != n["version"]:
            out.append(f"  {name}: версия {o['version']} -> {n['version']} без изменения сигнатур")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    new = current()
    old = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else {}
    changes = diff(old, new)
    for line in changes:
        print(line)
    if args.write:
        if any(line.startswith("!") for line in changes):
            print("Отказ: сигнатуры изменились без новой версии контракта (core/api.py, CONTRACTS).")
            return 1
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps(new, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8",
                            newline="\n")
        print(f"Снимок записан: {SNAPSHOT.relative_to(ROOT)}")
        return 0
    return 1 if changes else 0


if __name__ == "__main__":
    raise SystemExit(main())
