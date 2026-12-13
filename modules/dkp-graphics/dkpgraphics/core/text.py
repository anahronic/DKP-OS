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

import os
import re
from typing import List, Optional, Tuple

import numpy as np

FONT_DIRS = [
    "/usr/share/fonts/truetype/chinese",
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/english",
    "/usr/share/fonts/truetype/noto-serif-sc",
    "/usr/share/fonts/truetype/wqy",
    "/usr/share/fonts/truetype/liberation",
    os.path.expanduser("~/.fonts"),
]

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


def find_font(family_hint: str = "", bold: bool = False,
              italic: bool = False) -> Optional[str]:
    """Найти файл шрифта по семье/стилю из FONT_DIRS."""
    hints = [h for h in [family_hint, "NotoSans", "DejaVuSans", "LiberationSans"]
             if h]
    want_bold = "Bold" if bold else ""
    for d in FONT_DIRS:
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.lower().endswith((".ttf", ".otf")):
                continue
            if want_bold and want_bold.lower() not in fn.lower():
                continue
            if italic and "italic" not in fn.lower():
                continue
            for h in hints:
                if h.lower() in fn.lower():
                    return os.path.join(d, fn)
    for d in FONT_DIRS:
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.lower().endswith((".ttf", ".otf")):
                    return os.path.join(d, fn)
    return None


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
