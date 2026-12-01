# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.07): операции над PDF-документами вне главного окна.

Главное окно создаёт ``PdfStudio(window)`` как ``window.pdf`` и связывает команды и меню с её
методами. Студия пользуется только сервисами оболочки (вкладки, недавние файлы, строка состояния,
история) и работает с объектами MuPDF через фасад ``pdfengine`` (ADR-0007).

Модули: files (открытие, сохранение, копии, свойства, печать), pages (страницы), signing (цифровая
подпись), annotations (комментарии), export (экспорт), toolbars (контекстные панели).
"""
from .annotations import PdfAnnotations
from .export import PdfExport
from .files import PdfFiles
from .pages import PdfPages
from .signing import PdfSigning
from .toolbars import PdfToolbars


class PdfStudio(PdfFiles, PdfPages, PdfSigning, PdfAnnotations, PdfExport, PdfToolbars):
    """Операции студии PDF для главного окна ``win``."""

    def __init__(self, win):
        self.win = win

    @property
    def cur(self):
        """Текущая PDF-вкладка или None."""
        return self.win.cur
