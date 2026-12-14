# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.pdfx — печатный PDF (OUT).

PDF через Qt (``QtGui.QPdfWriter``): страница — размер холста при разрешении документа (``doc.dpi``) плюс
вылеты (bleed) со всех сторон; метки реза — только в полях вылета, у каждого угла обрезного формата, с
отступом от него. Изображение рисуется полосами по 256 строк (``render(area=…)``), а не одним полным
кадром. Это обычный PDF: соответствие PDF/X не заявляется (нет проверки валидатором PDF/X).

Изменения DKP OS: ``QPdfWriter`` — из ``QtGui`` (в ``QtPdf`` его нет); размер страницы считался в точках
печати на миллиметр вместо дюймов документа, метки реза заходили на изображение; ``/tmp`` в тестах.
"""
from __future__ import annotations

import os

BAND = 256


def page_geometry(doc, dpi: int, bleed_mm: float) -> dict:
    """Геометрия страницы в миллиметрах и в точках устройства (``dpi``)."""
    if dpi <= 0 or bleed_mm < 0:
        raise ValueError("dpi > 0, bleed_mm >= 0")
    doc_dpi = float(doc.dpi) if doc.dpi and doc.dpi > 0 else 96.0
    trim_w_mm = doc.width / doc_dpi * 25.4
    trim_h_mm = doc.height / doc_dpi * 25.4
    dev = dpi / 25.4                               # точек устройства на миллиметр
    return {"trim_w_mm": trim_w_mm, "trim_h_mm": trim_h_mm, "bleed_mm": bleed_mm,
            "page_w_mm": trim_w_mm + 2 * bleed_mm, "page_h_mm": trim_h_mm + 2 * bleed_mm,
            "bleed_dev": bleed_mm * dev, "trim_w_dev": trim_w_mm * dev, "trim_h_dev": trim_h_mm * dev,
            "scale": dpi / doc_dpi}


def export_print_pdf(doc, path: str, dpi: int = 300, bleed_mm: float = 3.0,
                     crop_marks: bool = True) -> dict:
    """Печатный PDF: одна страница — обрезной формат по ``doc.dpi`` и вылеты ``bleed_mm``; метки реза — в
    вылетах. Запись атомарная (``io/atomic``): при ошибке прежний файл не меняется."""
    from PySide6 import QtCore, QtGui

    from ..core.color import f32_to_u8
    from ..core.compositor import render
    from .atomic import write_atomic
    g = page_geometry(doc, dpi, bleed_mm)
    path = write_atomic(path, lambda tmp: _write_pdf(doc, tmp, dpi, g, crop_marks, QtCore, QtGui, f32_to_u8, render))
    return {"path": path, "pages": 1, "dpi": int(dpi), "bleed_mm": bleed_mm, "crop_marks": crop_marks,
            "page_mm": (round(g["page_w_mm"], 3), round(g["page_h_mm"], 3)),
            "pdfx": "обычный PDF; соответствие PDF/X не заявляется (нет проверки валидатором PDF/X)",
            "size": os.path.getsize(path)}


def _write_pdf(doc, tmp, dpi, g, crop_marks, QtCore, QtGui, f32_to_u8, render):
    writer = QtGui.QPdfWriter(tmp)
    writer.setResolution(int(dpi))
    writer.setCreator("DKP Graphics Studio")
    writer.setPageLayout(QtGui.QPageLayout(
        QtGui.QPageSize(QtCore.QSizeF(g["page_w_mm"], g["page_h_mm"]), QtGui.QPageSize.Unit.Millimeter),
        QtGui.QPageLayout.Orientation.Portrait, QtCore.QMarginsF(0, 0, 0, 0), QtGui.QPageLayout.Unit.Millimeter))
    painter = QtGui.QPainter()
    if not painter.begin(writer):
        raise RuntimeError("не удалось открыть PDF для записи")
    try:
        b, s = g["bleed_dev"], g["scale"]
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
        for y0 in range(0, doc.height, BAND):
            h = min(BAND, doc.height - y0)
            band = f32_to_u8(render(doc, area=(0, y0, doc.width, h)))
            qimg = QtGui.QImage(band.tobytes(), doc.width, h, 4 * doc.width,
                                QtGui.QImage.Format.Format_RGBA8888)
            painter.drawImage(QtCore.QRectF(b, b + y0 * s, doc.width * s, h * s), qimg)
        if crop_marks and b > 0:
            pen = QtGui.QPen(QtGui.QColor(0, 0, 0))
            pen.setWidthF(max(1.0, dpi / 300.0))
            painter.setPen(pen)
            gap = b * 0.25                            # отступ метки от обрезного края
            x_edges = (b, b + g["trim_w_dev"])
            y_edges = (b, b + g["trim_h_dev"])
            for x in x_edges:
                for y in y_edges:
                    out_x = -1 if x == b else 1      # наружу от обрезного формата
                    out_y = -1 if y == b else 1
                    # вертикальная метка — над/под углом, горизонтальная — слева/справа, только в вылетах
                    painter.drawLine(QtCore.QLineF(x, y + out_y * gap, x, y + out_y * b))
                    painter.drawLine(QtCore.QLineF(x + out_x * gap, y, x + out_x * b, y))
    finally:
        painter.end()
    del writer


def verify_pdf(path: str) -> dict:
    """Базовая структурная проверка байтов PDF (заголовок, конец файла). Независимая проверка содержимого
    (число и размер страниц) — в тестах через PyMuPDF."""
    with open(path, "rb") as f:
        head = f.read(1024)
        f.seek(max(0, os.path.getsize(path) - 1024))
        tail = f.read(1024)
    return {"valid_header": head.startswith(b"%PDF-"), "valid_eof": b"%%EOF" in tail}
