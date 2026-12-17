# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.brush — движок живописи (PNT).

Мазки: штампы с интервалом, динамика размера/непрозрачности от нажима,
наклон/угол, стабилизация, симметрия, многоконечные кисти, текстурные
наконечники, сглаживание (smudge), аэрограф, ластик.  Эталонные мазки
(reference stroke) — детерминированные по параметрам для
кросс-платформенной проверки (контроль PNT).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import numpy as np

from .color import composite_rgba


@dataclass
class BrushParams:
    name: str = "round"
    size: float = 24.0
    hardness: float = 0.7            # 0 мягкая — 1 жёсткая
    opacity: float = 1.0
    flow: float = 1.0
    spacing: float = 0.15             # доля размера между штампами
    # динамика
    size_pressure: bool = True
    opacity_pressure: bool = True
    angle_tilt: bool = False          # наклон пера -> угол
    # стабилизация: 0..0.95 — доля предыдущей точки в позиции
    stabilizer: float = 0.0
    # симметрия
    symmetry: str = "none"            # none | x | y | xy
    # многоконечность
    tips: int = 1
    # режим: paint | erase | smudge | airbrush
    mode: str = "paint"
    # текстурный наконечник (паттерн 0..1)
    texture: Optional[np.ndarray] = None
    # накопление цвета при размазывании
    smudge_strength: float = 0.8
    color: tuple = (0, 0, 0, 1.0)

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        d["color"] = list(self.color)
        d["texture"] = None if self.texture is None else "raster"
        return d


def make_tip(size: float, hardness: float, texture: Optional[np.ndarray] = None,
             angle: float = 0.0, tips: int = 1) -> np.ndarray:
    """Штамп наконечника: альфа-маска size×size (float32 [0,1])."""
    s = max(1, int(round(size)))
    r = s / 2.0
    yy, xx = np.mgrid[0:s, 0:s]
    d = np.sqrt((xx - r + 0.5) ** 2 + (yy - r + 0.5) ** 2) / max(0.5, r)
    h = float(np.clip(hardness, 0, 0.99))
    falloff = np.clip(1.0 - (d - h) / max(0.01, 1.0 - h), 0, 1)
    tip = (falloff ** 1.5).astype(np.float32)
    if texture is not None:
        tex = np.asarray(texture, dtype=np.float32)
        if tex.ndim == 2 and tex.size:
            ys = np.arange(s) % tex.shape[0]
            xs = np.arange(s) % tex.shape[1]
            tip = tip * tex[np.ix_(ys, xs)]
    if tips > 1:
        # многоконечная кисть: копии наконечника по окружности
        canvas = np.zeros_like(tip)
        rr = max(1, s // max(1, tips * 2))
        sub = make_tip(float(rr), hardness)
        import math
        for i in range(tips):
            ang = 2 * math.pi * i / tips
            cy = int(r / 2 + (r / 2) * math.cos(ang) - rr / 2)
            cx = int(r / 2 + (r / 2) * math.sin(ang) - rr / 2)
            y0, x0 = max(0, cy), max(0, cx)
            y1, x1 = min(s, cy + rr), min(s, cx + rr)
            if y1 > y0 and x1 > x0:
                canvas[y0:y1, x0:x1] = np.maximum(
                    canvas[y0:y1, x0:x1],
                    sub[:y1 - y0, :x1 - x0])
        tip = canvas
    if angle:
        from PIL import Image
        pil = Image.fromarray((tip * 255).astype(np.uint8), "L")
        pil = pil.rotate(-float(angle), expand=False, resample=Image.BILINEAR)
        tip = np.asarray(pil, dtype=np.float32) / 255.0
    return tip


@dataclass
class StrokePoint:
    x: float
    y: float
    pressure: float = 0.5   # 0..1
    tilt: float = 0.0        # 0..1 (наклон)
    angle: float = 0.0       # направление пера (град.)


class BrushEngine:
    """Рисование по слоям документа через EditEngine (undo/redo)."""

    def __init__(self, engine):
        self.engine = engine   # EditEngine
        self._last: Optional[StrokePoint] = None
        self._carry = 0.0     # накопленный интервал между штампами
        self.layer_id: Optional[str] = None
        self.params: BrushParams = BrushParams()
        self._smudge_buffer: Optional[np.ndarray] = None
        self.stroke_points: List[StrokePoint] = []

    def begin_stroke(self, layer_id: str, params: BrushParams, p: StrokePoint):
        self.layer_id = layer_id
        self.params = params
        self._last = None
        self._carry = 0.0
        self._smudge_buffer = None
        self.engine.begin()
        # весь мазок — одна обратимая команда: снимок слоя до мазка
        self.engine._snap(layer_id)
        start = self._stabilise(p)
        self.stroke_points = [start]
        self._last = start   # первый move рисует от начальной точки

    def move(self, p: StrokePoint):
        pt = self._stabilise(p)
        self.stroke_points.append(pt)
        self._paint_segment(self._last or pt, pt)
        self._last = pt

    def end_stroke(self, label: str = "Кисть"):
        if getattr(self, "engine", None) and self.engine._txn is not None:
            # одиночная точка (без move) — штамп перед фиксацией
            if len(self.stroke_points) == 1:
                self._stamp_at(self.stroke_points[0])
            self.engine.commit(label)
        self._last = None

    # ------------------------------------------------------------- internals
    def _stabilise(self, p: StrokePoint) -> StrokePoint:
        if self._last is None or self.params.stabilizer <= 0:
            return p
        a = self.params.stabilizer
        return StrokePoint(x=self._last.x * a + p.x * (1 - a),
                           y=self._last.y * a + p.y * (1 - a),
                           pressure=self._last.pressure * a +
                                    p.pressure * (1 - a),
                           tilt=p.tilt, angle=p.angle)

    def _paint_segment(self, a: StrokePoint, b: StrokePoint):
        import math
        dx, dy = b.x - a.x, b.y - a.y
        seg = math.hypot(dx, dy)
        step = max(1.0, self.params.size * self.params.spacing)
        if seg < 1e-9:
            self._stamp_at(b)   # одиночная точка (тап пера)
            return
        n = int(seg / step) + 1
        for i in range(n):
            t = i / max(1, n)
            self._stamp_at(StrokePoint(a.x + dx * t, a.y + dy * t,
                                       b.pressure, b.tilt, b.angle))
        self._carry += seg - n * step

    def _stamp_at(self, p: StrokePoint):
        layer = self.engine.doc.layer(self.layer_id)
        if layer is None or layer.pixels is None:
            return
        pr = float(np.clip(p.pressure, 0, 1))
        size = self.params.size
        if self.params.size_pressure:
            size = max(1.0, size * (0.35 + 0.65 * pr))
        opacity = self.params.opacity
        if self.params.opacity_pressure:
            opacity *= (0.3 + 0.7 * pr)
        angle = p.angle if self.params.angle_tilt else 0.0
        tip = make_tip(size, self.params.hardness, self.params.texture,
                       angle, self.params.tips) * \
            (self.params.flow * opacity)
        # симметрия: повторные штампы с отражением
        positions = [(p.x, p.y)]
        if self.params.symmetry in ("x", "xy"):
            positions.append((self.engine.doc.width - p.x, p.y))
        if self.params.symmetry in ("y", "xy"):
            positions.append((p.x, self.engine.doc.height - p.y))
        if self.params.symmetry == "xy":
            positions.append((self.engine.doc.width - p.x,
                              self.engine.doc.height - p.y))
        for x, y in positions:
            self._apply_tip(layer, x, y, tip)

    def _apply_tip(self, layer, x: float, y: float, tip: np.ndarray):
        s = tip.shape[0]
        ph, pw = layer.pixels.shape[:2]
        x0, y0 = int(x - s / 2), int(y - s / 2)
        x1, y1 = x0 + s, y0 + s
        cx0, cy0 = max(0, x0), max(0, y0)
        cx1, cy1 = min(pw, x1), min(ph, y1)
        if cx1 <= cx0 or cy1 <= cy0:
            return
        sub = tip[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0]
        # DKP OS: область — копия (тайлы), изменения записываются явно (прежде — запись в представление массива)
        region = np.asarray(layer.pixels[cy0:cy1, cx0:cx1], dtype=np.float32)
        mode = self.params.mode
        if mode == "erase":
            region[..., 3] = np.clip(region[..., 3] * (1.0 - sub), 0, 1)
            layer.pixels[cy0:cy1, cx0:cx1] = region
        elif mode == "smudge":
            if self._smudge_buffer is None or \
                    self._smudge_buffer.shape != region.shape:
                self._smudge_buffer = region.copy()
            k = self.params.smudge_strength
            self._smudge_buffer = (self._smudge_buffer * (1 - k) +
                                   region * k).astype(np.float32)
            m = sub[..., None]
            layer.pixels[cy0:cy1, cx0:cx1] = region * (1 - m) + self._smudge_buffer * m
        else:
            color = np.zeros((sub.shape[0], sub.shape[1], 4),
                             dtype=np.float32)
            color[..., 0:3] = self.params.color[:3]
            color[..., 3] = sub
            layer.pixels[cy0:cy1, cx0:cx1] = composite_rgba(region, color)


def reference_stroke(params: BrushParams, points: List[StrokePoint],
                     w: int = 256, h: int = 256) -> np.ndarray:
    """Эталонный мазок: детерминированный рендер по параметрам и точкам
    (контроль PNT: одинаковые параметры -> одинаковый результат на любой
    платформе)."""
    from .commands import EditEngine
    from .compositor import render
    from .document import Document, Layer
    doc = Document(w, h)
    layer = Layer(layer_id="L-ref", name="stroke", kind="raster",
                  pixels=np.zeros((h, w, 4), dtype=np.float32))
    doc.add_layer(layer)
    be = BrushEngine(EditEngine(doc))
    be.begin_stroke(layer.layer_id, params, points[0])
    for p in points[1:]:
        be.move(p)
    be.end_stroke("reference")
    return render(doc)
