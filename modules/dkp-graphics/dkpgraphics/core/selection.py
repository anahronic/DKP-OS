# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.selection — выделения, каналы, маски (SEL).

Формы: прямоугольник, эллипс, лассо (полигон), «волшебная палка» по
цвету/диапазону тонов, кисть выделения (быстрая маска).  Булевы операции
(unite/intersect/subtract), инверсия, grow/shrink, feather, сохранение
в альфа-канал документа, загрузка обратно.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np


class Selection:
    """Маска выделения: float32 [0,1] (H, W).  1 — выделено."""

    def __init__(self, mask: np.ndarray):
        self.mask = np.asarray(mask, dtype=np.float32)
        if self.mask.ndim != 2:
            raise ValueError("selection mask must be 2D")

    # ------------------------------------------------------------ фабрики
    @staticmethod
    def empty(w: int, h: int) -> "Selection":
        return Selection(np.zeros((h, w), dtype=np.float32))

    @staticmethod
    def all(w: int, h: int) -> "Selection":
        return Selection(np.ones((h, w), dtype=np.float32))

    @staticmethod
    def rectangle(w: int, h: int, x: int, y: int, rw: int, rh: int,
                  antialias=True) -> "Selection":
        m = np.zeros((h, w), dtype=np.float32)
        if rw <= 0 or rh <= 0:
            return Selection(m)
        if antialias:
            # сглаженные границы: интерполяция по дробным краям
            x0f, y0f = max(0.0, float(x)), max(0.0, float(y))
            x1f = min(float(w), float(x + rw))
            y1f = min(float(h), float(y + rh))
            xs = np.arange(w, dtype=np.float32)
            ys = np.arange(h, dtype=np.float32)
            fx = np.clip(1.0 - np.abs(xs - x0f), 0, 1) * np.clip(
                1.0 - np.abs(xs - (x1f - 1.0)), 0, 1)
            # прямоугольная маска: по 0.5-порогу краёв
            gx = np.clip(np.minimum(xs - x0f + 0.5, x1f - xs - 0.5) + 0.5, 0, 1)
            gy = np.clip(np.minimum(ys - y0f + 0.5, y1f - ys - 0.5) + 0.5, 0, 1)
            gx = np.clip(gx, 0, 1)
            gy = np.clip(gy, 0, 1)
            m = np.outer(np.clip(gy, 0, 1), np.clip(gx, 0, 1))
        else:
            x0, y0 = max(0, x), max(0, y)
            x1, y1 = min(w, x + rw), min(h, y + rh)
            if x1 > x0 and y1 > y0:
                m[y0:y1, x0:x1] = 1.0
        return Selection(m)

    @staticmethod
    def ellipse(w: int, h: int, x: int, y: int, ew: int, eh: int,
                antialias=True) -> "Selection":
        cx, cy = x + ew / 2.0, y + eh / 2.0
        rx, ry = max(0.5, ew / 2.0), max(0.5, eh / 2.0)
        yy, xx = np.mgrid[0:h, 0:w]
        d = np.sqrt(((xx - cx + 0.5) / rx) ** 2 +
                    ((yy - cy + 0.5) / ry) ** 2)
        if antialias:
            m = np.clip(1.05 - d, 0, 1)   # мягкий край ~ пиксель
        else:
            m = (d <= 1.0).astype(np.float32)
        return Selection(m)

    @staticmethod
    def polygon(w: int, h: int, points: List[Tuple[float, float]],
                antialias=True) -> "Selection":
        """Лассо/полигон: точки — замкнутый контур.  Растеризация со
        сглаживанием через PIL (supersample ×2)."""
        from PIL import Image, ImageDraw
        scale = 2 if antialias else 1
        img = Image.new("L", (w * scale, h * scale), 0)
        ImageDraw.Draw(img).polygon(
            [(p[0] * scale, p[1] * scale) for p in points], fill=255)
        if antialias:
            img = img.resize((w, h), Image.BILINEAR)
        return Selection(np.asarray(img, dtype=np.float32) / 255.0)

    @staticmethod
    def wand(rgba: np.ndarray, x: int, y: int, tolerance=0.15,
             contiguous=True) -> "Selection":
        """Выделение по цвету от точки (или всему изображению, если не
        contiguous).  Тolerance — евклидово расстояние в RGB."""
        h, w = rgba.shape[:2]
        seed = rgba[y, x, :3].astype(np.float32)
        dist = np.sqrt(((rgba[..., :3] - seed) ** 2).sum(axis=-1))
        m = (dist <= float(tolerance)).astype(np.float32)
        if contiguous:
            from scipy.ndimage import label
            lbl, _ = label(m)
            keep = lbl[y, x]
            m = (lbl == keep).astype(np.float32) if keep else m
        return Selection(m)

    @staticmethod
    def by_color(rgba: np.ndarray, target, tolerance=0.1) -> "Selection":
        """Диапазон по цвету (select by color) по всему изображению."""
        target = np.asarray(target, dtype=np.float32)[:3]
        dist = np.sqrt(((rgba[..., :3] - target) ** 2).sum(axis=-1))
        return Selection((dist <= float(tolerance)).astype(np.float32))

    @staticmethod
    def by_luminance(rgba: np.ndarray, low=0.0, high=1.0) -> "Selection":
        """Диапазон тонов (highlights/midtones/shadows)."""
        from .color import rgb_to_grayscale
        g = rgb_to_grayscale(rgba[..., :3])[..., 0]
        return Selection(((g >= low) & (g <= high)).astype(np.float32))

    # ------------------------------------------------------------ операции
    def unite(self, other: "Selection") -> "Selection":
        return Selection(np.maximum(self.mask, other.mask))

    def intersect(self, other: "Selection") -> "Selection":
        return Selection(self.mask * other.mask)

    def subtract(self, other: "Selection") -> "Selection":
        return Selection(np.clip(self.mask - other.mask, 0, 1))

    def invert(self) -> "Selection":
        return Selection(1.0 - self.mask)

    def grow(self, px: int) -> "Selection":
        from scipy.ndimage import binary_dilation
        r = max(1, int(px))
        s = np.ones((r, r), dtype=bool)
        return Selection(
            binary_dilation(self.mask > 0.5, structure=s).astype(np.float32))

    def shrink(self, px: int) -> "Selection":
        from scipy.ndimage import binary_erosion
        r = max(1, int(px))
        s = np.ones((r, r), dtype=bool)
        return Selection(
            binary_erosion(self.mask > 0.5, structure=s).astype(np.float32))

    def feather(self, px: float) -> "Selection":
        from scipy.ndimage import gaussian_filter
        return Selection(
            gaussian_filter(self.mask, max(0.3, float(px) / 2.0)))

    # ------------------------------------------------------------ свойства
    @property
    def area(self) -> int:
        return int((self.mask > 0.5).sum())

    @property
    def bounding_box(self) -> Optional[Tuple[int, int, int, int]]:
        ys, xs = np.where(self.mask > 0.5)
        if not len(xs):
            return None
        return int(xs.min()), int(ys.min()), \
            int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)

    def is_empty(self) -> bool:
        return self.area == 0

    def save_to_alpha(self, doc) -> None:
        """Сохранить выделение в альфа-канал документа (SEL)."""
        if self.mask.shape != (doc.height, doc.width):
            raise ValueError("selection size mismatch")
        doc.selection_channel = self.mask.copy()

    @staticmethod
    def load_from_alpha(doc) -> Optional["Selection"]:
        if doc.selection_channel is None:
            return None
        return Selection(doc.selection_channel.copy())
