# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Снимки интерфейса для визуальной (ручной) проверки (DKP-DEV-001.15, TEST_PLAN «Ручная проверка»).

Программа запускается без экрана (offscreen Qt) в изолированном профиле, открывает синтетические
документы и сохраняет снимки окна в PNG. Снимки смотрит человек или агент: окно, тема, панели
студий, текст на разных языках, RTL. Это не заменяет проверку на настоящем экране (печать, чтение
вслух, перетаскивание, ярлык) — те пункты чек-листа выполняет человек.

    python tools/ui_snapshots.py ПАПКА [--lang ru|en|he]
"""
import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Снимки интерфейса DKPReadEditor (offscreen)")
    ap.add_argument("out")
    ap.add_argument("--lang", default="ru", choices=["ru", "en", "he"])
    a = ap.parse_args(argv)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    profile = tempfile.mkdtemp(prefix="dkp-ui-profile-")
    docs = Path(tempfile.mkdtemp(prefix="dkp-ui-docs-"))
    os.environ["DKP_PROFILE_DIR"] = profile
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.platform == "win32":
        os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox
    app = QApplication([])
    from dkpreadeditor import profile as dkp_profile
    dkp_profile.qsettings().setValue("ui/language", a.lang)
    from dkpreadeditor import i18n, theme
    if i18n.is_rtl(a.lang):
        app.setLayoutDirection(Qt.RightToLeft)
    app.setStyle("Fusion")
    theme.apply_theme(app)
    theme.apply_font(app)
    for name in ("critical", "warning"):
        setattr(QMessageBox, name, staticmethod(lambda *x, n=name, **k: print(f"[{n}]", x[2] if len(x) > 2 else x)))
    QMessageBox.question = staticmethod(lambda *x, **k: QMessageBox.Discard)

    import protocol_samples as P
    import samples as S
    from dkpreadeditor.mainwindow import MainWindow
    from dkpreadeditor.utils import license_notice_html, APP_NAME, APP_VERSION

    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    shots = []

    def shot(name):
        app.processEvents()
        path = out / f"{a.lang}-{len(shots) + 1:02d}-{name}.png"
        w.grab().save(str(path))
        shots.append(path.name)

    shot("start")
    w.open_path(S.make_pdf(str(docs / "document.pdf"), pages=3))
    shot("pdf-studio-toolbars")
    w.open_path(P.make_docx(docs / "protocol.docx"))
    shot("docx-protocol-hebrew-rtl")
    w.open_path(P.make_md(docs / "DKP-0-TIME-999.md"))
    shot("markdown-protocol")
    w.open_path(P.make_tex(docs / "protocol.tex"))
    shot("latex-protocol")
    w.open_path(S.make(docs, ".epub"))
    shot("book-reader")
    w.show_command_palette()
    app.processEvents()
    for top in app.topLevelWidgets():  # палитра — отдельное всплывающее окно
        if top is not w and top.isVisible():
            path = out / f"{a.lang}-{len(shots) + 1:02d}-command-palette.png"
            top.grab().save(str(path))
            shots.append(path.name)
            top.close()
    box = QMessageBox(QMessageBox.Information, APP_NAME, f"<h3>{APP_NAME} {APP_VERSION}</h3>" + license_notice_html(),
                      parent=w)
    box.show()
    app.processEvents()
    path = out / f"{a.lang}-{len(shots) + 1:02d}-about-license.png"
    box.grab().save(str(path))
    shots.append(path.name)
    box.close()
    for i in reversed(range(w.tabs.count())):
        tab = w.tabs.widget(i)
        ed = getattr(tab, "editor", None)
        if ed is not None:
            ed.document().setModified(False)
        w.close_tab(i)
    w.close()
    shutil.rmtree(profile, ignore_errors=True)
    shutil.rmtree(docs, ignore_errors=True)
    print("\n".join(shots))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
