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


# ------------------------------------------------------- булевы операции

def boolean_op(a: VectorPath, b: VectorPath, op: str, w: int, h: int) -> VectorPath:
    """Булевы операции (union/subtract/intersect) через растеризацию
    even-odd + маски: результат — плоский полигон (контур из маски)."""
    ma = rasterize_path(a, w, h, fill=True)[..., 3]
    mb = rasterize_path(b, w, h, fill=True)[..., 3]
    if op == "union":
        m = np.maximum(ma, mb)
    elif op == "subtract":
        m = np.clip(ma - mb, 0, 1)
    elif op == "intersect":
        m = ma * mb
    else:
        raise ValueError(f"unknown boolean op: {op}")
    return path_from_mask(m, threshold=0.5)


def path_from_mask(mask: np.ndarray, threshold=0.5) -> VectorPath:
    """Трассировка маски в полигон (marching squares упрощённый: контур
    по границе через cv2.findContours)."""
    import cv2
    m8 = ((mask > threshold) * 255).astype(np.uint8)
    contours, _ = cv2.findContours(m8, cv2.RETR_EXTERNAL,
                                    cv2.CHAIN_APPROX_SIMPLE)
    p = VectorPath(closed=True)
    if not contours:
        return p
    biggest = max(contours, key=cv2.contourArea)
    for pt in biggest:
        p.nodes.append(PathNode(float(pt[0][0]), float(pt[0][1])))
    return p


def stroke_to_path(path: VectorPath, width: float) -> VectorPath:
    """Преобразование обводки в контур (VEC): расширение маски пути."""
    x0, y0, x1, y1 = path.bbox() or (0, 0, 1, 1)
    w = max(8, int(x1 - x0) + 4)
    h = max(8, int(y1 - y0) + 4)
    m = rasterize_path(path, w, h, fill=False, stroke_width=width)[..., 3]
    import cv2
    dilated = cv2.dilate((m * 255).astype(np.uint8),
                         cv2.getStructuringElement(
                             cv2.MORPH_ELLIPSE,
                             (max(1, int(width)), max(1, int(width)))))
    out = path_from_mask(dilated / 255.0)
    for n in out.nodes:
        n.x += x0 - 2
        n.y += y0 - 2
    return out


# ----------------------------------------------------------- растеризация

def rasterize_path(path: VectorPath, w: int, h: int, fill: bool = True,
                   stroke_width: Optional[float] = None) -> np.ndarray:
    """Растеризовать путь на холст w×h (float32 RGBA)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pts = [(p[0], p[1]) for p in flatten_path(path)]
    if not pts:
        return np.asarray(img, dtype=np.float32) / 255.0
    if fill and path.fill_color is not None:
        color = tuple(int(round(c * 255)) for c in path.fill_color[:4])
        if path.fill_gradient:
            _fill_gradient(draw, path, pts, w, h)
        else:
            draw.polygon(pts, fill=color)
    sw = stroke_width if stroke_width is not None else path.stroke_width
    if sw and sw > 0:
        color = tuple(int(round(c * 255)) for c in path.stroke_color[:4])
        if path.stroke_dash:
            _dashed_line(draw, pts, color, sw, path.stroke_dash)
        else:
            draw.line(pts, fill=color, width=int(round(sw)),
                      joint="curve")
        if path.closed:
            draw.line([pts[-1], pts[0]], fill=color, width=int(round(sw)))
    return np.asarray(img, dtype=np.float32) / 255.0


def _fill_gradient(draw, path, pts, w, h):
    """Линейный градиент: заливка полосами вдоль p0->p1."""
    g = path.fill_gradient
    stops = g.get("stops", [(0.0, (0, 0, 0, 1)), (1.0, (1, 1, 1, 1))])
    x0, y0 = g.get("p0", (0, 0))
    x1, y1 = g.get("p1", (w, h))
    import math
    length = max(1e-6, math.hypot(x1 - x0, y1 - y0))
    dx, dy = (x1 - x0) / length, (y1 - y0) / length
    # маска заливки
    from PIL import Image as I
    mask = I.new("L", (w, h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.polygon(pts, fill=255)
    # градиентное поле
    yy, xx = np.mgrid[0:h, 0:w]
    t = ((xx - x0) * dx + (yy - y0) * dy) / length
    t = np.clip(t, 0, 1)
    base = np.zeros((h, w, 4), dtype=np.float32)
    for (t0, c0), (t1, c1) in zip(stops[:-1], stops[1:]):
        sel = (t >= t0) & (t <= t1)
        frac = (t - t0) / max(1e-6, (t1 - t0))
        for k in range(4):
            base[..., k][sel] = (c0[k] + (c1[k] - c0[k]) * frac)[sel]
    sel = t >= stops[-1][0]
    for k in range(4):
        base[..., k][sel] = stops[-1][1][k]
    base = np.clip(base, 0, 1)
    pil = I.fromarray((base * 255 + 0.5).astype(np.uint8), "RGBA")
    pil.putalpha(mask)
    img = Image.alpha_composite(np.asarray(img), pil) if False else None
    # композит поверх уже созданного img (alpha_composite с массивом ниже)
    arr = np.asarray(img, dtype=np.float32) / 255.0
    out = np.asarray(pil, dtype=np.float32) / 255.0
    a = out[..., 3:4] + arr[..., 3:4] * (1 - out[..., 3:4])
    with np.errstate(divide="ignore", invalid="ignore"):
        rgb = (out[..., :3] * out[..., 3:4] +
               arr[..., :3] * arr[..., 3:4] * (1 - out[..., 3:4])) / np.maximum(a, 1e-12)
    result = np.concatenate([np.where(a > 1e-12, rgb, 0), a], axis=-1)
    # заменить содержимое исходного img нельзя — возвращаем композит
    return np.clip(result, 0, 1).astype(np.float32)


def _dashed_line(draw, pts, color, width, dash):
    import math
    on, off = dash[0], dash[1] if len(dash) > 1 else dash[0]
    dist = 0.0
    drawing = True
    seg_start = pts[0]
    for p0, p1 in zip(pts[:-1], pts[1:]):
        seg_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if seg_len < 1e-9:
            continue
        ux, uy = (p1[0] - p0[0]) / seg_len, (p1[1] - p0[1]) / seg_len
        pos = 0.0
        while pos < seg_len:
            remain = (on - dist) if drawing else (off - dist)
            step = min(remain, seg_len - pos)
            end = (p0[0] + ux * (pos + step), p0[1] + uy * (pos + step))
            if drawing:
                draw.line([seg_start, end], fill=color, width=int(round(width)))
                seg_start = end
            else:
                seg_start = end
            dist += step
            pos += step
            if dist >= (on if drawing else off):
                dist = 0.0
                drawing = not drawing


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
    """Растеризация векторного/текстового payload слоя (вызывается
    композитором)."""
    if not payload:
        return None
    if kind == "vector" or payload.get("type") == "vector":
        canvas = np.zeros((h, w, 4), dtype=np.float32)
        for pd in payload.get("paths", []):
            path = deserialize_path(pd)
            x0, y0, x1, y1 = path.bbox() or (0, 0, 0, 0)
            pw = max(1, int(x1 - x0) + 1)
            ph = max(1, int(y1 - y0) + 1)
            rgba = rasterize_path(path, pw, ph)
            # градиентная заливка возвращается уже составленным кадром
            if path.fill_gradient:
                full = np.zeros((h, w, 4), dtype=np.float32)
            else:
                full = np.zeros((h, w, 4), dtype=np.float32)
            iy, ix = int(max(0, y0)), int(max(0, x0))
            hh = min(ph, h - iy)
            ww = min(pw, w - ix)
            if hh > 0 and ww > 0:
                full[iy:iy + hh, ix:ix + ww] = np.maximum(
                    full[iy:iy + hh, ix:ix + ww], rgba[:hh, :ww])
            from ..core.color import composite_rgba
            canvas = composite_rgba(canvas, full)
        return canvas
    if kind == "text" or payload.get("type") == "text":
        from .text import render_text_payload
        return render_text_payload(payload, w, h)
    return None


def trace_bitmap(rgba: np.ndarray, threshold: float = 0.5) -> List[VectorPath]:
    """Генерация вектора из растра (VEC): пороговая трассировка контуров
    (для логотипов/силуэтов — редактируемые полигоны)."""
    from .color import rgb_to_grayscale
    import cv2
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
