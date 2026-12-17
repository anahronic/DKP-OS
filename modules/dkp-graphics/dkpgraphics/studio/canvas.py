# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.studio.canvas — тайловый холст экрана (S-30 C5, GS-05).

Экран не рендерит документ целиком. ``TiledCanvasItem`` рисует только тайлы видимой области:

* кэш составленных тайлов 256×256 (QImage) с пределом памяти; при изменении документа
  (``Document.region_listeners``) недействительными становятся только тайлы изменённой области;
* уровни детализации: при уменьшении тайл уровня L охватывает 256·2^L пикселей документа и собирается из
  четырёх тайлов уровня L−1 (уменьшение 2×2), так что отдалённый вид большого холста не требует кадра целиком;
* однородная область (все слои в ней — сплошные или пустые тайлы без фильтров и масок) составляется одной
  точкой — фон большого холста не рендерится попиксельно;
* статистика (``stats``) — число отрендеренных тайлов и время — для измерений GS-05.
"""
from __future__ import annotations

import collections
import math
import time
from typing import Optional

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from ..core.color import composite_rgba, f32_to_u8
from ..core.compositor import render
from ..core.tiles import TILE

MAX_LEVEL = 8
CACHE_BYTES = 256 * 1024 * 1024


def _uniform_area(doc, area, frame=None) -> Optional[np.ndarray]:
    """RGBA (float32, 4) однородной области или None: только видимые растровые слои без фильтров, масок и
    анимационных смещений; их тайлы в области — сплошные или пустые; смещения слоёв кратны тайлу."""
    x, y, w, h = area
    out = np.zeros((1, 1, 4), np.float32)
    for l in doc.layers:
        if not l.visible:
            continue
        if l.kind != "raster" or l.filter_stack or l.mask is not None or l.anim or l.clip_to_below \
                or l.instance_of or l.pixels is None:
            return None
        if l.offset_x % TILE or l.offset_y % TILE:
            return None
        lx, ly = x - l.offset_x, y - l.offset_y
        img = l.pixels
        color = None
        for tx in range(max(0, lx // TILE), min((img.width - 1) // TILE, (lx + w - 1) // TILE) + 1):
            for ty in range(max(0, ly // TILE), min((img.height - 1) // TILE, (ly + h - 1) // TILE) + 1):
                t = img.tile(tx, ty)
                c = (0.0, 0.0, 0.0, 0.0) if t is None else t.const
                if c is None or (color is not None and c != color):
                    return None
                color = c
        inside = lx >= 0 and ly >= 0 and lx + w <= img.width and ly + h <= img.height
        if color is None:
            color = (0.0, 0.0, 0.0, 0.0)
        elif not inside and any(color):
            return None                     # область частично вне слоя — не однородна
        src = np.asarray(color, np.float32).reshape(1, 1, 4)
        out = composite_rgba(out, src, l.opacity * l.fill_opacity, l.blend)
    return out[0, 0]


class TiledCanvasItem(QtWidgets.QGraphicsItem):
    """Элемент сцены размером с документ; рисует видимые тайлы из кэша."""

    def __init__(self, workspace):
        super().__init__()
        self.ws = workspace
        self.setFlag(QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self._cache: "collections.OrderedDict[tuple, QtGui.QImage]" = collections.OrderedDict()
        self._bytes = 0
        self.stats = {"rendered_tiles": 0, "uniform_tiles": 0, "render_seconds": 0.0, "invalidations": 0}
        self._doc = None

    # ------------------------------------------------------------ документ
    def bind(self, doc) -> None:
        if self._doc is not None and self._on_region in self._doc.region_listeners:
            self._doc.region_listeners.remove(self._on_region)
        self._doc = doc
        doc.region_listeners.append(self._on_region)
        self.prepareGeometryChange()
        self.clear()

    def clear(self) -> None:
        self._cache.clear()
        self._bytes = 0

    def boundingRect(self) -> QtCore.QRectF:
        d = self._doc
        return QtCore.QRectF(0, 0, d.width, d.height) if d is not None else QtCore.QRectF()

    def _on_region(self, rect) -> None:
        self.stats["invalidations"] += 1
        if rect is None:
            self.prepareGeometryChange()
            self.clear()
            self.update()
            return
        x, y, w, h = rect
        for key in [k for k in self._cache if self._hits(k, x, y, w, h)]:
            img = self._cache.pop(key)
            self._bytes -= img.sizeInBytes()
        self.update(QtCore.QRectF(x, y, w, h))

    @staticmethod
    def _hits(key, x, y, w, h) -> bool:
        level, tx, ty, _frame = key
        span = TILE << level
        return not (tx * span >= x + w or (tx + 1) * span <= x or ty * span >= y + h or (ty + 1) * span <= y)

    # ------------------------------------------------------------ тайлы
    def _tile(self, level: int, tx: int, ty: int) -> QtGui.QImage:
        frame = self.ws.current_frame if self.ws.doc.animation.get("frame_count", 1) > 1 else None
        key = (level, tx, ty, frame)
        img = self._cache.get(key)
        if img is not None:
            self._cache.move_to_end(key)
            return img
        doc = self.ws.doc
        span = TILE << level
        area = (tx * span, ty * span, min(span, doc.width - tx * span), min(span, doc.height - ty * span))
        t0 = time.perf_counter()
        uni = _uniform_area(doc, area, frame) if frame is None else None
        side_w, side_h = max(1, math.ceil(area[2] / (1 << level))), max(1, math.ceil(area[3] / (1 << level)))
        if uni is not None:
            rgba = np.broadcast_to(f32_to_u8(uni), (side_h, side_w, 4))
            self.stats["uniform_tiles"] += 1
        elif level == 0:
            rgba = f32_to_u8(render(doc, frame=frame, area=area))
            self.stats["rendered_tiles"] += 1
        else:
            big = np.zeros((side_h * 2, side_w * 2, 4), np.uint8)
            for dy in (0, 1):
                for dx in (0, 1):
                    cx, cy = tx * 2 + dx, ty * 2 + dy
                    if cx * (span // 2) >= doc.width or cy * (span // 2) >= doc.height:
                        continue
                    child = self._tile(level - 1, cx, cy)
                    a = self._qimage_array(child)
                    big[dy * TILE:dy * TILE + a.shape[0], dx * TILE:dx * TILE + a.shape[1]] = a
            big = big[:side_h * 2, :side_w * 2]
            rgba = big.reshape(side_h, 2, side_w, 2, 4).mean(axis=(1, 3)).astype(np.uint8)
        self.stats["render_seconds"] += time.perf_counter() - t0
        rgba = np.ascontiguousarray(rgba)
        img = QtGui.QImage(rgba.tobytes(), rgba.shape[1], rgba.shape[0], 4 * rgba.shape[1],
                           QtGui.QImage.Format.Format_RGBA8888).copy()
        self._cache[key] = img
        self._bytes += img.sizeInBytes()
        while self._bytes > CACHE_BYTES and len(self._cache) > 1:
            _k, old = self._cache.popitem(last=False)
            self._bytes -= old.sizeInBytes()
        return img

    @staticmethod
    def _qimage_array(img: QtGui.QImage) -> np.ndarray:
        w, h = img.width(), img.height()
        buf = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(h, img.bytesPerLine())
        return buf[:, :w * 4].reshape(h, w, 4)

    def level_for_scale(self, scale: float) -> int:
        if scale >= 0.75:
            return 0
        return max(0, min(MAX_LEVEL, int(math.floor(math.log2(1.0 / max(scale, 1e-6))))))

    def paint(self, painter, option, widget=None) -> None:
        doc = self.ws.doc
        if doc is None:
            return
        scale = painter.worldTransform().m11() or 1.0
        level = self.level_for_scale(abs(scale))
        span = TILE << level
        r = option.exposedRect.intersected(QtCore.QRectF(0, 0, doc.width, doc.height))
        if r.isEmpty():
            return
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, level > 0 or scale < 1)
        self._checker(painter, r)
        for ty in range(int(r.top()) // span, (int(math.ceil(r.bottom())) - 1) // span + 1):
            for tx in range(int(r.left()) // span, (int(math.ceil(r.right())) - 1) // span + 1):
                img = self._tile(level, tx, ty)
                target = QtCore.QRectF(tx * span, ty * span, img.width() * (1 << level), img.height() * (1 << level))
                painter.drawImage(target, img)

    @staticmethod
    def _checker(painter, rect) -> None:
        painter.fillRect(rect, QtGui.QColor(200, 200, 200))
