# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.tiles — тайловое хранение пикселей (S-30 C5, GS-05).

``TiledImage`` заменяет плотный массив слоя (H×W×C float32):

* **Тайлы 256×256.** Хранятся только непустые; полностью прозрачный тайл не хранится; тайл сплошного цвета
  хранится одним значением (заливка фона 20 000 × 20 000 не занимает памяти под пиксели).
* **Неизменяемые тайлы, копирование при записи.** Запись заменяет затронутые тайлы новыми; снимок
  (``snapshot``, ``copy.deepcopy``) делит тайлы с оригиналом — история правок хранит только изменённые тайлы,
  а не кадры целиком.
* **Чтение области** (``read``) собирает плотный массив только под запрошенный прямоугольник; композитор и
  экран работают по видимой области.
* **Бюджет памяти и выгрузка на диск** (``TileCache``): сверх бюджета давно не использованные тайлы
  записываются в каталог кэша (NPY, ``allow_pickle=False``) и читаются обратно при обращении. Каталог задаёт
  хост (одобренный каталог данных модуля); без каталога выгрузки нет.
* **Изменённые области**: каждая запись сообщает прямоугольник слушателю (документ → перерисовка только
  изменённых тайлов экрана).

Совместимость с кодом, написанным для плотных массивов: ``shape``, ``dtype``, срезы ``[y0:y1, x0:x1]``
(чтение и запись области — быстрый путь), прочие индексы — через плотную копию (медленно, но верно),
``__array__`` для функций numpy, ``copy()``.
"""
from __future__ import annotations

import collections
import copy as _copy
import itertools
import os
import threading
import uuid
import weakref
from typing import Callable, Dict, Iterator, Optional, Tuple

import numpy as np

TILE = 256
_ids = itertools.count(1)


class TileCache:
    """Учёт тайлов в памяти и выгрузка на диск сверх бюджета (общий для всех документов процесса)."""

    def __init__(self, budget_bytes: int = 2 * 1024 ** 3, spill_dir: Optional[str] = None):
        self.budget = int(budget_bytes)
        self.spill_dir = spill_dir
        self._lru: "collections.OrderedDict[int, weakref.ref]" = collections.OrderedDict()
        self._lock = threading.RLock()
        self.resident_bytes = 0
        self.peak_resident = 0
        self.spilled_bytes = 0
        self.spills = 0
        self.loads = 0

    def configure(self, budget_bytes: Optional[int] = None, spill_dir: Optional[str] = None) -> None:
        with self._lock:
            if budget_bytes is not None:
                self.budget = int(budget_bytes)
            if spill_dir is not None:
                os.makedirs(spill_dir, exist_ok=True)
                self.spill_dir = spill_dir
            self._enforce()

    def stats(self) -> dict:
        with self._lock:
            return {"budget": self.budget, "resident_bytes": self.resident_bytes, "peak_resident": self.peak_resident,
                    "spilled_bytes": self.spilled_bytes, "spills": self.spills, "loads": self.loads,
                    "tiles_resident": len(self._lru), "spill_dir": self.spill_dir}

    # вызываются Tile
    def _added(self, tile: "Tile") -> None:
        with self._lock:
            self._lru[tile.id] = weakref.ref(tile)
            self.resident_bytes += tile.nbytes
            self.peak_resident = max(self.peak_resident, self.resident_bytes)
            self._enforce(keep=tile.id)

    def _touched(self, tile: "Tile") -> None:
        with self._lock:
            if tile.id in self._lru:
                self._lru.move_to_end(tile.id)

    def _released(self, tile_id: int, nbytes: int, resident: bool, path: Optional[str]) -> None:
        with self._lock:
            if resident and self._lru.pop(tile_id, None) is not None:
                self.resident_bytes -= nbytes
            if path:
                self.spilled_bytes -= nbytes
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def _enforce(self, keep: Optional[int] = None) -> None:
        if self.spill_dir is None:
            return
        while self.resident_bytes > self.budget and self._lru:
            tid, ref = next(iter(self._lru.items()))
            if tid == keep:
                if len(self._lru) == 1:
                    return
                self._lru.move_to_end(tid)
                continue
            tile = ref()
            self._lru.pop(tid)
            if tile is None:
                continue
            tile._spill(self.spill_dir)
            self.resident_bytes -= tile.nbytes
            self.spilled_bytes += tile.nbytes
            self.spills += 1


CACHE = TileCache()


class Tile:
    """Неизменяемый тайл TILE×TILE×C float32: массив в памяти, файл выгрузки или одно значение цвета."""
    __slots__ = ("id", "_arr", "_path", "const", "channels", "nbytes", "__weakref__", "_fin")

    def __init__(self, arr: Optional[np.ndarray] = None, const=None, channels: int = 4):
        self.id = next(_ids)
        self._path = None
        self.channels = channels
        if const is not None:
            self._arr, self.const, self.nbytes = None, tuple(float(c) for c in const), 0
            self._fin = None
            return
        arr = np.ascontiguousarray(arr, dtype=np.float32)
        arr.setflags(write=False)
        self._arr, self.const, self.nbytes = arr, None, arr.nbytes
        CACHE._added(self)
        self._fin = weakref.finalize(self, Tile._finalize, self.id, self.nbytes, [True], [None])

    @staticmethod
    def _finalize(tile_id, nbytes, resident, path):
        CACHE._released(tile_id, nbytes, resident[0], path[0])

    def data(self) -> np.ndarray:
        """Массив тайла (только чтение)."""
        if self.const is not None:
            return np.broadcast_to(np.asarray(self.const, dtype=np.float32), (TILE, TILE, self.channels))
        with CACHE._lock:
            return self._load()

    def data_writable(self) -> np.ndarray:
        """Массив для изменения на месте — только тайлом, которым владеет одно изображение (см. ``_owned``).
        Вызывать под ``CACHE._lock``."""
        arr = self._load()
        arr.setflags(write=True)
        return arr

    def freeze(self) -> None:
        if self._arr is not None:
            self._arr.setflags(write=False)

    def _load(self) -> np.ndarray:
        arr = self._arr
        if arr is None:
            arr = np.load(self._path, allow_pickle=False)
            if arr.dtype != np.float32 or arr.shape != (TILE, TILE, self.channels):
                raise ValueError("файл выгрузки тайла повреждён")
            arr.setflags(write=False)
            self._arr = arr
            CACHE.loads += 1
            CACHE._added(self)
            self._fin.detach()
            old_path, self._path = self._path, None
            self._fin = weakref.finalize(self, Tile._finalize, self.id, self.nbytes, [True], [None])
            try:
                os.remove(old_path)
            except OSError:
                pass
            with CACHE._lock:
                CACHE.spilled_bytes -= self.nbytes
        else:
            CACHE._touched(self)
        return arr

    def _spill(self, folder: str) -> None:
        path = os.path.join(folder, f"t{uuid.uuid4().hex}.npy")
        np.save(path, self._arr, allow_pickle=False)
        self._arr, self._path = None, path
        self._fin.detach()
        self._fin = weakref.finalize(self, Tile._finalize, self.id, self.nbytes, [False], [path])

    @property
    def resident(self) -> bool:
        return self.const is not None or self._arr is not None


def _is_const(block: np.ndarray):
    first = block[0, 0]
    if np.all(block == first):
        return tuple(float(v) for v in first)
    return None


class TiledImage:
    """Изображение H×W×C (float32) из тайлов. См. описание модуля."""

    def __init__(self, width: int, height: int, channels: int = 4):
        if width < 0 or height < 0 or channels not in (1, 4):
            raise ValueError("недопустимый размер или число каналов")
        self.width, self.height, self.channels = int(width), int(height), int(channels)
        self._tiles: Dict[Tuple[int, int], Tile] = {}
        # тайлы, созданные после последнего снимка: принадлежат только этому изображению, меняются на месте
        self._owned: set = set()
        self.listener: Optional[Callable[[int, int, int, int], None]] = None

    # ------------------------------------------------------------------ совместимость с ndarray
    @property
    def shape(self) -> tuple:
        return (self.height, self.width, self.channels) if self.channels > 1 else (self.height, self.width)

    @property
    def dtype(self):
        return np.dtype(np.float32)

    @property
    def ndim(self) -> int:
        return len(self.shape)

    @property
    def size(self) -> int:
        return int(np.prod(self.shape))

    def __len__(self) -> int:
        return self.height

    def __array__(self, dtype=None, copy=None):
        arr = self.to_dense()
        return arr if dtype is None else arr.astype(dtype, copy=False)

    def astype(self, dtype, copy=True):
        return self.to_dense().astype(dtype, copy=False)

    def copy(self) -> "TiledImage":
        return self.snapshot()

    def __deepcopy__(self, memo):
        return self.snapshot()

    def __copy__(self):
        return self.snapshot()

    def __repr__(self):
        return f"TiledImage({self.width}×{self.height}×{self.channels}, тайлов {len(self._tiles)})"

    # ------------------------------------------------------------------ создание
    @classmethod
    def from_dense(cls, arr) -> "TiledImage":
        arr = np.asarray(arr, dtype=np.float32)
        if arr.ndim == 2:
            img = cls(arr.shape[1], arr.shape[0], 1)
            img.write(0, 0, arr[..., None], notify=False)
        elif arr.ndim == 3 and arr.shape[2] in (1, 4):
            img = cls(arr.shape[1], arr.shape[0], arr.shape[2])
            img.write(0, 0, arr, notify=False)
        else:
            raise ValueError(f"ожидался массив H×W×4 или H×W, получен {arr.shape}")
        return img

    @classmethod
    def filled(cls, width: int, height: int, value, channels: int = 4) -> "TiledImage":
        img = cls(width, height, channels)
        value = tuple(float(v) for v in (value if np.ndim(value) else (value,) * channels))
        if any(value):
            img.fill_rect(0, 0, width, height, value, notify=False)
        return img

    def snapshot(self) -> "TiledImage":
        """Копия, делящая тайлы с оригиналом (тайлы неизменяемы — дешёвая копия при записи)."""
        out = TiledImage(self.width, self.height, self.channels)
        out._tiles = dict(self._tiles)
        for key in self._owned:            # теперь тайл общий — только чтение
            t = self._tiles.get(key)
            if t is not None:
                t.freeze()
        self._owned.clear()
        return out

    # ------------------------------------------------------------------ сведения
    @property
    def tile_count(self) -> int:
        return len(self._tiles)

    def tile_keys(self):
        return list(self._tiles.keys())

    def tile(self, tx: int, ty: int) -> Optional[Tile]:
        return self._tiles.get((tx, ty))

    def tile_identity(self) -> Dict[Tuple[int, int], int]:
        """Идентичность тайлов (для сравнения ревизий и проверки копирования при записи)."""
        return {k: t.id for k, t in self._tiles.items()}

    def bbox(self) -> Optional[Tuple[int, int, int, int]]:
        """Охватывающий прямоугольник непустых тайлов (x, y, w, h) или None."""
        if not self._tiles:
            return None
        xs = [k[0] for k in self._tiles]
        ys = [k[1] for k in self._tiles]
        x0, y0 = min(xs) * TILE, min(ys) * TILE
        x1 = min(self.width, (max(xs) + 1) * TILE)
        y1 = min(self.height, (max(ys) + 1) * TILE)
        return x0, y0, x1 - x0, y1 - y0

    def nbytes_resident(self) -> int:
        return sum(t.nbytes for t in self._tiles.values() if t.const is None and t._arr is not None)

    # ------------------------------------------------------------------ чтение и запись областей
    def _clip(self, x, y, w, h):
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(self.width, int(x) + int(w)), min(self.height, int(y) + int(h))
        return x0, y0, x1, y1

    def iter_tiles(self, x: int, y: int, w: int, h: int) -> Iterator[Tuple[int, int, int, int, int, int]]:
        """(tx, ty, x0, y0, x1, y1) — пересечения области с сеткой тайлов (координаты изображения)."""
        x0, y0, x1, y1 = self._clip(x, y, w, h)
        if x1 <= x0 or y1 <= y0:
            return
        for ty in range(y0 // TILE, (y1 - 1) // TILE + 1):
            for tx in range(x0 // TILE, (x1 - 1) // TILE + 1):
                yield (tx, ty, max(x0, tx * TILE), max(y0, ty * TILE),
                       min(x1, (tx + 1) * TILE), min(y1, (ty + 1) * TILE))

    def read(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        """Плотная копия области (h, w, C); за пределами изображения и в пустых тайлах — нули."""
        out = np.zeros((int(h), int(w), self.channels), dtype=np.float32)
        for tx, ty, ax, ay, bx, by in self.iter_tiles(x, y, w, h):
            t = self._tiles.get((tx, ty))
            if t is None:
                continue
            if t.const is not None:
                out[ay - y:by - y, ax - x:bx - x] = t.const
            else:
                out[ay - y:by - y, ax - x:bx - x] = t.data()[ay - ty * TILE:by - ty * TILE,
                                                             ax - tx * TILE:bx - tx * TILE]
        return out

    def _put(self, tx, ty, block: np.ndarray) -> None:
        """Сохранить новый тайл (полный блок TILE×TILE×C) или удалить, если он пуст."""
        key = (tx, ty)
        self._owned.discard(key)
        # пустота и однотонность — только по части тайла внутри изображения (крайние тайлы неполные)
        valid = block[:min(TILE, self.height - ty * TILE), :min(TILE, self.width - tx * TILE)]
        if not valid.any():
            self._tiles.pop(key, None)
            return
        const = _is_const(valid)
        if const is not None:
            self._tiles[key] = Tile(const=const, channels=self.channels)
        else:
            self._tiles[key] = Tile(block, channels=self.channels)
            self._owned.add(key)

    def _base_block(self, tx, ty) -> np.ndarray:
        t = self._tiles.get((tx, ty))
        if t is None:
            return np.zeros((TILE, TILE, self.channels), dtype=np.float32)
        return np.array(t.data(), dtype=np.float32, copy=True)

    def write(self, x: int, y: int, arr: np.ndarray, *, notify: bool = True) -> None:
        """Записать блок ``arr`` (h, w, C) в (x, y); вне изображения — отсекается."""
        arr = np.asarray(arr, dtype=np.float32)
        if arr.ndim == 2:
            arr = arr[..., None]
        if arr.shape[2] != self.channels:
            raise ValueError(f"число каналов {arr.shape[2]} ≠ {self.channels}")
        h, w = arr.shape[:2]
        for tx, ty, ax, ay, bx, by in self.iter_tiles(x, y, w, h):
            src = arr[ay - y:by - y, ax - x:bx - x]
            t = self._tiles.get((tx, ty))
            if t is not None and t.const is None and (tx, ty) in self._owned:
                with CACHE._lock:                  # свой тайл: изменить на месте, без копии
                    t.data_writable()[ay - ty * TILE:by - ty * TILE, ax - tx * TILE:bx - tx * TILE] = src
                continue
            block = self._base_block(tx, ty)
            block[ay - ty * TILE:by - ty * TILE, ax - tx * TILE:bx - tx * TILE] = src
            self._put(tx, ty, block)
        if notify:
            self._notify(x, y, w, h)

    def fill_rect(self, x: int, y: int, w: int, h: int, value, *, notify: bool = True) -> None:
        value = np.asarray(value, dtype=np.float32).reshape(-1)
        if value.size == 1:
            value = np.repeat(value, self.channels)
        for tx, ty, ax, ay, bx, by in self.iter_tiles(x, y, w, h):
            full = (ax == tx * TILE and ay == ty * TILE and bx == min(self.width, (tx + 1) * TILE)
                    and by == min(self.height, (ty + 1) * TILE))
            if full:
                self._owned.discard((tx, ty))
                if value.any():
                    self._tiles[(tx, ty)] = Tile(const=tuple(value), channels=self.channels)
                else:
                    self._tiles.pop((tx, ty), None)
                continue
            block = self._base_block(tx, ty)
            block[ay - ty * TILE:by - ty * TILE, ax - tx * TILE:bx - tx * TILE] = value
            self._put(tx, ty, block)
        if notify:
            self._notify(x, y, w, h)

    def clear(self, *, notify: bool = True) -> None:
        self._tiles.clear()
        self._owned.clear()
        if notify:
            self._notify(0, 0, self.width, self.height)

    def to_dense(self) -> np.ndarray:
        arr = self.read(0, 0, self.width, self.height)
        return arr[..., 0] if self.channels == 1 else arr

    def assign(self, other: "TiledImage") -> None:
        """Заменить содержимое содержимым ``other`` (размер — его), с уведомлением о всей области."""
        self.width, self.height, self.channels = other.width, other.height, other.channels
        self._tiles = dict(other._tiles)
        self._owned = set()
        for t in self._tiles.values():
            t.freeze()
        self._notify(0, 0, self.width, self.height)

    def _notify(self, x, y, w, h) -> None:
        if self.listener is not None:
            self.listener(int(x), int(y), int(w), int(h))

    # ------------------------------------------------------------------ индексы numpy
    def _region_key(self, key):
        """(y0, y1, x0, x1, rest) для ключей вида [y0:y1, x0:x1] и [y0:y1, x0:x1, c…]; иначе None."""
        if not isinstance(key, tuple) or len(key) < 2:
            return None
        ys, xs = key[0], key[1]
        if not (isinstance(ys, slice) and isinstance(xs, slice)) or ys.step not in (None, 1) or xs.step not in (None, 1):
            return None
        y0, y1, _ = ys.indices(self.height)
        x0, x1, _ = xs.indices(self.width)
        return y0, max(y0, y1), x0, max(x0, x1), key[2:]

    def __getitem__(self, key):
        r = self._region_key(key)
        if r is not None:
            y0, y1, x0, x1, rest = r
            block = self.read(x0, y0, x1 - x0, y1 - y0)
            if self.channels == 1:
                block = block[..., 0]
            return block[(slice(None), slice(None)) + tuple(rest)] if rest else block
        return self.to_dense()[key]

    def __setitem__(self, key, value):
        r = self._region_key(key)
        if r is not None and not r[4]:
            y0, y1, x0, x1, _ = r
            value = np.asarray(value, dtype=np.float32)
            if self.channels == 1 and value.ndim >= 2:
                value = value.reshape(value.shape[:2] + (1,)) if value.ndim == 2 else value
            block = np.broadcast_to(value, (y1 - y0, x1 - x0, self.channels)) \
                if value.ndim != 3 or value.shape[:2] != (y1 - y0, x1 - x0) else value
            self.write(x0, y0, block)
            return
        dense = self.to_dense()
        dense[key] = value
        img = TiledImage.from_dense(dense)
        self._tiles, self._owned = img._tiles, img._owned
        self._notify(0, 0, self.width, self.height)

    # арифметика (совместимость с кодом для плотных массивов) — через плотную копию, результат — ndarray
    def __mul__(self, other):
        return self.to_dense() * other

    def __rmul__(self, other):
        return other * self.to_dense()

    def __add__(self, other):
        return self.to_dense() + other

    def __radd__(self, other):
        return other + self.to_dense()

    def __sub__(self, other):
        return self.to_dense() - other

    def __rsub__(self, other):
        return other - self.to_dense()

    def __truediv__(self, other):
        return self.to_dense() / other

    def sum(self, *a, **k):
        return self.to_dense().sum(*a, **k)

    def max(self, *a, **k):
        return self.to_dense().max(*a, **k)

    def min(self, *a, **k):
        return self.to_dense().min(*a, **k)

    def mean(self, *a, **k):
        return self.to_dense().mean(*a, **k)

    def __eq__(self, other):
        if isinstance(other, TiledImage):
            return (self.shape == other.shape) and np.array_equal(self.to_dense(), other.to_dense())
        return NotImplemented

    __hash__ = None


def as_tiled(value, channels: Optional[int] = None):
    """None, TiledImage или массив -> None или TiledImage."""
    if value is None or isinstance(value, TiledImage):
        return value
    arr = np.asarray(value, dtype=np.float32)
    if channels == 1 and arr.ndim == 3 and arr.shape[2] == 1:
        arr = arr[..., 0]
    return TiledImage.from_dense(arr)


def deepcopy_shares_tiles(img: TiledImage) -> bool:   # для тестов
    other = _copy.deepcopy(img)
    return other.tile_identity() == img.tile_identity()
