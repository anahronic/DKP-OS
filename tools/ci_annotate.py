# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Выводит итог прогона и упавшие тесты из JUnit XML как аннотации GitHub Actions.

Аннотации видны в интерфейсе и через публичный API проверок, даже без доступа к журналам задания.
Итог (notice) перечисляет пропущенные тесты: так видно, что тесты, пропущенные на одной платформе
(«PLATFORM:», D-039), на другой выполнены. Только стандартная библиотека.
Использование: python tools/ci_annotate.py test-results.xml
"""
import os
import platform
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
    total = failing = xfailed = 0
    skipped = []
    for case in root.iter("testcase"):
        total += 1
        name = f"{case.get('classname')}::{case.get('name')}"
        for kind in ("failure", "error"):
            el = case.find(kind)
            if el is None:
                continue
            failing += 1
            text = ((el.get("message") or "") + "\n" + (el.text or "")).strip()
            print(f"::error title={_escape(kind + ': ' + name)}::{_escape(text[-1800:])}")
        sk = case.find("skipped")
        if sk is not None:
            if (sk.get("type") or "").endswith("xfail"):
                xfailed += 1
            else:
                skipped.append(f"{name}: {sk.get('message')}")
    system = os.environ.get("RUNNER_OS") or platform.system()
    summary = (f"{total} tests, {total - failing - xfailed - len(skipped)} passed, {failing} failing, "
               f"{xfailed} xfailed, {len(skipped)} skipped")
    detail = "\n".join(["skipped:", *skipped[:30]]) if skipped else "skipped: none"
    print(f"::notice title={_escape('Test summary (' + system + ')')}::{_escape(summary + chr(10) + detail)}")
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "test-results.xml"))
