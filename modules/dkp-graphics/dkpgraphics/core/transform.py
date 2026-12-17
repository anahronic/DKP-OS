# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.transform — геометрия (GEO).

Перемещение, масштаб, вращение, перекос, перспектива, отражение,
выпрямление, ресемплинг (nearest/bilinear/bicubic/lanczos), расширение
холста с заполнением (content-aware — см. ai.py, тут цветное/краевое).
"""
from __future__ import annotations

from typing import Tuple

import numpy as np

RESAMPLING = ("nearest", "bilinear", "bicubic", "lanczos")


def _resample(rgba: np.ndarray, matrix: np.ndarray, out_w: int, out_h: int,
              resample: str = "bilinear") -> np.ndarray:
    """Общий аффинный варп: matrix 2x3 (обратное отображение out->in)."""
    from PIL import Image
    h, w = rgba.shape[:2]
    pil = Image.fromarray(
        (np.clip(rgba, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
    interp = {"nearest": Image.NEAREST, "bilinear": Image.BILINEAR,
              "bicubic": Image.BICUBIC, "lanczos": Image.LANCZOS}[resample]
    # PIL принимает прямую матрицу in->out; инвертируем
    a, b, c, d, e, f = matrix.flatten()[:6]
    # matrix — аффинное обратное; PIL: x_out = a*x_in + b*y_in + c...
    pil = pil.transform((out_w, out_h), Image.AFFINE,
                        (a, b, c, d, e, f), resample=interp)
    return np.asarray(pil, dtype=np.float32) / 255.0


def translate(rgba: np.ndarray, dx: float, dy: float,
              canvas_wh: Tuple[int, int] = None) -> np.ndarray:
    """Переместить содержимое; canvas_wh — оставить исходный размер холста."""
    h, w = rgba.shape[:2]
    out = np.zeros_like(rgba)
    x0, y0 = int(round(dx)), int(round(dy))
    sx0, sy0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x0 + w), min(h, y0 + h)
    if x1 > sx0 and y1 > sy0:
        out[sy0:y1, sx0:x1] = rgba[sy0 - y0:y1 - y0, sx0 - x0:x1 - x0]
    return out


def scale(rgba: np.ndarray, fx: float, fy: float,
          resample: str = "bilinear") -> np.ndarray:
    from PIL import Image
    h, w = rgba.shape[:2]
    nw, nh = max(1, int(round(w * fx))), max(1, int(round(h * fy)))
    pil = Image.fromarray(
        (np.clip(rgba, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
    interp = {"nearest": Image.NEAREST, "bilinear": Image.BILINEAR,
              "bicubic": Image.BICUBIC, "lanczos": Image.LANCZOS}[resample]
    pil = pil.resize((nw, nh), interp)
    return np.asarray(pil, dtype=np.float32) / 255.0


def rotate(rgba: np.ndarray, degrees: float, expand: bool = True,
           fill=(0, 0, 0, 0), resample: str = "bilinear") -> np.ndarray:
    from PIL import Image
    pil = Image.fromarray(
        (np.clip(rgba, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
    interp = {"nearest": Image.NEAREST, "bilinear": Image.BILINEAR,
              "bicubic": Image.BICUBIC, "lanczos": Image.LANCZOS}[resample]
    pil = pil.rotate(-float(degrees), expand=expand, resample=interp,
                     fillcolor=tuple(int(c * 255) for c in fill[:4]))
    return np.asarray(pil, dtype=np.float32) / 255.0


def flip(rgba: np.ndarray, horizontal: bool = True) -> np.ndarray:
    return rgba[:, ::-1].copy() if horizontal else rgba[::-1, :].copy()


def skew(rgba: np.ndarray, shx: float = 0.0, shy: float = 0.0,
         resample: str = "bilinear") -> np.ndarray:
    h, w = rgba.shape[:2]
    matrix = np.array([[1.0, -shx, shx * h], [-shy, 1.0, shy * w]])
    return _resample(rgba, matrix, w, h, resample)


def perspective(rgba: np.ndarray, src_quad, dst_quad,
                out_wh: Tuple[int, int] = None,
                resample: str = "bilinear") -> np.ndarray:
    """Коррекция/наложение перспективы по 4 точкам (GEO)."""
    from PIL import Image
    h, w = rgba.shape[:2]
    pil = Image.fromarray(
        (np.clip(rgba, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
    out_wh = out_wh or (w, h)
    interp = {"nearest": Image.NEAREST, "bilinear": Image.BILINEAR,
              "bicubic": Image.BICUBIC, "lanczos": Image.LANCZOS}[resample]
    quad = [c for p in src_quad for c in p]   # плоский список из 8 чисел
    pil = pil.transform(out_wh, Image.QUAD, quad, resample=interp)
    return np.asarray(pil, dtype=np.float32) / 255.0


def straighten(rgba: np.ndarray, angle: float) -> np.ndarray:
    """Выпрямление: поворот + кадрирование в исходный прямоугольник."""
    rotated = rotate(rgba, angle, expand=False)
    return rotated


def canvas_extend(doc, left: int, top: int, right: int, bottom: int,
                  fill=(0, 0, 0, 0)) -> None:
    """Расширение холста (GEO) со смещением всех слоёв."""
    doc.resize_canvas(doc.width + left + right, doc.height + top + bottom,
                      anchor="center", fill=fill)
    for l in doc.layers:
        if l.pixels is not None:
            l.offset_x += left
            l.offset_y += top


def warp_grid(rgba: np.ndarray, grid=(4, 4), displacement=None) -> np.ndarray:
    """Сеточная деформация: displacement — массив смещений узлов (GEO)."""
    h, w = rgba.shape[:2]
    gh, gw = grid
    if displacement is None:
        return rgba.copy()
    disp = np.asarray(displacement, dtype=np.float32).reshape(gh + 1, gw + 1, 2)
    # билинейная интерполяция узлов -> попиксельное смещение
    from scipy.interpolate import RegularGridInterpolator
    ys = np.linspace(0, h - 1, gh + 1)
    xs = np.linspace(0, w - 1, gw + 1)
    yy, xx = np.mgrid[0:h, 0:w]
    out = np.zeros_like(rgba)
    for k in (0, 1):
        interp = RegularGridInterpolator(
            (ys, xs), disp[..., k], bounds_error=False, fill_value=0.0)
        shift = interp(np.stack([yy, xx], axis=-1))
        if k == 0:
            sx = shift
        else:
            sy = shift
    xi = np.clip((xx + sx).astype(np.int32), 0, w - 1)
    yi = np.clip((yy + sy).astype(np.int32), 0, h - 1)
    return rgba[yi, xi].astype(np.float32)
