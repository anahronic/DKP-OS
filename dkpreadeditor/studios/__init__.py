# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студии DKP OS — обработчики объектов (документы, PDF, LaTeX, книги, …).

``register_builtin(handlers)`` регистрирует встроенные обработчики DKPReadEditor. Обработчик PDF
вызывает студию PDF (``studios/pdf``, DKP-DEV-001.07, ``host.pdf``); остальные пока — тонкие адаптеры
к методам главного окна, их перенос в пакеты студий запланирован вместе со студиями Phase 2.

Соответствие форматов и вкладок (как в 1.4):
    latex                                   → LatexTab (редактор LaTeX)
    epub, fb2, fbz, mobi, cbz               → BookTab (читалка)
    docx, doc, odt, rtf, html, text, md     → TextDocTab (редактор документов и текста)
    source (исходный код, конфигурация)     → CodeTab (Code Studio, Phase 2)
    pdf, xps, изображения, svg, zip и всё нераспознанное → DocumentTab (PDF через MuPDF);
    нераспознанное, но похожее на текст, — текстовый редактор
"""
from ..core.handlers import Handler, HandlerRegistry

BOOK_FORMATS = ("epub", "fb2", "fbz", "mobi", "cbz")
TEXT_FORMATS = ("docx", "doc", "odt", "rtf", "html", "text", "markdown")
CODE_FORMATS = ("source",)
MUPDF_FORMATS = ("pdf", "xps", "png", "jpeg", "gif", "bmp", "tiff", "webp", "svg", "zip")


def register_builtin(handlers: HandlerRegistry):
    if handlers.get("latex.edit") is not None:
        return
    handlers.register(Handler("latex.edit", "Редактор LaTeX", ("latex",), lambda host, p, d: host.open_latex(p)))
    handlers.register(Handler("book.read", "Читалка книг", BOOK_FORMATS, lambda host, p, d: host.open_book(p)))
    handlers.register(Handler("code.edit", "Редактор кода", CODE_FORMATS, lambda host, p, d: host.code.open_file(p)))
    handlers.register(Handler("document.edit", "Редактор документов", TEXT_FORMATS,
                              lambda host, p, d: host.open_text(p)))
    handlers.register(Handler("pdf.view", "PDF (MuPDF)", MUPDF_FORMATS, lambda host, p, d: host.pdf.open_view(p),
                              fallback=True))
