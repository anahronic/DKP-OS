# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Классификация лицензий поставок по метаданным (общая для ``tools/license_check.py`` и менеджера зависимостей).

Совместимость оценивается относительно AGPL-3.0-or-later при связывании. Неизвестная лицензия — не
«совместима»: её нужно проверить вручную и внести в ``docs/LICENSE_MATRIX.md``. Модуль не импортирует Qt.
"""
from __future__ import annotations

import re

COMPATIBLE = ("MIT", "BSD", "APACHE", "PSF", "PYTHON SOFTWARE FOUNDATION", "MPL-2.0", "MOZILLA PUBLIC LICENSE 2.0",
              "LGPL", "LESSER GENERAL PUBLIC", "GPL-3.0", "AGPL", "AFFERO", "ISC", "TCL", "HPND", "UNLICENSE",
              "ZLIB", "0BSD", "CC0")
INCOMPATIBLE = ("EPL", "ECLIPSE", "CDDL", "SSPL", "BUSL", "PROPRIETARY", "GPL-2.0-ONLY")


def norm(name: str) -> str:
    """Нормализованное имя поставки (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def license_text(meta) -> str:
    """Лицензия из метаданных поставки: ``License-Expression``, ``License`` (если не полный текст), классификаторы.
    ``meta`` — объект с ``get``/``get_all`` (email.message) или словарь отчёта pip."""
    if isinstance(meta, dict):
        parts = [meta.get("license_expression") or ""]
        lic = (meta.get("license") or "").strip()
        classifiers = meta.get("classifier") or []
    else:
        parts = [meta.get("License-Expression") or ""]
        lic = (meta.get("License") or "").strip()
        classifiers = meta.get_all("Classifier") or []
    if lic and len(lic) < 200:                 # некоторые пакеты кладут сюда полный текст
        parts.append(lic)
    parts += [c.split("::")[-1].strip() for c in classifiers if c.startswith("License ::")]
    return " | ".join(p for p in parts if p)


def classify(lic: str) -> str:
    """``compatible``, ``incompatible`` или ``unknown``."""
    up = lic.upper()
    if not up.strip():
        return "unknown"
    if any(t in up for t in INCOMPATIBLE) and not any(t in up for t in ("LGPL", "OR GPL-3.0", "GPL-3.0-ONLY")):
        return "incompatible"
    return "compatible" if any(t in up for t in COMPATIBLE) else "unknown"
