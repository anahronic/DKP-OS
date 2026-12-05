#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сборка DKP-ACE_IMPLEMENTATION_v0.2.0.zip (ACE-R17).

1. MANIFEST.sha256 — хеши всех файлов поставки БЕЗ самоссылки (R17);
2. архив: полный исходный код, GUI, Engine, API, CLI, ресурсы, тесты,
   документация, результаты фактических экспериментов, инструкции
   интегратору; БЕЗ: __pycache__, весов моделей, секретов, личных логов,
   core-дампов, .bench_profile;
3. отдельно: ARCHIVE_SHA256.txt (хеш архива) рядом с zip.
"""
from __future__ import annotations

import hashlib
import os
import zipfile

PROJECT = "/home/z/my-project/dkp_ace"
OUT_ZIP = ("/home/z/my-project/download/"
           "DKP-ACE_IMPLEMENTATION_v0.2.0.zip")
OUT_HASH = ("/home/z/my-project/download/"
            "DKP-ACE_IMPLEMENTATION_v0.2.0.sha256.txt")
MANIFEST = os.path.join(PROJECT, "MANIFEST.sha256")

EXCLUDE_DIRS = {"__pycache__", ".pytest_cache", ".bench_profile",
                ".git", ".venv", "build", "dist", ".tmp"}
EXCLUDE_FILES = {".coverage", "MANIFEST.sha256", "core"}
EXCLUDE_SUFFIX = (".pyc", ".pyo", ".gguf", ".sqlite", ".sqlite-wal",
                 ".sqlite-shm", ".tmp", ".log.tmp")


def iter_files() -> list[str]:
    files = []
    for root, dirs, names in os.walk(PROJECT):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for name in names:
            if name in EXCLUDE_FILES or name.endswith(EXCLUDE_SUFFIX):
                continue
            if name.startswith("ace-backup-"):
                continue
            files.append(os.path.join(root, name))
    return sorted(files)


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest() -> int:
    lines = []
    for path in iter_files():
        rel = "./" + os.path.relpath(path, PROJECT)
        lines.append(f"{sha256(path)}  {rel}\n")
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    return len(lines)


def build_zip() -> int:
    files = iter_files() + [MANIFEST]
    with zipfile.ZipFile(OUT_ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            zf.write(path, os.path.relpath(path, PROJECT))
    return len(files)


def main() -> None:
    count = build_manifest()
    print(f"MANIFEST.sha256: {count} файлов (без самоссылки)")
    entries = build_zip()
    archive_hash = sha256(OUT_ZIP)
    with open(OUT_HASH, "w", encoding="utf-8") as fh:
        fh.write(f"{archive_hash}  DKP-ACE_IMPLEMENTATION_v0.2.0.zip\n")
    print(f"{OUT_ZIP}: {entries} файлов, {os.path.getsize(OUT_ZIP)} байт")
    print(f"хеш архива: {archive_hash}")


if __name__ == "__main__":
    main()
