# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Генерация документов из реестров кода.

* docs/FORMAT_REGISTRY.md — реестр форматов (core/formats.py)
* docs/COMMANDS.md       — реестр команд (команды регистрирует главное окно; запускается offscreen
                           с временным профилем, настройки пользователя не затрагиваются)

    python tools/gen_docs.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from dkpreadeditor.core.formats import REGISTRY as FORMATS
    out = ROOT / "docs" / "FORMAT_REGISTRY.md"
    out.write_text(FORMATS.render_markdown(), encoding="utf-8", newline="\n")
    print("записано:", out.relative_to(ROOT))

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    profile = tempfile.mkdtemp(prefix="dkp-gen-docs-")
    os.environ["DKP_PROFILE_DIR"] = profile
    import atexit
    import shutil
    atexit.register(shutil.rmtree, profile, True)   # временный профиль не остаётся после генерации
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from dkpreadeditor.core.commands import REGISTRY as COMMANDS
    from dkpreadeditor.mainwindow import MainWindow
    MainWindow()
    out = ROOT / "docs" / "COMMANDS.md"
    out.write_text(COMMANDS.render_markdown(), encoding="utf-8", newline="\n")
    print("записано:", out.relative_to(ROOT))
    del app


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
