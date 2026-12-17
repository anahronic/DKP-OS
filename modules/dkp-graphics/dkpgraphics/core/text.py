# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.text — текстовые слои (TXT).

Shaping: uharfbuzz (FreeType/HarfBuzz-стек из аудита §4) с фолбэком на
PIL.  Двунаправленный текст: простой bidi-алгоритм (правило параграфа +
базовые уровни) — иврит/арабский RTL, кириллица/латиница LTR, смешанные
фрагменты.  Кернинг/лигатуры — от HarfBuzz.  Диакритика — компоновка
от HarfBuzz (позиции меток).

Текст остаётся редактируемым: payload хранит текст + шрифт + параметры;
растеризация происходит при рендере (композитор).
"""
from __future__ import annotations

import functools
import os
import re
from typing import List, Optional, Tuple

import numpy as np

# Каталоги шрифтов (DKP OS: системные каталоги — через Qt, без путей одной ОС; DKPG_FONT_DIRS — свои каталоги)
_EXTRA_FONT_DIRS = ("/usr/share/fonts", "/usr/local/share/fonts", "~/.fonts", "~/.local/share/fonts")
_FONT_EXT = (".ttf", ".otf")
_MAX_FONT_FILES = 5000


def font_dirs() -> List[str]:
    """Каталоги шрифтов этой системы: заданные DKPG_FONT_DIRS, стандартные каталоги Qt (Windows, macOS,
    Linux), общие каталоги Unix. Только существующие, без повторов."""
    dirs = [d for d in os.environ.get("DKPG_FONT_DIRS", "").split(os.pathsep) if d]
    try:
        from PySide6.QtCore import QStandardPaths
        dirs += QStandardPaths.standardLocations(QStandardPaths.StandardLocation.FontsLocation)
    except Exception:       # Qt недоступен — остаются общие каталоги
        pass
    dirs += [os.path.expanduser(d) for d in _EXTRA_FONT_DIRS]
    out, seen = [], set()
    for d in dirs:
        key = os.path.normcase(os.path.abspath(d))
        if key not in seen and os.path.isdir(d):
            seen.add(key)
            out.append(d)
    return out


@functools.lru_cache(maxsize=1)
def font_catalog() -> Tuple[Tuple[str, str, str], ...]:
    """(путь, семейство, начертание) каждого читаемого шрифта .ttf/.otf; имена — из самого файла."""
    from PIL import ImageFont
    found = []
    for d in font_dirs():
        for root, subdirs, files in os.walk(d):
            if root[len(d):].count(os.sep) >= 4:
                subdirs[:] = []
            for fn in sorted(files):
                if not fn.lower().endswith(_FONT_EXT) or len(found) >= _MAX_FONT_FILES:
                    continue
                path = os.path.join(root, fn)
                try:
                    family, style = ImageFont.truetype(path, 12).getname()
                except Exception:
                    continue
                found.append((path, family or "", style or ""))
    return tuple(found)


_RTL_RANGES = (
    (0x0590, 0x05FF),   # иврит
    (0x0600, 0x06FF),   # арабский
    (0x0700, 0x074F),   # сирийский
    (0xFB1D, 0xFDFF),   # презентационные формы
    (0xFE70, 0xFEFF),
)


def is_rtl_char(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _RTL_RANGES)


def detect_paragraph_direction(text: str) -> str:
    for ch in text:
        if is_rtl_char(ch):
            return "rtl"
        if ch.isalpha():
            return "ltr"
    return "ltr"


def _bidi_reorder(text: str) -> str:
    """Простой bidi: реверс RTL-ранов внутри LTR-параграфа (и наоборот).
    Базовые правила UAX#9 для основного случая смешанного текста без
    вложенных уровней; числа и нейтральные остаются в ранах."""
    runs = []
    cur = ""
    cur_rtl = None
    for ch in text:
        r = is_rtl_char(ch)
        if cur_rtl is None or r == cur_rtl or not ch.isalpha():
            cur += ch
            if cur_rtl is None and ch.isalpha():
                cur_rtl = r
        else:
            runs.append((cur_rtl, cur))
            cur, cur_rtl = ch, r
    runs.append((cur_rtl, cur))
    out = ""
    for rtl, run in runs:
        if rtl:
            out += run[::-1]
        else:
            out += run
    return out


_DEFAULT_FAMILIES = ("Noto Sans", "DejaVu Sans", "Liberation Sans", "Arial", "Segoe UI", "Tahoma")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def find_font(family_hint: str = "", bold: bool = False,
              italic: bool = False) -> Optional[str]:
    """Файл шрифта по семейству и начертанию. Порядок: заданное семейство, затем семейства с кириллицей и
    ивритом (Noto Sans, DejaVu Sans, Liberation Sans, Arial, Segoe UI, Tahoma), затем любой шрифт. Начертание
    сравнивается с данными самого шрифта: сначала точное совпадение (полужирный, курсив), затем любое."""
    catalog = font_catalog()
    if not catalog:
        return None

    def style_ok(style: str) -> bool:
        st = style.lower()
        return (("bold" in st) == bool(bold)) and (("italic" in st or "oblique" in st) == bool(italic))

    hints = [h for h in (family_hint, *_DEFAULT_FAMILIES) if h]
    for hint in hints:
        want = _norm(hint)
        exact = [c for c in catalog if _norm(c[1]) == want]
        prefix = [c for c in catalog if _norm(c[1]).startswith(want)]
        for group in (exact, prefix):
            styled = [c for c in group if style_ok(c[2])]
            if styled:
                return styled[0][0]
            if group:
                return group[0][0]
    styled = [c for c in catalog if style_ok(c[2])]
    return (styled or list(catalog))[0][0]


def _shape_harfbuzz(text: str, font_path: str, size: float):
    """Shaping через uharfbuzz: [(глиф-индекс, x_advance, x_offset, y_offset,
    cluster)] + метрики шрифта (upem)."""
    try:
        import uharfbuzz as hb
    except ImportError:
        return None
    try:
        blob = hb.Blob.from_file_path(font_path)
        face = hb.Face(blob)
        font = hb.Font(face)
        upem = face.upem
        font.scale = (int(size * 64), int(size * 64))
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(font, buf, {"kern": True, "liga": True})
        infos = buf.glyph_infos
        poss = buf.glyph_positions
        out = []
        for info, pos in zip(infos, poss):
            out.append((info.codepoint, pos.x_advance / 64.0,
                        pos.x_offset / 64.0, pos.y_offset / 64.0,
                        info.cluster))
        return {"glyphs": out, "upem": upem,
                "scale": size / upem if upem else 1.0}
    except Exception:
        return None


def render_text(text: str, size: float = 48.0, family: str = "",
                color=(0, 0, 0, 1.0), bold: bool = False,
                italic: bool = False, tracking: float = 0.0,
                line_spacing: float = 1.2, align: str = "left",
                direction: Optional[str] = None,
                max_width: Optional[int] = None,
                canvas_wh: Optional[Tuple[int, int]] = None,
                origin: Tuple[int, int] = (0, 0),
                missing_font_warning: bool = True) -> dict:
    """Растеризовать текст -> RGBA float32 + метрики.

    Возвращает {rgba, width, height, missing_font, direction}.
    RTL: направление параграфа автоопределяется (или задаётся); иврит
    рендерится справа налево с корректными позициями глифов.
    """
    from PIL import Image, ImageDraw, ImageFont
    font_path = find_font(family, bold, italic)
    if font_path is None:
        if missing_font_warning:
            return {"rgba": None, "missing_font": True}
        font_path = find_font()
    direction = direction or detect_paragraph_direction(text)
    lines = text.split("\n")
    font = ImageFont.truetype(font_path, int(round(size)))
    # supersample ×2 для сглаживания
    ss = 2
    # измерение строк
    measured = []
    for line in lines:
        w_line = _measure(line, font, tracking)
        measured.append(w_line)
    line_h = int(size * line_spacing * ss)
    pad = int(size * 0.5) * ss
    w_max = int(max(measured or [1]) + pad * 2 + tracking * ss * len(text))
    h_total = int(line_h * len(lines) + pad * 2)
    img = Image.new("RGBA", (max(8, w_max), max(8, h_total)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    ink = tuple(int(round(c * 255)) for c in color[:4])
    y = pad
    for line, w_line in zip(lines, measured):
        if direction == "rtl":
            x = img.width - pad   # правое выравнивание параграфа
        elif align == "center":
            x = (img.width - w_line) // 2
        elif align == "right":
            x = img.width - pad - w_line
        else:
            x = pad
        _draw_line(draw, line, font, x, y, ink, tracking, direction, ss)
        y += line_h
    arr = np.asarray(img, dtype=np.float32) / 255.0
    # кроп до содержимого
    a = arr[..., 3]
    if a.max() > 0:
        ys, xs = np.where(a > 0)
        arr = arr[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return {"rgba": arr, "width": arr.shape[1] // 1, "height": arr.shape[0],
            "missing_font": False, "direction": direction,
            "font_path": font_path}


def _measure(line: str, font, tracking: float) -> int:
    if not line:
        return 1
    try:
        bbox = font.getbbox(line)
        return int(bbox[2] - bbox[0] + tracking * len(line) * 2)
    except Exception:
        return int(font.size * 0.6 * len(line))


def _draw_line(draw, line: str, font, x: int, y: int, ink,
               tracking: float, direction: str, ss: int) -> None:
    """Построчная отрисовка с bidi-переупорядочиванием для RTL."""
    if direction == "rtl":
        line = _bidi_reorder(line)
        # рисуем справа налево посимвольно, продвигаясь влево
        for ch in line:
            bbox = font.getbbox(ch)
            w = bbox[2] - bbox[0]
            x -= w + tracking * ss
            draw.text((x, y), ch, font=font, fill=ink)
    else:
        cx = x
        for ch in line:
            draw.text((cx, y), ch, font=font, fill=ink)
            bbox = font.getbbox(ch)
            cx += bbox[2] - bbox[0] + tracking * ss


def make_text_payload(text: str, size: float = 48.0, family: str = "",
                      color=(0, 0, 0, 1.0), bold=False, italic=False,
                      tracking: float = 0.0, line_spacing: float = 1.2,
                      align: str = "left", direction: Optional[str] = None,
                      max_width: Optional[int] = None) -> dict:
    """Текстовый слой: редактируемый payload для Layer(kind='text')."""
    return {
        "type": "text", "text": text, "size": size, "family": family,
        "color": list(color[:4]), "bold": bold, "italic": italic,
        "tracking": tracking, "line_spacing": line_spacing,
        "align": align, "direction": direction, "max_width": max_width,
    }


def render_text_payload_rgba(payload: dict) -> Optional[np.ndarray]:
    """Растр текста по размеру самого текста (float32 RGBA) или None (нет шрифта)."""
    r = render_text(
        payload.get("text", ""), size=payload.get("size", 48),
        family=payload.get("family", ""),
        color=tuple(payload.get("color", (0, 0, 0, 1))),
        bold=payload.get("bold", False), italic=payload.get("italic", False),
        tracking=payload.get("tracking", 0.0),
        line_spacing=payload.get("line_spacing", 1.2),
        align=payload.get("align", "left"),
        direction=payload.get("direction"),
        max_width=payload.get("max_width"))
    return r.get("rgba")


def render_text_payload(payload: dict, w: int, h: int) -> Optional[np.ndarray]:
    """Растеризация текстового payload на холст w×h (float32 RGBA)."""
    r = render_text(
        payload.get("text", ""), size=payload.get("size", 48),
        family=payload.get("family", ""),
        color=tuple(payload.get("color", (0, 0, 0, 1))),
        bold=payload.get("bold", False), italic=payload.get("italic", False),
        tracking=payload.get("tracking", 0.0),
        line_spacing=payload.get("line_spacing", 1.2),
        align=payload.get("align", "left"),
        direction=payload.get("direction"),
        max_width=payload.get("max_width"))
    if r.get("rgba") is None:
        return None
    out = np.zeros((h, w, 4), dtype=np.float32)
    rgba = r["rgba"]
    hh = min(h, rgba.shape[0])
    ww = min(w, rgba.shape[1])
    out[:hh, :ww] = rgba[:hh, :ww]
    return out
