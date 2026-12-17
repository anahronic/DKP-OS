# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.limits — пределы для недоверенных файлов (S-30 C2, GS-07).

Проверка размеров **до** выделения памяти под пиксели: сторона холста, число пикселей, число слоёв,
размер записи и сумма распакованных данных архива, конечность чисел. Ошибка — ``UnsafeInput`` (типизированный
отказ, понятный пользователю), а не исключение глубоко внутри декодера.
"""
from __future__ import annotations

import math

MAX_SIDE = 100_000                 # пикселей на сторону (как Document)
MAX_PIXELS = 1_000_000_000         # 1 Гпикс: 20 000 × 20 000 = 400 Мпикс помещается
MAX_DECODE_PIXELS = 268_435_456    # одно изображение, декодируемое целиком (Pillow, SVG): 16 384²
MAX_LAYERS = 2_000
MAX_ENTRY_BYTES = 2 * 1024 ** 3    # одна запись архива проекта
MAX_ARCHIVE_BYTES = 32 * 1024 ** 3
MAX_RATIO = 1_100                  # распакованный / сжатый размер (тайлы прозрачности сжимаются сильно)
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_OFFSET = 10 * MAX_SIDE


class UnsafeInput(ValueError):
    """Файл отклонён проверкой пределов или безопасности; ничего не декодировано и не исполнено."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def check_canvas(width, height, *, decode_whole: bool = False) -> tuple:
    for name, v in (("ширина", width), ("высота", height)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or int(v) != v:
            raise UnsafeInput("invalid", f"{name} холста — не целое число: {v!r}")
        if not 1 <= int(v) <= MAX_SIDE:
            raise UnsafeInput("too_large", f"{name} холста {int(v)} вне 1…{MAX_SIDE}")
    w, h = int(width), int(height)
    limit = MAX_DECODE_PIXELS if decode_whole else MAX_PIXELS
    if w * h > limit:
        raise UnsafeInput("too_large", f"изображение {w}×{h} больше предела {limit} пикселей")
    return w, h


def check_finite(value, name: str, lo: float | None = None, hi: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise UnsafeInput("invalid", f"{name}: не конечное число ({value!r})")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise UnsafeInput("invalid", f"{name}: {value} вне {lo}…{hi}")
    return float(value)


def check_int(value, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise UnsafeInput("invalid", f"{name}: {value!r} — не целое в {lo}…{hi}")
    return value
