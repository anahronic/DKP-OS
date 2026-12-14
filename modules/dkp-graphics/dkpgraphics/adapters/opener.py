# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.adapters.opener — открытие файлов через изолированный разбор (S-30 C2/C4, GS-07, GS-08).

* ``.dkpg`` версии 4 — строгий разборщик формата в процессе (json + тайлы NPY без pickle, без сторонних
  декодеров);
* остальное (PNG, JPEG, TIFF, WebP, BMP, GIF, TGA, PSD, ORA, SVG, ``.dkpg`` v1–v3) — копия файла в каталог данных
  модуля, разбор ``io/decode_worker`` в песочнице DKP OS уровня ``isolated`` (порт ``HostServices.sandbox``),
  результат — проект v4, который снова проверяется строгим разборщиком;
* нет изоляции (песочница не выдана или уровень недоступен) — открытие недоверенного формата **отклоняется**
  с объяснением; понижения уровня нет.
"""
from __future__ import annotations

import json
import os
import shutil
import uuid
import zipfile
from typing import Optional

MODULE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DECODE_TIMEOUT_S = 180.0
BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); "
        "from dkpgraphics.io.decode_worker import main; sys.exit(main(sys.argv[2:]))")


class OpenUnavailable(RuntimeError):
    """Безопасное открытие невозможно (нет изоляции) — объяснение для пользователя."""


class OpenFailed(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def is_native_v4(path: str) -> bool:
    """Файл — проект .dkpg версии 4 (по манифесту; читается только каталог ZIP и manifest.json)."""
    if not path.lower().endswith(".dkpg"):
        return False
    try:
        from ..io.native import _Archive, _read_manifest
        with zipfile.ZipFile(path) as z:
            m = _read_manifest(_Archive(z))
        return m.get("version") == 4
    except Exception:
        return False


class IsolatedOpener:
    def __init__(self, sandbox=None, work_root: Optional[str] = None, allow_in_process: bool = False):
        self.sandbox = sandbox
        self.work_root = work_root
        self.allow_in_process = allow_in_process      # только автономный запуск разработчика
        self.last_report: dict = {}

    def open(self, path: str):
        """-> (Document, предупреждения)."""
        from ..io.native import load_document
        path = os.path.abspath(path)
        if is_native_v4(path):
            doc, _hist, warnings = load_document(path, with_history=True)
            return doc, list(warnings)
        if self.sandbox is None:
            if self.allow_in_process:
                from ..io.decode_worker import decode
                doc, report = decode(path)
                self.last_report = report
                return doc, ["разбор без изоляции (автономный запуск разработчика)"] + report.get("warnings", [])
            raise OpenUnavailable("для открытия этого формата нужна изолированная среда DKP OS "
                                  "(подсистеме не выдано право «sandbox.run:isolated»)")
        return self._isolated(path)

    def _isolated(self, path: str):
        from dkpreadeditor.core import sandbox as S   # хост DKP OS: порт песочницы и описание профиля
        from ..io.decode_worker import MAX_INPUT_BYTES
        from ..io.native import load_document
        if os.path.getsize(path) > MAX_INPUT_BYTES:
            raise OpenFailed("too_large", f"файл больше {MAX_INPUT_BYTES // 1024 ** 3} ГиБ")
        if not self.work_root:
            raise OpenUnavailable("нет каталога данных подсистемы для временной копии")
        job = os.path.join(self.work_root, "import", uuid.uuid4().hex)
        src_dir, out_dir = os.path.join(job, "in"), os.path.join(job, "result")
        os.makedirs(src_dir)
        os.makedirs(out_dir)
        try:
            ext = os.path.splitext(path)[1].lower()
            local = os.path.join(src_dir, "input" + ext)
            shutil.copyfile(path, local)               # копия по действию пользователя (выбор файла)
            profile = S.Profile("graphics-decode", S.ISOLATED,
                                S.Limits(wall_seconds=DECODE_TIMEOUT_S, memory_mb=4096, processes=16,
                                         output_bytes=1_000_000),
                                runtime=S.python_runtime() + (MODULE_ROOT,),
                                inputs=((local, "input" + ext),))
            argv = [S.python_executable(), "-I", "-c", BOOT, MODULE_ROOT, "input" + ext, "out"]
            res = self.sandbox.run(profile, argv, title=f"Graphics Studio: разбор {os.path.basename(path)}",
                                   outputs=("out/result.dkpg", "out/report.json"), output_dest=out_dir)
            if res.status == "refused":
                raise OpenUnavailable(f"изолированная среда недоступна: {res.reason}")
            msg = {}
            for line in reversed((res.stdout or "").strip().splitlines()):
                try:
                    msg = json.loads(line)
                    break
                except ValueError:
                    continue
            if not res.ok:
                raise OpenFailed(msg.get("error", res.status), msg.get("message") or res.reason or
                                 (res.stderr or "")[-400:] or "разбор не выполнен")
            result = os.path.join(out_dir, "out", "result.dkpg")
            doc, _hist, warnings = load_document(result, with_history=True)   # строгая проверка результата
            try:
                with open(os.path.join(out_dir, "out", "report.json"), encoding="utf-8") as f:
                    self.last_report = json.load(f)
            except (OSError, ValueError):
                self.last_report = {}
            warnings = list(warnings) + [str(w)[:300] for w in self.last_report.get("warnings", [])][:50]
            doc.saved_path = None
            doc.dirty = False
            return doc, warnings
        finally:
            shutil.rmtree(job, ignore_errors=True)
