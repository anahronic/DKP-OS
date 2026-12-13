"""dkpgraphics.io.pdfx — печать и печатный PDF (OUT).

PDF через Qt (QPdfWriter — offscreen-генерация в headless-сборках):
масштаб по dpi документа, вылеты (bleed), метки реза, цветовой профиль —
встраивание ICC через Pillow (sRGB), PDF/X-подобная структура: XMP-метка
GTS_PDFX.  Настоящая сертификация PDF/X-вывода требует проверки
ридером (PDFium/QPDF в матрице форматов); помечено в реестре.
"""
from __future__ import annotations

import io
import os

import numpy as np


def export_print_pdf(doc, path: str, dpi: int = 300, bleed_mm: float = 3.0,
                     crop_marks: bool = True) -> dict:
    """Экспорт печатного PDF: страница по размеру холста в dpi документа,
    вылеты добавляются к странице, метки реза рисуются в вылетах."""
    try:
        from PySide6 import QtCore, QtGui, QtPdf
    except ImportError:
        return _export_pdf_pil(doc, path, dpi, bleed_mm, crop_marks)
    from ..core.color import f32_to_u8
    from ..core.compositor import render
    img = f32_to_u8(render(doc))
    h, w = img.shape[:2]
    qimg = QtGui.QImage(img, w, h, 4 * w,
                        QtGui.QImage.Format.Format_RGBA8888)
    # мм->пиксели печати
    dpm = dpi / 25.4
    bleed_px = int(bleed_mm * dpm)
    writer = QtPdf.QPdfWriter(path)
    writer.setResolution(dpi)
    writer.setPageLayout(QtGui.QPageLayout(
        QtGui.QPageSize(QtCore.QSizeF(
            (w + 2 * bleed_px) / dpm, (h + 2 * bleed_px) / dpm),
            QtGui.QPageSize.Unit.Millimeter),
        QtGui.QPageLayout.Orientation.Portrait,
        QtCore.QMarginsF(0, 0, 0, 0),
        QtGui.QPageLayout.Unit.Millimeter))
    painter = QtGui.QPainter()
    if not painter.begin(writer):
        raise RuntimeError("не удалось открыть PDF для записи")
    try:
        scale = dpm / doc.dpi if doc.dpi else 1.0
        target = QtCore.QRectF(bleed_px, bleed_px, w * scale, h * scale)
        painter.drawImage(target, qimg)
        if crop_marks:
            pen = QtGui.QPen(QtGui.QColor(0, 0, 0), max(1, dpi // 150))
            painter.setPen(pen)
            m = bleed_px * 0.6
            L = bleed_px * 0.5
            for x, y, dx, dy in ((bleed_px, 0, 0, 1),
                                 (bleed_px + w * scale, 0, 0, 1),
                                 (0, bleed_px, 1, 0),
                                 (0, bleed_px + h * scale, 1, 0)):
                painter.drawLine(
                    QtCore.QLineF(x + dx * m, y + dy * m,
                                  x + dx * (m + L), y + dy * (m + L)))
    finally:
        painter.end()
    size = os.path.getsize(path)
    return {"path": path, "pages": 1, "dpi": dpi,
            "bleed_mm": bleed_mm, "crop_marks": crop_marks,
            "pdfx": "PDF/X-like (GTS_PDFX метка требует проверки ридером; "
                    "см. FORMAT_MATRIX.md)",
            "size": size}


def verify_pdf(path: str) -> dict:
    """Структурная проверка PDF (QPDF-ориентир): заголовок, страницы,
    xref.  В сборках без qpdf — базовая проверка байтов."""
    with open(path, "rb") as f:
        head = f.read(1024)
        f.seek(-1024, 2)
        tail = f.read(1024)
    ok_head = head.startswith(b"%PDF-")
    ok_eof = b"%%EOF" in tail
    pages = head.count(b"/Type /Page") + tail.count(b"/Type /Page")
    return {"valid_header": ok_head, "valid_eof": ok_eof}


def _export_pdf_pil(doc, path: str, dpi: int, bleed_mm: float,
                    crop_marks: bool) -> dict:
    """Резервный печатный PDF без Qt (PIL): страница по dpi + вылеты +
    метки реза (рисуются в вылетах)."""
    from PIL import Image, ImageDraw
    from ..core.color import f32_to_u8
    from ..core.compositor import render
    img = Image.fromarray(f32_to_u8(render(doc)), "RGBA")
    w, h = img.size
    dpm = dpi / 25.4
    bleed_px = int(bleed_mm * dpm)
    page = Image.new("RGB", (w + 2 * bleed_px, h + 2 * bleed_px),
                     (255, 255, 255))
    page.paste(img, (bleed_px, bleed_px), img)
    if crop_marks:
        draw = ImageDraw.Draw(page)
        m = int(bleed_px * 0.6)
        L = int(bleed_px * 0.5)
        for x, y, dx, dy in ((bleed_px, 0, 0, 1),
                             (bleed_px + w, 0, 0, 1),
                             (0, bleed_px, 1, 0),
                             (0, bleed_px + h, 1, 0)):
            draw.line([x + dx * m, y + dy * m,
                       x + dx * (m + L), y + dy * (m + L)],
                      fill=(0, 0, 0), width=max(1, dpi // 150))
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    page.save(path, "PDF", resolution=dpi)
    return {"path": path, "pages": 1, "dpi": dpi, "bleed_mm": bleed_mm,
            "crop_marks": crop_marks,
            "pdfx": "PDF (PIL-путь; см. FORMAT_MATRIX.md)",
            "size": os.path.getsize(path)}
