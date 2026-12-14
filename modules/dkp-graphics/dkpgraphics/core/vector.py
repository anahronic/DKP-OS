# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.vector — векторная графика (VEC).

Кривые Безье (узлы/ручки), геометрические фигуры, обводка (толщина, штрихи,
окончания), заливки (цвет/градиент), булевы операции (через растеризацию
even-odd + маски), преобразование обводки в контур, генерация вектора из
растра (трассировка), SVG-экспорт/импорт (в io/svg.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np


@dataclass
class PathNode:
    x: float
    y: float
    # управляющие точки: [in, out]; None — угол
    handle_in: Optional[Tuple[float, float]] = None
    handle_out: Optional[Tuple[float, float]] = None


@dataclass
class VectorPath:
    """Контур: замкнутый/открытый путь из кубических сегментов Безье."""
    nodes: List[PathNode] = field(default_factory=list)
    closed: bool = True
    # стиль обводки
    stroke_color: Tuple[float, float, float, float] = (0, 0, 0, 1.0)
    stroke_width: float = 2.0
    stroke_dash: List[float] = field(default_factory=list)
    # стиль заливки
    fill_color: Optional[Tuple[float, float, float, float]] = (0, 0, 0, 1.0)
    fill_gradient: Optional[dict] = None   # {"stops": [(pos, rgba)], "p0", "p1"}

    def segments(self):
        """Итератор сегментов Безье: (p0, c1, c2, p1)."""
        n = len(self.nodes)
        if n < 2:
            return
        order = range(n) if self.closed else range(n - 1)
        for i in order:
            a = self.nodes[i]
            b = self.nodes[(i + 1) % n]
            c1 = (a.x + (a.handle_out[0] if a.handle_out else 0),
                  a.y + (a.handle_out[1] if a.handle_out else 0))
            c2 = (b.x + (b.handle_in[0] if b.handle_in else 0),
                  b.y + (b.handle_in[1] if b.handle_in else 0))
            yield (a.x, a.y), c1, c2, (b.x, b.y)

    def bbox(self) -> Optional[Tuple[float, float, float, float]]:
        if not self.nodes:
            return None
        xs = [n.x for n in self.nodes]
        ys = [n.y for n in self.nodes]
        return min(xs), min(ys), max(xs), max(ys)


def bezier_point(p0, c1, c2, p1, t: float):
    mt = 1.0 - t
    return (mt ** 3 * p0[0] + 3 * mt ** 2 * t * c1[0] +
            3 * mt * t ** 2 * c2[0] + t ** 3 * p1[0],
            mt ** 3 * p0[1] + 3 * mt ** 2 * t * c1[1] +
            3 * mt * t ** 2 * c2[1] + t ** 3 * p1[1])


def flatten_path(path: VectorPath, steps: int = 24) -> List[Tuple[float, float]]:
    """Полилиния из сегментов (для растеризации и мер)."""
    pts = []
    for seg in path.segments():
        for i in range(steps):
            pts.append(bezier_point(*seg, i / steps))
    if path.closed and pts:
        pts.append(pts[0])
    return pts


# ------------------------------------------------------------------ фигуры

def shape_rect(x, y, w, h) -> VectorPath:
    p = VectorPath(closed=True)
    p.nodes = [PathNode(x, y), PathNode(x + w, y),
               PathNode(x + w, y + h), PathNode(x, y + h)]
    return p


def shape_ellipse(cx, cy, rx, ry) -> VectorPath:
    """Эллипс из 4 узлов Безье (kappa ≈ 0.5523)."""
    k = 0.5522847498
    p = VectorPath(closed=True)
    p.nodes = [
        PathNode(cx + rx, cy, handle_out=(0, k * ry), handle_in=(0, -k * ry)),
        PathNode(cx, cy + ry, handle_out=(-k * rx, 0), handle_in=(k * rx, 0)),
        PathNode(cx - rx, cy, handle_out=(0, k * ry), handle_in=(0, k * ry)),
        PathNode(cx, cy - ry, handle_out=(k * rx, 0), handle_in=(-k * rx, 0)),
    ]
    return p


def shape_line(x0, y0, x1, y1) -> VectorPath:
    p = VectorPath(closed=False)
    p.nodes = [PathNode(x0, y0), PathNode(x1, y1)]
    return p


def shape_star(cx, cy, r_out, r_in, points=5) -> VectorPath:
    import math
    p = VectorPath(closed=True)
    for i in range(points * 2):
        r = r_out if i % 2 == 0 else r_in
        ang = math.pi * i / points - math.pi / 2
        p.nodes.append(PathNode(cx + r * math.cos(ang),
                                cy + r * math.sin(ang)))
    return p


# ------------------------------------------------------- Qt-геометрия (DKP OS)
# Растеризация, булевы операции и обводка в контур — средствами QPainterPath (точные кривые Безье,
# сглаживание, градиенты, пунктир). Прежняя растеризация рисовала фигуру в абсолютных координатах в
# изображение размером с рамку и вставляла его со смещением рамки (сдвиг и обрезка), а градиентная
# заливка не рисовалась вовсе.

def to_qpath(path: VectorPath):
    from PySide6 import QtGui
    qp = QtGui.QPainterPath()
    if not path.nodes:
        return qp
    first = path.nodes[0]
    qp.moveTo(first.x, first.y)
    for _p0, c1, c2, p1 in path.segments():
        if c1 == _p0 and c2 == p1:
            qp.lineTo(p1[0], p1[1])
        else:
            qp.cubicTo(c1[0], c1[1], c2[0], c2[1], p1[0], p1[1])
    if path.closed:
        qp.closeSubpath()
    return qp


def from_qpath(qp, style: Optional[VectorPath] = None) -> List[VectorPath]:
    """QPainterPath -> контуры VectorPath (по одному на подпуть); стиль — от ``style``."""
    from PySide6 import QtGui
    E = QtGui.QPainterPath.ElementType
    out: List[VectorPath] = []
    cur: Optional[VectorPath] = None
    i, n = 0, qp.elementCount()
    while i < n:
        e = qp.elementAt(i)
        if e.type == E.MoveToElement:
            cur = VectorPath(closed=True)
            if style is not None:
                cur.stroke_color, cur.stroke_width = style.stroke_color, style.stroke_width
                cur.stroke_dash, cur.fill_color = list(style.stroke_dash), style.fill_color
            cur.nodes.append(PathNode(e.x, e.y))
            out.append(cur)
            i += 1
        elif e.type == E.LineToElement:
            cur.nodes.append(PathNode(e.x, e.y))
            i += 1
        elif e.type == E.CurveToElement:
            c1, c2, p1 = e, qp.elementAt(i + 1), qp.elementAt(i + 2)
            prev = cur.nodes[-1]
            prev.handle_out = (c1.x - prev.x, c1.y - prev.y)
            cur.nodes.append(PathNode(p1.x, p1.y, handle_in=(c2.x - p1.x, c2.y - p1.y)))
            i += 3
        else:
            i += 1
    for p in out:            # замыкающий узел, совпадающий с первым, не дублировать
        if len(p.nodes) > 2 and abs(p.nodes[-1].x - p.nodes[0].x) < 1e-6 and abs(p.nodes[-1].y - p.nodes[0].y) < 1e-6:
            last = p.nodes.pop()
            p.nodes[0].handle_in = last.handle_in
    return [p for p in out if len(p.nodes) >= 2]


def path_bounds(path: VectorPath) -> Optional[Tuple[int, int, int, int]]:
    """Целочисленная рамка (x0, y0, x1, y1) пути с ручками и половиной толщины обводки (с запасом)."""
    if not path.nodes:
        return None
    from .qtutil import ensure_app
    ensure_app()
    r = to_qpath(path).controlPointRect()
    pad = (path.stroke_width or 0) / 2.0 + 2.0
    import math
    return (math.floor(r.left() - pad), math.floor(r.top() - pad),
            math.ceil(r.right() + pad) + 1, math.ceil(r.bottom() + pad) + 1)


def _paint_path(painter, path: VectorPath, fill: bool, stroke_width: Optional[float]):
    from PySide6 import QtCore, QtGui
    from .qtutil import qcolor
    qp = to_qpath(path)
    qp.setFillRule(QtCore.Qt.FillRule.OddEvenFill)
    if fill and path.closed and (path.fill_color is not None or path.fill_gradient):
        g = path.fill_gradient
        if g:
            x0, y0 = g.get("p0", (0, 0))
            x1, y1 = g.get("p1", (1, 1))
            grad = QtGui.QLinearGradient(float(x0), float(y0), float(x1), float(y1))
            for pos, c in g.get("stops", [(0.0, (0, 0, 0, 1)), (1.0, (1, 1, 1, 1))]):
                grad.setColorAt(min(1.0, max(0.0, float(pos))), qcolor(c))
            painter.fillPath(qp, QtGui.QBrush(grad))
        else:
            painter.fillPath(qp, qcolor(path.fill_color))
    sw = stroke_width if stroke_width is not None else path.stroke_width
    if sw and sw > 0:
        pen = QtGui.QPen(qcolor(path.stroke_color))
        pen.setWidthF(float(sw))
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        if path.stroke_dash:
            dash = [max(0.01, float(d) / float(sw)) for d in path.stroke_dash]
            if len(dash) % 2:
                dash = dash * 2
            pen.setDashPattern(dash)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.FlatCap)
        painter.strokePath(qp, pen)


def rasterize_path(path: VectorPath, w: int, h: int, fill: bool = True,
                   stroke_width: Optional[float] = None,
                   origin: Tuple[float, float] = (0.0, 0.0)) -> np.ndarray:
    """Растеризовать путь на холст w×h (float32 RGBA, прямая альфа); ``origin`` — координаты холста,
    соответствующие левому верхнему пикселю результата."""
    from PySide6 import QtGui
    from .qtutil import ensure_app, image_to_rgba, new_image
    ensure_app()
    img = new_image(w, h)
    painter = QtGui.QPainter(img)
    try:
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.translate(-float(origin[0]), -float(origin[1]))
        _paint_path(painter, path, fill, stroke_width)
    finally:
        painter.end()
    return image_to_rgba(img)


def boolean_op_paths(a: VectorPath, b: VectorPath, op: str) -> List[VectorPath]:
    """Булевы операции над контурами (union/subtract/intersect/exclude) — точно, по кривым (QPainterPath)."""
    from PySide6 import QtCore
    from .qtutil import ensure_app
    ensure_app()
    qa, qb = to_qpath(a), to_qpath(b)
    for q in (qa, qb):
        q.setFillRule(QtCore.Qt.FillRule.WindingFill)
    if op == "union":
        r = qa.united(qb)
    elif op == "subtract":
        r = qa.subtracted(qb)
    elif op == "intersect":
        r = qa.intersected(qb)
    elif op == "exclude":
        r = qa.united(qb).subtracted(qa.intersected(qb))
    else:
        raise ValueError(f"unknown boolean op: {op}")
    return from_qpath(r.simplified(), style=a)


def boolean_op(a: VectorPath, b: VectorPath, op: str, w: int = 0, h: int = 0) -> VectorPath:
    """Совместимость: результат одним контуром (наибольший по площади рамки); ``w``/``h`` не нужны."""
    paths = boolean_op_paths(a, b, op)
    if not paths:
        return VectorPath(closed=True)

    def area(p):
        x0, y0, x1, y1 = p.bbox()
        return (x1 - x0) * (y1 - y0)
    return max(paths, key=area)


def stroke_to_path(path: VectorPath, width: float) -> VectorPath:
    """Преобразование обводки в контур (VEC): QPainterPathStroker, затем объединение подпутей."""
    from PySide6 import QtCore, QtGui
    from .qtutil import ensure_app
    ensure_app()
    stroker = QtGui.QPainterPathStroker()
    stroker.setWidth(float(width))
    stroker.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    stroker.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    outline = stroker.createStroke(to_qpath(path)).simplified()
    paths = from_qpath(outline, style=path)
    if not paths:
        return VectorPath(closed=True)
    out = paths[0]
    out.fill_color, out.stroke_width = path.stroke_color, 0.0
    return out


def path_from_mask(mask: np.ndarray, threshold=0.5) -> VectorPath:
    """Трассировка маски в полигон (наибольший внешний контур). Нужен необязательный OpenCV."""
    cv2 = _require_cv2("трассировка маски")
    m8 = ((mask > threshold) * 255).astype(np.uint8)
    contours, _ = cv2.findContours(m8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    p = VectorPath(closed=True)
    if not contours:
        return p
    biggest = max(contours, key=cv2.contourArea)
    for pt in biggest:
        p.nodes.append(PathNode(float(pt[0][0]), float(pt[0][1])))
    return p


class FeatureUnavailable(RuntimeError):
    """Функция недоступна в этой установке (нет необязательного компонента) — с объяснением."""

    def __init__(self, feature: str, component: str, group: str):
        super().__init__(f"{feature}: нужен необязательный компонент {component} (группа зависимостей «{group}»)")
        self.feature, self.component, self.group = feature, component, group


def _require_cv2(feature: str):
    try:
        import cv2
    except ImportError:
        raise FeatureUnavailable(feature, "OpenCV (opencv-python-headless)", "graphics") from None
    return cv2


# ------------------------------------------------------- payload-модель


def make_vector_payload(paths: List[VectorPath], name: str = "Vector") -> dict:
    """Векторный слой: редактируемый payload (сериализация — в io/native)."""
    return {"type": "vector", "name": name,
            "paths": [serialize_path(p) for p in paths]}


def serialize_path(p: VectorPath) -> dict:
    return {
        "nodes": [{"x": n.x, "y": n.y,
                   "hin": list(n.handle_in) if n.handle_in else None,
                   "hout": list(n.handle_out) if n.handle_out else None}
                  for n in p.nodes],
        "closed": p.closed,
        "stroke_color": list(p.stroke_color),
        "stroke_width": p.stroke_width,
        "stroke_dash": list(p.stroke_dash),
        "fill_color": list(p.fill_color) if p.fill_color else None,
        "fill_gradient": p.fill_gradient,
    }


def deserialize_path(d: dict) -> VectorPath:
    p = VectorPath(closed=d.get("closed", True))
    for n in d.get("nodes", []):
        p.nodes.append(PathNode(
            n["x"], n["y"],
            tuple(n["hin"]) if n.get("hin") else None,
            tuple(n["hout"]) if n.get("hout") else None))
    p.stroke_color = tuple(d.get("stroke_color", (0, 0, 0, 1)))
    p.stroke_width = d.get("stroke_width", 2.0)
    p.stroke_dash = d.get("stroke_dash", [])
    fc = d.get("fill_color")
    p.fill_color = tuple(fc) if fc else None
    p.fill_gradient = d.get("fill_gradient")
    return p


def rasterize_payload(payload: Optional[dict], w: int, h: int,
                      kind: str = "vector") -> Optional[np.ndarray]:
    """Плотная растеризация payload на холст w×h (совместимость; композитор использует тайловую)."""
    img = rasterize_payload_tiled(payload, w, h, kind)
    return None if img is None else img.to_dense()


def rasterize_payload_tiled(payload: Optional[dict], w: int, h: int, kind: str = "vector"):
    """Векторный или текстовый payload -> TiledImage w×h: каждый контур растеризуется только в своей
    рамке и накладывается поверх предыдущих (память — по размеру фигур, не холста)."""
    from .color import composite_rgba
    from .tiles import TiledImage
    if not payload:
        return None
    if kind == "vector" or payload.get("type") == "vector":
        img = TiledImage(w, h, 4)
        for pd in payload.get("paths", []):
            path = deserialize_path(pd)
            box = path_bounds(path)
            if box is None:
                continue
            x0, y0, x1, y1 = max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3])
            if x1 <= x0 or y1 <= y0:
                continue
            rgba = rasterize_path(path, x1 - x0, y1 - y0, origin=(x0, y0))
            if rgba[..., 3].any():
                img.write(x0, y0, composite_rgba(img.read(x0, y0, x1 - x0, y1 - y0), rgba), notify=False)
        return img
    if kind == "text" or payload.get("type") == "text":
        from .text import render_text_payload_rgba
        rgba = render_text_payload_rgba(payload)
        if rgba is None:
            return None
        img = TiledImage(w, h, 4)
        img.write(0, 0, rgba[:h, :w], notify=False)
        return img
    return None


def trace_bitmap(rgba: np.ndarray, threshold: float = 0.5) -> List[VectorPath]:
    """Генерация вектора из растра (VEC): пороговая трассировка контуров
    (для логотипов/силуэтов — редактируемые полигоны)."""
    from .color import rgb_to_grayscale
    cv2 = _require_cv2("трассировка растра в вектор")
    g = rgb_to_grayscale(rgba[..., :3])[..., 0]
    m = ((g < threshold) * 255).astype(np.uint8)
    contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                                    cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in contours:
        if cv2.contourArea(c) < 4:
            continue
        p = VectorPath(closed=True, fill_color=(0, 0, 0, 1.0))
        for pt in c:
            p.nodes.append(PathNode(float(pt[0][0]), float(pt[0][1])))
        out.append(p)
    return out
