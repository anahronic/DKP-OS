# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Выводит упавшие тесты из JUnit XML как аннотации GitHub Actions.

Аннотации видны в интерфейсе и через публичный API проверок, даже без доступа к журналам задания.
Только стандартная библиотека. Использование: python tools/ci_annotate.py test-results.xml
"""
import sys
import xml.etree.ElementTree as ET


def _escape(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(path: str) -> int:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as e:
        print(f"::warning::cannot read {path}: {e}")
        return 0
    failing = 0
    for case in root.iter("testcase"):
        for kind in ("failure", "error"):
            el = case.find(kind)
            if el is None:
                continue
            failing += 1
            name = f"{case.get('classname')}::{case.get('name')}"
            text = ((el.get("message") or "") + "\n" + (el.text or "")).strip()
            print(f"::error title={_escape(kind + ': ' + name)}::{_escape(text[-1800:])}")
    print(f"{failing} failing test(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "test-results.xml"))
