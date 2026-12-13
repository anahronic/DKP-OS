# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.svgsafe — безопасная растеризация SVG через QtSvg (S-30 C2/C3, GS-07).

Вместо cairosvg (нужен Cairo, на Windows его нет) — ``QSvgRenderer`` (PySide6, LGPL). До рендера:

* размер файла ограничен; DOCTYPE и объявления сущностей отклоняются (XXE, «миллиард смехов»);
* ``<script>``, обработчики ``on…=``, ``<foreignObject>`` — отклоняются;
* ссылки ``href``/``xlink:href`` — только на элементы того же документа (``#id``) и встроенные данные
  ``data:image/…``; внешние файлы и сеть — отклоняются (без автоматической загрузки);
* размер растра — по ``width``/``height``/``viewBox`` с пределами ``limits`` до выделения памяти.

Недоверенный SVG разбирается в изолированном процессе (``io/decode_worker``); эта функция — его часть.
"""
from __future__ import annotations

import re

import numpy as np

from .limits import UnsafeInput, check_canvas

MAX_SVG_BYTES = 32 * 1024 * 1024
_HREF = re.compile(r"""(?:xlink:)?href\s*=\s*(["'])(.*?)\1""", re.I | re.S)
_FORBIDDEN = (
    (re.compile(r"<!DOCTYPE", re.I), "объявление DOCTYPE (возможны внешние сущности)"),
    (re.compile(r"<!ENTITY", re.I), "объявление сущности XML"),
    (re.compile(r"<\s*(?:\w+:)?script\b", re.I), "сценарий <script>"),
    (re.compile(r"<\s*(?:\w+:)?foreignObject\b", re.I), "элемент <foreignObject>"),
    (re.compile(r"\son[a-z]+\s*=", re.I), "обработчик события on…"),
    (re.compile(r"@import", re.I), "импорт стилей @import"),
    (re.compile(r"url\(\s*['\"]?\s*(?!#|data:)", re.I), "внешний ресурс в url(…)"),
)


def check_svg_text(xml: str) -> None:
    for rx, what in _FORBIDDEN:
        if rx.search(xml):
            raise UnsafeInput("unsafe_svg", f"SVG отклонён: {what}")
    for _q, ref in _HREF.findall(xml):
        ref = ref.strip()
        if ref.startswith("#") or re.match(r"data:image/(png|jpeg|gif|webp|svg\+xml)[;,]", ref, re.I):
            continue
        raise UnsafeInput("unsafe_svg", f"SVG отклонён: внешняя ссылка {ref[:80]!r} (загрузка не выполняется)")


def _ensure_app():
    from PySide6 import QtWidgets
    if QtWidgets.QApplication.instance() is None:
        QtWidgets.QApplication(["dkpgraphics-svg"])


def rasterize_svg(data: bytes, width: int | None = None, height: int | None = None) -> np.ndarray:
    """SVG (байты) -> RGBA uint8 (H, W, 4). Размер — заданный или по умолчанию из документа."""
    if len(data) > MAX_SVG_BYTES:
        raise UnsafeInput("too_large", f"SVG больше {MAX_SVG_BYTES} байт")
    try:
        xml = data.decode("utf-8")
    except UnicodeDecodeError:
        raise UnsafeInput("invalid", "SVG не в кодировке UTF-8") from None
    check_svg_text(xml)
    _ensure_app()
    from PySide6 import QtCore, QtGui, QtSvg
    renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(data))
    if not renderer.isValid():
        raise UnsafeInput("invalid", "SVG не разобран (повреждён или не поддерживается)")
    size = renderer.defaultSize()
    w = width or size.width()
    h = height or size.height()
    if (w <= 0 or h <= 0) and not renderer.viewBoxF().isEmpty():
        vb = renderer.viewBoxF()
        w, h = int(round(vb.width())), int(round(vb.height()))
    w, h = check_canvas(w, h, decode_whole=True)
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_RGBA8888)
    img.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(img)
    try:
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QtCore.QRectF(0, 0, w, h))
    finally:
        painter.end()
    ptr = img.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=img.sizeInBytes()).reshape(h, img.bytesPerLine())
    return arr[:, :w * 4].reshape(h, w, 4).copy()
