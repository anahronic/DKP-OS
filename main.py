# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Запуск DKPReadEditor: python main.py [файл ...]"""
import os
import sys

from PySide6.QtCore import Qt, QTranslator, QLibraryInfo, QLocale
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont
from PySide6.QtWidgets import QApplication

from dkpreadeditor.mainwindow import MainWindow
from dkpreadeditor.utils import APP_NAME, settings
from dkpreadeditor import theme, i18n


QT_LOCALES = {"ru": "ru_RU", "he": "he_IL"}
ICON_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "DKPReadEditor.ico")  # tools/make_icon.py


def app_icon():
    if os.path.exists(ICON_FILE):
        icon = QIcon(ICON_FILE)
        if not icon.isNull():
            return icon
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#c62828"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 12, 12)
    p.setPen(QColor("white"))
    p.setFont(QFont("Segoe UI", 15, QFont.Bold))
    p.drawText(pm.rect(), Qt.AlignCenter, "DKP")
    p.end()
    return QIcon(pm)


def main():
    from dkpreadeditor.core.platform import set_app_user_model_id
    set_app_user_model_id("DKPReadEditor.App")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    lang = i18n.language()
    if lang in QT_LOCALES:  # стандартные диалоги Qt на языке интерфейса
        qt_tr = QTranslator(app)
        if qt_tr.load(QLocale(QT_LOCALES[lang]), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app.installTranslator(qt_tr)
    if i18n.is_rtl(lang):  # иврит и другие языки письма справа налево (DKP-DEV-001.11)
        app.setLayoutDirection(Qt.RightToLeft)
    theme.apply_theme(app)
    theme.apply_font(app)
    app.setWindowIcon(app_icon())
    w = MainWindow()
    w.show()
    files = [a for a in sys.argv[1:] if os.path.exists(a)]
    if files:
        w.open_files(files)
    code = app.exec()
    from dkpreadeditor.shell.host import shutdown_core_services
    shutdown_core_services(timeout=5)  # фоновые задачи и их процессы — до разрушения Qt (KL-035)
    sys.exit(code)


if __name__ == "__main__":
    main()
