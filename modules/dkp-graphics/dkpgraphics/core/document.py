# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.document — модель документа и слоёв.

Внутреннее представление: numpy RGBA float32 в [0,1] (straight alpha) —
единая модель для 8-бит (конвертация на входе/выходе), 16-бит и float
(например, EXR/HDRI).  Документ хранит версию формата, dpi, профиль
(по имени), историю правок (journal), анимационные метаданные.

Слои (LAY): raster, vector, text, group (вложенные, изолированное
смешивание), adjustment (обратимые корректировки), связанные (linked)
внешние файлы и «умные» экземпляры (instance — использует источник группы
и повторно используемые объекты; замена источника обновляет экземпляры).
"""
from __future__ import annotations

import copy
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from .tiles import TILE, TiledImage, as_tiled

FORMAT_VERSION = 4   # нативный формат .dkpg (миграции в io/native.py); 4 — тайлы, без pickle (DKP OS)

# атрибуты слоя, изменение которых меняет изображение (перерисовка области слоя)
_RENDER_ATTRS = frozenset({"visible", "opacity", "fill_opacity", "blend", "clip_to_below", "mask_enabled",
                           "offset_x", "offset_y", "payload", "filter_stack", "anim", "kind", "instance_of"})


def new_layer_pixels(w: int, h: int, fill=(0, 0, 0, 0)) -> TiledImage:
    """Пиксели нового растрового слоя: тайлы; сплошная заливка не занимает памяти под пиксели."""
    return TiledImage.filled(w, h, tuple(fill), 4)


def diff_tile_rects(old, new):
    """Прямоугольники тайлов, различающихся у двух изображений (по идентичности неизменяемых тайлов)."""
    if old is None or new is None or not isinstance(old, TiledImage) or not isinstance(new, TiledImage):
        return None
    if (old.width, old.height) != (new.width, new.height):
        return None
    a, b = old.tile_identity(), new.tile_identity()
    keys = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    return [(tx * TILE, ty * TILE, TILE, TILE) for tx, ty in keys]


def new_pixels(w: int, h: int, fill=(0, 0, 0, 0)) -> np.ndarray:
    px = np.zeros((h, w, 4), dtype=np.float32)
    if fill != (0, 0, 0, 0):
        px[..., 0], px[..., 1], px[..., 2], px[..., 3] = fill
    return px


@dataclass
class Layer:
    """Базовый слой.  kind: raster | vector | text | group | adjustment."""
    layer_id: str
    name: str = "Layer"
    kind: str = "raster"
    visible: bool = True
    opacity: float = 1.0            # 0..1 (влияет на итог)
    fill_opacity: float = 1.0       # раздельная прозрачность заливки
    blend: str = "normal"           # dkpgraphics.core.color.BLEND_MODES
    clip_to_below: bool = False     # маска отсечения (clipping mask)
    locked: bool = False
    # содержимое растровых слоёв (float32 RGBA [0,1]); None у group
    pixels: Optional[np.ndarray] = None
    # растровая маска (float32 single-channel [0,1]); None — маски нет
    mask: Optional[np.ndarray] = None
    mask_enabled: bool = True
    # смещение содержимого на холсте (GEO)
    offset_x: int = 0
    offset_y: int = 0
    # векторное/текстовое содержимое (сериализуемые словари — см. vector.py/text.py)
    payload: Optional[dict] = None
    # обратимый стек фильтров (FX): [{op, params, mask?, enabled}]
    filter_stack: List[dict] = field(default_factory=list)
    # анимация (ANI): {frames: {n: {visible, offset_x, offset_y, opacity}}}
    anim: Dict[str, dict] = field(default_factory=dict)
    # родительская группа (None для корневых) — вычисляется при обходе
    parent_id: Optional[str] = None
    # linked: внешний ресурс (путь + хеш) — источник не встраивается
    linked_path: Optional[str] = None
    # instance: «умный» экземпляр другого слоя/группы (замена источника
    # обновляет все экземпляры, LAY-контроль)
    instance_of: Optional[str] = None
    tags: List[str] = field(default_factory=list)

    # ---------------------------------------------------------------- тайлы (DKP OS)
    def __setattr__(self, name, value):
        if name in ("pixels", "mask"):
            value = as_tiled(value, 4 if name == "pixels" else 1)
            old = self.__dict__.get(name)
            object.__setattr__(self, name, value)
            if value is not None:
                value.listener = self._pixels_dirty if name == "pixels" else self._mask_dirty
            if old is not value:
                rects = diff_tile_rects(old, value)
                if rects is None:
                    self._notify_all()
                else:
                    sink = self.__dict__.get("_doc_sink")
                    for r in rects:
                        if sink is not None:
                            sink(self, *(self._to_canvas(*r) if name == "pixels" else r))
            self.__dict__.pop("_fx_cache", None)
            return
        object.__setattr__(self, name, value)
        if name in _RENDER_ATTRS:
            self.__dict__.pop("_fx_cache", None)
            self._notify_all()

    def _to_canvas(self, x, y, w, h):
        return x + int(self.__dict__.get("offset_x", 0)), y + int(self.__dict__.get("offset_y", 0)), w, h

    def _pixels_dirty(self, x, y, w, h):
        self.__dict__.pop("_fx_cache", None)
        sink = self.__dict__.get("_doc_sink")
        if sink is not None:
            sink(self, *self._to_canvas(x, y, w, h))

    def _mask_dirty(self, x, y, w, h):
        sink = self.__dict__.get("_doc_sink")
        if sink is not None:
            sink(self, x, y, w, h)

    def _notify_all(self):
        sink = self.__dict__.get("_doc_sink")
        if sink is not None:
            sink(self, None, None, None, None)

    def __deepcopy__(self, memo):
        new = object.__new__(type(self))
        for k, v in self.__dict__.items():
            if k.startswith("_"):
                continue                      # служебные ссылки (документ, кэш) не копируются
            if k in ("pixels", "mask"):
                object.__setattr__(new, k, None if v is None else v.snapshot())
            else:
                object.__setattr__(new, k, copy.deepcopy(v, memo))
        for k in ("pixels", "mask"):
            img = new.__dict__.get(k)
            if img is not None:
                img.listener = new._pixels_dirty if k == "pixels" else new._mask_dirty
        return new

    # ---------------------------------------------------------------- api
    def duplicate(self, new_id: Optional[str] = None) -> "Layer":
        d = copy.deepcopy(self)
        d.layer_id = new_id or f"L-{uuid.uuid4().hex[:10]}"
        return d

    def snapshot(self) -> "Layer":
        return copy.deepcopy(self)

    def restore(self, snap: "Layer") -> None:
        dup = copy.deepcopy(snap)
        for k, v in dup.__dict__.items():
            if not k.startswith("_"):
                setattr(self, k, v)

    def as_meta(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()
             if k not in ("pixels", "mask", "parent_id") and not k.startswith("_")}
        if self.pixels is not None:
            d["pixels_shape"] = list(self.pixels.shape)
        return d


class Document:
    """Холст + дерево слоёв + метаданные проекта."""

    def __init__(self, width: int, height: int, name: str = "Untitled",
                 dpi: float = 96.0, profile: str = "sRGB",
                 linear_blend: bool = False):
        if width < 1 or height < 1:
            raise ValueError("canvas size must be positive")
        if width > 100_000 or height > 100_000:
            raise ValueError("canvas too large (limit 100000px per side)")
        self.width = int(width)
        self.height = int(height)
        self.name = name
        self.dpi = float(dpi)
        self.profile = profile               # имя ICC-профиля (см. CLR)
        self.linear_blend = bool(linear_blend)
        self.format_version = FORMAT_VERSION
        self.layers: List[Layer] = []        # плоский список, порядок = z
        self.guides: List[dict] = []         # WRK/DOC: направляющие
        self.notes: List[dict] = []           # DOC: заметки-аннотации
        self.selection_channel: Optional[np.ndarray] = None  # сохранённая альфа
        self.journal: List[dict] = []         # журнал правок (recovery)
        # слушатели изменённых областей холста: fn(x, y, w, h); None — весь холст (DKP OS, тайловый экран)
        self.region_listeners: List = []
        self.saved_path: Optional[str] = None
        self.dirty = False
        self.created_at = time.time()
        # R1.3: устойчивый идентификатор восстановления (UUID; переживает
        # сохранение/переоткрытие — см. io/native.py RecoveryManager)
        self.recovery_id: str = f"R-{uuid.uuid4().hex[:12]}"
        # R1.3: монотонный счётчик правок — маркер «изменялось ли во время
        # записи» (edit-during-save)
        self.edit_serial: int = 0
        # ANI: {fps, frame_count, onion_skin}
        self.animation = {"fps": 12, "frame_count": 1, "onion_skin": True}

    # ---------------------------------------------------------------- слои
    def add_layer(self, layer: Layer, index: Optional[int] = None) -> Layer:
        if index is None:
            index = len(self.layers)
        self.layers.insert(index, layer)
        object.__setattr__(layer, "_doc_sink", self._layer_region)
        self._touch(f"add_layer:{layer.name}")
        self.notify_region(None)
        return layer

    def _layer_region(self, layer, x, y, w, h) -> None:
        if x is None:
            self.notify_region(None)
        else:
            self.notify_region((x, y, w, h))

    def notify_region(self, rect) -> None:
        """Сообщить слушателям об изменении области холста (None — весь холст)."""
        for fn in list(self.region_listeners):
            fn(rect)

    def new_raster(self, name: str = "Слой", fill=None) -> Layer:
        l = Layer(layer_id=f"L-{uuid.uuid4().hex[:10]}", name=name,
                  kind="raster", pixels=new_layer_pixels(self.width, self.height,
                                                        fill or (0, 0, 0, 0)))
        return self.add_layer(l)

    def remove_layer(self, layer_id: str) -> Optional[Layer]:
        for i, l in enumerate(self.layers):
            if l.layer_id == layer_id:
                self._touch(f"remove_layer:{layer_id}")
                removed = self.layers.pop(i)
                removed.__dict__.pop("_doc_sink", None)
                self.notify_region(None)
                return removed
        return None

    def layer(self, layer_id: str) -> Optional[Layer]:
        for l in self.layers:
            if l.layer_id == layer_id:
                return l
        return None

    def reorder(self, layer_id: str, new_index: int) -> None:
        l = self.remove_layer(layer_id)
        if l is not None:
            self.add_layer(l, max(0, min(new_index, len(self.layers))))
            self._touch("reorder")

    # группы: плоский список с parent_id; дети хранятся подряд за группой
    def group_children(self, group: Layer) -> List[Layer]:
        out, depth = [], 0
        started = False
        for l in self.layers:
            if l is group:
                started = True
                continue
            if started:
                if l.kind == "group_end":
                    if depth == 0:
                        break
                    depth -= 1
                elif l.kind == "group":
                    depth += 1
                out.append(l)
        return out

    # ---------------------------------------------------------------- прочее
    def _touch(self, action: str) -> None:
        self.dirty = True
        self.edit_serial += 1
        self.journal.append({"ts": time.time(), "action": action})
        if len(self.journal) > 10_000:
            self.journal = self.journal[-5000:]

    def journal_marker(self) -> int:
        """Маркер состояния правок: меняется при каждой правке (R1.3)."""
        return self.edit_serial

    def resize_canvas(self, w: int, h: int, anchor: str = "center",
                      fill=(0, 0, 0, 0)) -> None:
        """Расширить/сузить холст с якорем (top-left|center|bottom-right). Слои переносятся по тайлам полосами
        высотой в тайл (DKP OS: без плотной копии холста; прежняя версия обрезала содержимое неверно)."""
        dx = {"left": 0, "center": (w - self.width) // 2,
              "right": w - self.width}[anchor.split("-")[-1]]
        dy = {"top": 0, "center": (h - self.height) // 2,
              "bottom": h - self.height}[anchor.split("-")[0]]
        for l in self.layers:
            if l.pixels is not None:
                src, x0, y0 = l.pixels, l.offset_x + dx, l.offset_y + dy
                placed = TiledImage(w, h, 4)
                for sy in range(0, src.height, TILE):
                    band_h = min(TILE, src.height - sy)
                    band = src.read(0, sy, src.width, band_h)
                    if band.any():
                        placed.write(x0, y0 + sy, band, notify=False)
                l.offset_x, l.offset_y = 0, 0
                l.pixels = placed
            if l.mask is not None:
                src, placed = l.mask, TiledImage(w, h, 1)
                for sy in range(0, src.height, TILE):
                    band = src.read(0, sy, src.width, min(TILE, src.height - sy))
                    if band.any():
                        placed.write(dx, dy + sy, band, notify=False)
                l.mask = placed
        self.width, self.height = int(w), int(h)
        self._touch("resize_canvas")
        self.notify_region(None)

    def summary(self) -> dict:
        return {
            "name": self.name, "width": self.width, "height": self.height,
            "dpi": self.dpi, "profile": self.profile,
            "layers": len(self.layers), "format_version": self.format_version,
            "dirty": self.dirty, "recovery_id": self.recovery_id,
        }
