# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Фасад PDF/MuPDF-движка (ADR-0007, DKP-DEV-001.14).

**Единственное место импорта PyMuPDF в приложении.** Остальные модули получают движок отсюда
(``from .pdfengine import fitz``) или через вспомогательные функции. Замена или обновление движка
затрагивает этот модуль и студии из ``MUPDF_STUDIOS``.

Объекты MuPDF (документ, страница, аннотация) используются напрямую только в студиях, построенных на
MuPDF. Это сознательная граница, её проверяет ``tests/core/test_pdfengine.py``:
новый модуль не может начать работать с MuPDF, не попав в этот список.
"""
import pymupdf as fitz

NAME = "PyMuPDF (MuPDF)"
VERSION = fitz.VersionBind
LICENSE = "AGPL-3.0 или коммерческая лицензия Artifex"

# модули-студии (путь внутри пакета dkpreadeditor), которым разрешено работать с объектами MuPDF напрямую
MUPDF_STUDIOS = {
    "doctab": "PDF: вкладка, страницы, сохранение",
    "canvas": "PDF: холст, аннотации, формы",
    "dialogs": "PDF: свойства аннотаций, права защиты",
    "digsig": "PDF: внешний вид цифровой подписи",
    "studios.pdf.files": "студия PDF: открытие, конвертация, копии, печать (DKP-DEV-001.07)",
    "studios.pdf.pages": "студия PDF: страницы, объединение, разделение",
    "studios.pdf.signing": "студия PDF: цифровая подпись",
    "studios.pdf.export": "студия PDF: экспорт",
    "booktab": "читалка книг: перекомпоновка, главы, поиск (MuPDF)",
    "bookio": "MOBI/AZW3/PRC/PDB через MuPDF",
    "latextab": "предпросмотр PDF скомпилированного LaTeX",
}


def info() -> dict:
    return {"name": NAME, "version": VERSION, "license": LICENSE}


def open_document(path=None, *, data: bytes | None = None, filetype: str | None = None):
    """Открыть документ из файла или байтов (``filetype`` — "pdf", "fb2", "mobi"…)."""
    if data is not None:
        return fitz.open(filetype or "pdf", data) if filetype in (None, "pdf") else \
            fitz.open(stream=data, filetype=filetype)
    return fitz.open(path)


def render_rgb(page, scale: float, dpr: float = 1.0):
    """Растеризация страницы: (samples, width, height, stride) в RGB888 — для QImage."""
    pix = page.get_pixmap(matrix=fitz.Matrix(scale * dpr, scale * dpr), alpha=False)
    return pix.samples, pix.width, pix.height, pix.stride
