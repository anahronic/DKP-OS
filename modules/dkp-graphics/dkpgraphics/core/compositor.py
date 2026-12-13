"""dkpgraphics.core.compositor — вычислительный граф композитинга.

Рендер стека слоёв: режимы смешивания, прозрачность, растровые маски,
маски отсечения (clipping), группы с изоляцией смешивания, обратимые
стеки фильтров, растеризация векторных/текстовых слоёв, кадры анимации.

Оптимизация: dirty-области (перерисовка только изменённого
прямоугольника), тайловый кэш не нужен для базового пути — композитинг
векторизован numpy и на эталонных проектах укладывается в бюджет
(см. benchmarks/).  Прогрессивный предпросмотр: render(area=…) для
быстрой отрисовки видимой области при полном рендере в фоне.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from .color import (BLEND_MODES, composite_rgba, f32_to_u8,
                    linear_to_srgb, srgb_to_linear)
from .document import Document, Layer, new_pixels
from .filters import apply_filter_stack


def _layer_rgba(doc: Document, layer: Layer, frame: Optional[int],
                area: Optional[Tuple[int, int, int, int]]) -> Optional[np.ndarray]:
    """Собрать RGBA-содержимое слоя в координатах холста (или области
    рендера — viewport); память выделяется только под область."""
    if layer.kind in ("group", "adjustment"):
        return None
    if layer.instance_of:
        src = doc.layer(layer.instance_of)
        if src is not None and src is not layer:
            src_rgba = _layer_rgba(doc, src, frame, area)
            if src_rgba is None and src.kind == "group":
                src_rgba = _render_layers(doc, doc.group_children(src),
                                          frame, area)
            if src_rgba is not None:
                return src_rgba
    if layer.kind in ("vector", "text"):
        from .vector import rasterize_payload
        rgba = rasterize_payload(layer.payload, doc.width, doc.height,
                                 layer.kind)
        if rgba is None:
            return None
    else:
        if layer.pixels is None:
            return None
        rgba = layer.pixels.astype(np.float32, copy=True)
    # кадровые параметры анимации (ANI)
    fr = (layer.anim or {}).get(str(frame)) if frame is not None else None
    if fr:
        rgba = np.roll(rgba, (fr.get("offset_y", 0), fr.get("offset_x", 0)),
                       axis=(0, 1))
    # область рендера
    ax = ay = 0
    aw, ah = doc.width, doc.height
    if area is not None:
        ax, ay, aw, ah = area
    # смещение слоя (GEO): пересечение ректа слоя с областью рендера
    if layer.offset_x or layer.offset_y:
        lx0 = max(layer.offset_x, ax)
        ly0 = max(layer.offset_y, ay)
        lx1 = min(layer.offset_x + rgba.shape[1], ax + aw)
        ly1 = min(layer.offset_y + rgba.shape[0], ay + ah)
        placed = new_pixels(aw, ah)
        if lx1 > lx0 and ly1 > ly0:
            placed[ly0 - ay:ly1 - ay, lx0 - ax:lx1 - ax] = rgba[
                ly0 - layer.offset_y:ly1 - layer.offset_y,
                lx0 - layer.offset_x:lx1 - layer.offset_x]
        rgba = placed
    elif rgba.shape[:2] == (doc.height, doc.width):
        if area is not None:
            rgba = rgba[ay:ay + ah, ax:ax + aw]
    else:
        # слой нестандартного размера без смещения: обрезка по холсту/
        # области с размещением от (0,0)
        placed = new_pixels(aw, ah)
        hh = min(rgba.shape[0], ah)
        ww = min(rgba.shape[1], aw)
        placed[:hh, :ww] = rgba[:hh, :ww]
        rgba = placed
    # обратимый стек фильтров (FX)
    if layer.filter_stack:
        rgba = apply_filter_stack(rgba, layer.filter_stack)
    return rgba


def _apply_mask(rgba: np.ndarray, layer: Layer,
                area: Optional[Tuple[int, int, int, int]]) -> np.ndarray:
    if layer.mask is None or not layer.mask_enabled:
        return rgba
    m = layer.mask
    if area is not None:
        x, y, w, h = area
        m = m[y:y + h, x:x + w]
    if m.shape[:2] != rgba.shape[:2]:
        # маска другого размера — ресемплируем билинейно
        m = _resample_nn(m, rgba.shape[1], rgba.shape[0])
    return np.concatenate([rgba[..., :3], rgba[..., 3:4] * m[..., None]],
                          axis=-1)


def _resample_nn(arr, w, h):
    """Быстрый nearest-ресемплинг одного канала или RGBA."""
    ys = (np.arange(h) * max(0, arr.shape[0] - 1) / max(1, h - 1)).astype(int) \
        if arr.shape[0] else np.zeros(h, dtype=int)
    xs = (np.arange(w) * max(0, arr.shape[1] - 1) / max(1, w - 1)).astype(int) \
        if arr.shape[1] else np.zeros(w, dtype=int)
    return arr[np.ix_(ys, xs)]


def _render_layers(doc: Document, layers: List[Layer],
                   frame: Optional[int],
                   area: Optional[Tuple[int, int, int, int]]) -> np.ndarray:
    """Композитинг списка слоёв (внутри группы — изолированное
    смешивание)."""
    W, H = doc.width, doc.height
    if area is not None:
        x, y, w, h = area
        base = np.zeros((h, w, 4), dtype=np.float32)
    else:
        x = y = 0
        w, h = W, H
        base = np.zeros((H, W, 4), dtype=np.float32)
    # обработка снизу вверх (layers[0] — нижний)
    i = 0
    n = len(layers)
    while i < n:
        layer = layers[i]
        i += 1
        if layer.kind == "group_end":
            continue
        if not layer.visible:
            continue   # дети групп обрабатываются внутри группы
        # группа: собрать детей (до парного group_end) и отрисовать
        # рекурсивно — изолированное смешивание (LAY)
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
            inner = _render_layers(doc, children, frame, area)
            base = composite_rgba(base, inner, layer.opacity, layer.blend)
            continue
        # adjustment: применить к backdrop (не добавлять слой)
        if layer.kind == "adjustment" and layer.payload:
            from .filters import apply_adjustment
            base = apply_adjustment(base, layer.payload)
            continue
        rgba = _layer_rgba(doc, layer, frame, area)
        if rgba is None:
            continue
        rgba = _apply_mask(rgba, layer, area)
        # маска отсечения: клип к базовой альфе слоёв ниже
        if layer.clip_to_below:
            clip_a = base[..., 3:4]
            rgba = np.concatenate(
                [rgba[..., :3], rgba[..., 3:4] * clip_a], axis=-1)
        base = composite_rgba(base, rgba, layer.opacity * layer.fill_opacity,
                              layer.blend)
    return base


def render(doc: Document, frame: Optional[int] = None,
           area: Optional[Tuple[int, int, int, int]] = None,
           gamma_correct: Optional[bool] = None) -> np.ndarray:
    """Полный рендер документа -> float32 RGBA [0,1].

    gamma_correct: смешивание в линейном пространстве (если None —
    настройка документа doc.linear_blend).
    """
    linear = doc.linear_blend if gamma_correct is None else gamma_correct
    if not linear:
        return _render_layers(doc, doc.layers, frame, area)
    # линейный путь: переводим в линейное, мешаем, возвращаем в гамму
    for l in doc.layers:
        if l.pixels is not None:
            l.pixels[..., :3] = srgb_to_linear(l.pixels[..., :3])
    try:
        out = _render_layers(doc, doc.layers, frame, area)
    finally:
        for l in doc.layers:
            if l.pixels is not None:
                l.pixels[..., :3] = np.clip(linear_to_srgb(l.pixels[..., :3]), 0, 1)
    out[..., :3] = np.clip(linear_to_srgb(out[..., :3]), 0, 1)
    return out


def render_u8(doc: Document, **kw) -> np.ndarray:
    return f32_to_u8(render(doc, **kw))


def thumbnail(doc: Document, size: int = 256) -> np.ndarray:
    im = render_u8(doc)
    h, w = im.shape[:2]
    s = min(size / w, size / h)
    nw, nh = max(1, int(w * s)), max(1, int(h * s))
    from PIL import Image
    pil = Image.fromarray(im, "RGBA")
    pil = pil.resize((nw, nh), Image.LANCZOS)
    return np.asarray(pil)


class DirtyTracker:
    """Грязные области: композитор перерисовывает только изменённые
    прямоугольники; объединение прямоугольников — bounding box."""

    def __init__(self, width: int, height: int):
        self.width, self.height = width, height
        self.dirty: Optional[Tuple[int, int, int, int]] = None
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

    def take(self) -> Optional[Tuple[int, int, int, int]]:
        d = self.dirty
        self.dirty = None
        return d

    @property
    def is_dirty(self) -> bool:
        return self.dirty is not None
