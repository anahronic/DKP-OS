# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.compositor — композитинг стека слоёв по областям (тайлы).

Режимы смешивания, прозрачность, растровые маски, маски отсечения, группы с изолированным смешиванием,
обратимые стеки фильтров, векторные и текстовые слои, кадры анимации, корректирующие слои.

Изменения DKP OS (S-30 C5, GS-05):

* ``render(doc, area=…)`` собирает только запрошенную область: пиксели слоёв читаются из тайлов
  (``TiledImage.read``) с учётом смещения слоя, память — по размеру области, а не холста;
* «эффективное изображение» слоя (растр со стеком фильтров, вектор, текст) вычисляется один раз и
  кэшируется тайлами до изменения слоя; фильтры с окрестностью считаются по рамке содержимого с полем,
  фильтры, зависящие от геометрии всего слоя (вихрь, виньетка, пикселизация, шум), — по всему слою;
* корректирующий слой с фильтром окрестности получает область с полем; зависящий от геометрии холста —
  полный холст (честно дороже, но верно);
* линейное смешивание переводит в линейное пространство только читаемую область, а не меняет слои
  документа на время рендера.
"""
from __future__ import annotations

import json
from typing import List, Optional, Tuple

import numpy as np

from .color import composite_rgba, f32_to_u8, linear_to_srgb, srgb_to_linear
from .document import Document, Layer, new_pixels
from .filters import apply_adjustment, apply_filter_stack, stack_margin
from .tiles import TILE, TiledImage

Area = Tuple[int, int, int, int]


# ------------------------------------------------------------------ эффективное изображение слоя
def _stack_key(layer: Layer) -> str:
    return json.dumps(layer.filter_stack or [], sort_keys=True, default=str)


def effective_image(doc: Document, layer: Layer) -> Optional[TiledImage]:
    """Изображение слоя после растеризации (вектор, текст) и стека фильтров, в координатах слоя.
    Кэшируется на слое до изменения его пикселей, стека или содержимого."""
    if layer.kind in ("group", "group_end", "adjustment"):
        return None
    cache = layer.__dict__.get("_fx_cache")
    if layer.kind in ("vector", "text"):
        key = ("payload", json.dumps(layer.payload, sort_keys=True, default=str), doc.width, doc.height,
               _stack_key(layer))
    else:
        if layer.pixels is None:
            return None
        if not layer.filter_stack:
            return layer.pixels
        key = ("fx", frozenset(layer.pixels.tile_identity().items()), _stack_key(layer))
    if cache is not None and cache[0] == key:
        return cache[1]
    if layer.kind in ("vector", "text"):
        from .vector import rasterize_payload_tiled
        img = rasterize_payload_tiled(layer.payload, doc.width, doc.height, layer.kind)
        if img is not None and layer.filter_stack:
            img = _apply_stack_tiled(img, layer.filter_stack)
    else:
        img = _apply_stack_tiled(layer.pixels, layer.filter_stack)
    layer.__dict__["_fx_cache"] = (key, img)
    return img


def _apply_stack_tiled(src: TiledImage, stack) -> TiledImage:
    margin = stack_margin(stack)
    if margin is None:                                    # фильтр зависит от геометрии всего слоя
        x0, y0, w, h = 0, 0, src.width, src.height
    else:
        box = src.bbox()
        if box is None:
            return TiledImage(src.width, src.height, 4)
        bx, by, bw, bh = box
        x0, y0 = max(0, bx - margin), max(0, by - margin)
        w, h = min(src.width, bx + bw + margin) - x0, min(src.height, by + bh + margin) - y0
    out = TiledImage(src.width, src.height, 4)
    region = src.read(x0, y0, w, h)
    out.write(x0, y0, apply_filter_stack(region, stack), notify=False)
    return out


# ------------------------------------------------------------------ чтение области слоя
def _frame_offset(layer: Layer, frame: Optional[int]) -> Tuple[int, int]:
    fr = (layer.anim or {}).get(str(frame)) if frame is not None else None
    return (int(fr.get("offset_x", 0)), int(fr.get("offset_y", 0))) if fr else (0, 0)


def _layer_rgba(doc: Document, layer: Layer, frame: Optional[int], area: Area) -> Optional[np.ndarray]:
    """RGBA слоя в области ``area`` холста (память — только под область)."""
    if layer.kind in ("group", "adjustment", "group_end"):
        return None
    if layer.instance_of:
        src = doc.layer(layer.instance_of)
        if src is not None and src is not layer:
            if src.kind == "group":
                return _render_layers(doc, doc.group_children(src), frame, area)
            return _layer_rgba(doc, src, frame, area)
    img = effective_image(doc, layer)
    if img is None:
        return None
    fx, fy = _frame_offset(layer, frame)
    ax, ay, aw, ah = area
    if layer.kind in ("vector", "text"):
        ox, oy = layer.offset_x + fx, layer.offset_y + fy
    else:
        ox, oy = layer.offset_x + fx, layer.offset_y + fy
    return img.read(ax - ox, ay - oy, aw, ah)


def _apply_mask(rgba: np.ndarray, layer: Layer, area: Area) -> np.ndarray:
    if layer.mask is None or not layer.mask_enabled:
        return rgba
    x, y, w, h = area
    m = layer.mask.read(x, y, w, h)[..., 0] if isinstance(layer.mask, TiledImage) else \
        np.asarray(layer.mask, dtype=np.float32)[y:y + h, x:x + w]
    if m.shape[:2] != rgba.shape[:2]:
        m = _resample_nn(m, rgba.shape[1], rgba.shape[0])
    return np.concatenate([rgba[..., :3], rgba[..., 3:4] * m[..., None]], axis=-1)


def _resample_nn(arr, w, h):
    """Быстрый nearest-ресемплинг одного канала или RGBA."""
    ys = (np.arange(h) * max(0, arr.shape[0] - 1) / max(1, h - 1)).astype(int) \
        if arr.shape[0] else np.zeros(h, dtype=int)
    xs = (np.arange(w) * max(0, arr.shape[1] - 1) / max(1, w - 1)).astype(int) \
        if arr.shape[1] else np.zeros(w, dtype=int)
    return arr[np.ix_(ys, xs)]


def _render_layers(doc: Document, layers: List[Layer], frame: Optional[int], area: Area,
                   linear: bool = False) -> np.ndarray:
    """Композитинг списка слоёв в области (внутри группы — изолированное смешивание)."""
    x, y, w, h = area
    base = np.zeros((h, w, 4), dtype=np.float32)
    i, n = 0, len(layers)
    while i < n:
        layer = layers[i]
        i += 1
        if layer.kind == "group_end":
            continue
        if layer.kind == "group":
            children, depth, j = [], 0, i
            while j < n:
                if layers[j].kind == "group":
                    depth += 1
                elif layers[j].kind == "group_end":
                    if depth == 0:
                        break
                    depth -= 1
                children.append(layers[j])
                j += 1
            i = j + 1 if j < n else j
            if not layer.visible:
                continue
            inner = _render_layers(doc, children, frame, area, linear)
            base = composite_rgba(base, inner, layer.opacity, layer.blend)
            continue
        if not layer.visible:
            continue
        if layer.kind == "adjustment" and layer.payload:
            base = apply_adjustment(base, layer.payload)
            continue
        rgba = _layer_rgba(doc, layer, frame, area)
        if rgba is None:
            continue
        if linear:
            rgba = np.concatenate([srgb_to_linear(rgba[..., :3]), rgba[..., 3:4]], axis=-1).astype(np.float32)
        rgba = _apply_mask(rgba, layer, area)
        if layer.clip_to_below:
            rgba = np.concatenate([rgba[..., :3], rgba[..., 3:4] * base[..., 3:4]], axis=-1)
        base = composite_rgba(base, rgba, layer.opacity * layer.fill_opacity, layer.blend)
    return base


def _adjustment_margin(doc: Document) -> Optional[int]:
    """Поле области для корректирующих слоёв: 0 — точечные, N — окрестность, None — весь холст."""
    margin = 0
    for l in doc.layers:
        if l.kind == "adjustment" and l.visible and l.payload:
            m = stack_margin([{"op": l.payload.get("op"), "params": l.payload.get("params", {})}])
            if m is None:
                return None
            margin = max(margin, m)
    return margin


def render(doc: Document, frame: Optional[int] = None, area: Optional[Area] = None,
           gamma_correct: Optional[bool] = None) -> np.ndarray:
    """Рендер документа или области -> float32 RGBA [0,1].

    gamma_correct: смешивание в линейном пространстве (если None — настройка документа doc.linear_blend).
    """
    linear = doc.linear_blend if gamma_correct is None else gamma_correct
    full = (0, 0, doc.width, doc.height)
    if area is None:
        area = full
    ax, ay, aw, ah = (int(v) for v in area)
    if aw <= 0 or ah <= 0:
        return np.zeros((max(0, ah), max(0, aw), 4), dtype=np.float32)
    margin = _adjustment_margin(doc)
    if margin is None:
        big = full
    elif margin:
        bx, by = max(0, ax - margin), max(0, ay - margin)
        big = (bx, by, min(doc.width, ax + aw + margin) - bx, min(doc.height, ay + ah + margin) - by)
    else:
        big = (ax, ay, aw, ah)
    out = _render_layers(doc, doc.layers, frame, big, linear)
    if big != (ax, ay, aw, ah):
        crop = np.zeros((ah, aw, 4), dtype=np.float32)
        sx0, sy0 = max(ax, big[0]), max(ay, big[1])
        sx1, sy1 = min(ax + aw, big[0] + big[2]), min(ay + ah, big[1] + big[3])
        if sx1 > sx0 and sy1 > sy0:
            crop[sy0 - ay:sy1 - ay, sx0 - ax:sx1 - ax] = out[sy0 - big[1]:sy1 - big[1], sx0 - big[0]:sx1 - big[0]]
        out = crop
    if linear:
        out[..., :3] = np.clip(linear_to_srgb(out[..., :3]), 0, 1)
    return out


def render_u8(doc: Document, **kw) -> np.ndarray:
    return f32_to_u8(render(doc, **kw))


def render_tiles(doc: Document, frame: Optional[int] = None):
    """Полный рендер полосами по тайлу: (y, полоса float32 RGBA) — потоковый экспорт без кадра целиком."""
    for y in range(0, doc.height, TILE):
        yield y, render(doc, frame=frame, area=(0, y, doc.width, min(TILE, doc.height - y)))


def thumbnail(doc: Document, size: int = 256) -> np.ndarray:
    from PIL import Image
    s = min(size / doc.width, size / doc.height, 1.0)
    nw, nh = max(1, int(doc.width * s)), max(1, int(doc.height * s))
    out = Image.new("RGBA", (nw, nh))
    for y, band in render_tiles(doc):
        part = Image.fromarray(f32_to_u8(band), "RGBA")
        bh = max(1, int(round(band.shape[0] * s)))
        out.paste(part.resize((nw, bh), Image.LANCZOS), (0, int(round(y * s))))
    return np.asarray(out)


class DirtyTracker:
    """Изменённые области: объединение прямоугольников (для экрана — по тайлам, см. studio)."""

    def __init__(self, width: int, height: int):
        self.width, self.height = width, height
        self.dirty: Optional[Area] = None
        self.full_invalidations = 0

    def mark(self, x: int, y: int, w: int = 1, h: int = 1) -> None:
        if self.dirty is None:
            self.dirty = (x, y, w, h)
        else:
            dx, dy, dw, dh = self.dirty
            x0, y0 = min(dx, x), min(dy, y)
            x1 = max(dx + dw, x + w)
            y1 = max(dy + dh, y + h)
            self.dirty = (x0, y0, x1 - x0, y1 - y0)

    def mark_all(self) -> None:
        self.dirty = (0, 0, self.width, self.height)
        self.full_invalidations += 1

    def take(self) -> Optional[Area]:
        d = self.dirty
        self.dirty = None
        return d

    @property
    def is_dirty(self) -> bool:
        return self.dirty is not None


__all__ = ["render", "render_u8", "render_tiles", "thumbnail", "effective_image", "DirtyTracker", "new_pixels"]
