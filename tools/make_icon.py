# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Иконка DKPReadEditor: чёрный лист документа с золотым загнутым уголком (золото на чёрном —
тема Dikenocracy в программе), на листе — знак Dikenocracy Δ, фиолетовый, как на dikenocracy.com;
над знаком — строки текста.

Запуск: .venv\\Scripts\\python.exe tools\\make_icon.py  →  DKPReadEditor.ico (16…256 px) в корне проекта.
Каждый размер рисуется отдельно: в мелких значках строк меньше, линии толще.
"""
import os
import struct
import sys

from PySide6.QtCore import Qt, QPointF, QRectF, QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPainterPath, QPolygonF, QColor, QPen

BG = QColor("#0a0a0c")
EDGE = QColor("#4a3a66")
DELTA = QColor("#b06bff")
TEXT = QColor("#e9e2f7")
GOLD = QColor("#D4AF37")
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _inset(tri, t):
    """Треугольник, вписанный в tri на расстоянии t от каждой стороны (через центр вписанной окружности)."""
    (ax, ay), (bx, by), (cx, cy) = tri
    a = ((bx - cx) ** 2 + (by - cy) ** 2) ** 0.5
    b = ((ax - cx) ** 2 + (ay - cy) ** 2) ** 0.5
    c = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
    p = a + b + c
    ix, iy = (a * ax + b * bx + c * cx) / p, (a * ay + b * by + c * cy) / p
    s = p / 2
    area = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2
    k = (area / s - t) / (area / s)
    return [(ix + (x - ix) * k, iy + (y - iy) * k) for x, y in tri]


def _sheet(x0, y0, x1, y1, fold, r):
    """Контур листа со срезанным правым верхним углом (скруглены остальные углы)."""
    path = QPainterPath()
    path.moveTo(x0 + r, y0)
    path.lineTo(x1 - fold, y0)
    path.lineTo(x1, y0 + fold)
    path.lineTo(x1, y1 - r)
    path.quadTo(x1, y1, x1 - r, y1)
    path.lineTo(x0 + r, y1)
    path.quadTo(x0, y1, x0, y1 - r)
    path.lineTo(x0, y0 + r)
    path.quadTo(x0, y0, x0 + r, y0)
    path.closeSubpath()
    return path


def draw(size):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 256, size / 256)
    small = size <= 24
    # лист: в мелких значках — почти на весь квадрат
    x0, y0, x1, y1 = (22, 6, 234, 250) if small else (30, 8, 226, 248)
    fold = 64 if small else 58
    edge = 16 if size <= 20 else 12 if small else 6 if size <= 48 else 4
    p.setPen(QPen(EDGE, edge, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(BG)
    p.drawPath(_sheet(x0, y0, x1, y1, fold, 26))
    # загнутый уголок — золотой
    p.setPen(Qt.NoPen)
    p.setBrush(GOLD)
    corner = QPainterPath()
    corner.moveTo(x1 - fold, y0)
    corner.lineTo(x1, y0 + fold)
    corner.lineTo(x1 - fold + 10, y0 + fold)
    corner.quadTo(x1 - fold, y0 + fold, x1 - fold, y0 + fold - 10)
    corner.closeSubpath()
    p.drawPath(corner)
    # строки текста над знаком (в мелких значках не помещаются)
    if not small:
        lw = 14 if size <= 48 else 11
        p.setBrush(TEXT)
        for y, x_end in ((44, x1 - fold - 26), (76, 178 if size <= 48 else 192)):
            p.drawRoundedRect(QRectF(x0 + 30, y - lw / 2, x_end - x0 - 30, lw), lw / 2, lw / 2)
    # знак Δ: внешний треугольник минус внутренний
    if small:
        outer = [(128, 92), (44, 236), (212, 236)]
    else:
        outer = [(128, 104), (52, 230), (204, 230)]
    t = 36 if size <= 20 else 30 if small else 24 if size <= 48 else 21
    inner = _inset(outer, t)
    path = QPainterPath()
    path.addPolygon(QPolygonF([QPointF(x, y) for x, y in outer]))
    path.closeSubpath()
    hole = QPainterPath()
    hole.addPolygon(QPolygonF([QPointF(x, y) for x, y in inner]))
    hole.closeSubpath()
    p.setBrush(DELTA)
    p.drawPath(path.subtracted(hole))
    p.end()
    return img


def png_bytes(img):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def write_ico(path, images):
    """ICO с PNG внутри (Windows Vista и новее)."""
    blobs = [png_bytes(im) for im in images]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for im, data in zip(images, blobs):
        w = im.width() if im.width() < 256 else 0
        entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    with open(path, "wb") as f:
        f.write(head + entries + b"".join(blobs))


def main():
    app = QGuiApplication(sys.argv)  # noqa: F841 — нужен для QPainter и PNG
    images = [draw(s) for s in SIZES]
    out = os.path.join(ROOT, "DKPReadEditor.ico")
    write_ico(out, images)
    if len(sys.argv) > 1:  # предпросмотр: все размеры в ряд
        sheet = QImage(sum(SIZES) + 10 * len(SIZES) + 10, 276, QImage.Format_ARGB32)
        for bg, y0 in ((QColor("#f3f3f3"), 0), (QColor("#202124"), 138)):
            p = QPainter(sheet)
            p.fillRect(0, y0, sheet.width(), 138, bg)
            p.end()
        p = QPainter(sheet)
        x = 10
        for s, im in zip(SIZES, images):
            small = im if s <= 128 else im.scaled(128, 128, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage(x, 5, small)
            p.drawImage(x, 143, small)
            x += min(s, 128) + 10
        p.end()
        sheet.save(sys.argv[1])
    print(out)


if __name__ == "__main__":
    main()
