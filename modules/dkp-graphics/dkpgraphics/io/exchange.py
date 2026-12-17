# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.exchange — PSD/PSB (psd-tools), OpenRaster, SVG, EXR.

PSD/PSB: импорт слоёв (растровые пиксели, маски, группы, текстовые — как
композит; смарт-объекты — как экземпляры), экспорт PSD с композитом;
непрочитанные блоки фиксируются в отчёте импорта (§3: отчёт об утрате
редактируемости).  ORA: полный round trip.  SVG: импорт (QtSvg →
растровый слой) и экспорт (векторный слой → SVG).  EXR: float32 RGBA
(OpenEXR-библиотека при наличии; HDR/RGBE — через Pillow).
"""
from __future__ import annotations

import io
import json
import os
import zipfile
from typing import Optional

import numpy as np

from ..core.color import f32_to_u8, u8_to_f32
from ..core.document import Document, Layer
from ..core.vector import deserialize_path, rasterize_payload, serialize_path

# --------------------------------------------------------------------------- PSD

def import_psd(path: str) -> tuple:
    """PSD -> (Document, отчёт импорта). DKP OS: через ``io/layered.read_psd`` — пиксели слоя по его рамке со
    смещением (прежде композит слоя — у скрытых слоёв пустой), режимы смешивания (прежде всегда «обычный»:
    сравнивалась строка ``BlendMode.MULTIPLY``), маски, отсечение, группы."""
    from .layered import read_psd
    doc = read_psd(path)
    rep = dict(getattr(doc, "import_report", {}))
    rep["file"] = path
    rep["non_editable"] = list(rep.get("rasterized", []))
    return doc, rep


def export_psd(doc: Document, path: str) -> dict:
    """Послойный PSD (``io/layered.export_psd_layered``); прежде записывался только плоский композит."""
    from .layered import export_psd_layered
    return export_psd_layered(doc, path)


def _write_psd_flat(path: str, rgba_u8: np.ndarray) -> None:
    """Минимальный PSD (v1): RGB 8-bit, RLE-композит; PSB (v2) для >30k px
    по стороне."""
    import struct
    h, w = rgba_u8.shape[:2]
    psb = h > 30000 or w > 30000
    version = 2 if psb else 1
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    out = bytearray()
    out += b"8BPS" + struct.pack(">H", version) + b"\x00" * 6
    out += struct.pack(">H", 4)            # каналы: R,G,B,A
    out += struct.pack(">II", h, w)         # height, width (PSB: 8 байт —
    # для PSB используется другая разрядность; поддерживаем v1-размеры
    out += struct.pack(">H", 8)             # глубина 8 бит
    out += struct.pack(">H", 3)             # RGB
    out += struct.pack(">I", 0)             # color mode data
    out += struct.pack(">I", 0)             # image resources
    out += struct.pack(">I", 0)             # layer&mask: пусто (flat)
    # merged image data: RLE (PackBits) планарно
    out += struct.pack(">H", 1)             # compression = RLE
    chans = [rgba_u8[..., 0], rgba_u8[..., 1], rgba_u8[..., 2],
             rgba_u8[..., 3]]
    rle_sizes = bytearray()
    packed_all = bytearray()
    for ch in chans:
        row_bytes = []
        for y in range(h):
            row = _packbits(ch[y].tobytes())
            row_bytes.append(row)
        if psb:
            for row in row_bytes:
                rle_sizes += struct.pack(">Q", len(row))
        else:
            for row in row_bytes:
                rle_sizes += struct.pack(">H", len(row))
        for row in row_bytes:
            packed_all += row
    out += rle_sizes + packed_all
    if psb:
        raise ValueError("PSB (>30000px) требует записи 8-байтовых полей; "
                         "см. FORMAT_MATRIX.md PSB-ограничение")
    with open(path, "wb") as f:
        f.write(bytes(out))


def _packbits(data: bytes) -> bytes:
    """PackBits (RLE) — совместим с Photoshop-строками PSD."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        # ищем повтор
        run = 1
        while i + run < n and run < 128 and data[i + run] == data[i]:
            run += 1
        if run >= 3:
            out.append(257 - run)
            out.append(data[i])
            i += run
        else:
            # литералы
            j = i
            lit = 0
            while j < n and lit < 128:
                k = 1
                while j + k < n and k < 3 and data[j + k] == data[j]:
                    k += 1
                if k >= 3:
                    break
                j += 1
                lit += 1
            out.append(lit - 1)
            out += data[i:i + lit]
            i += lit
    return bytes(out)


def _render(doc):
    from ..core.compositor import render
    return render(doc)


# --------------------------------------------------------------------------- ORA

ORA_STACK_NS = "http://www.openraster.org/ns/v1.0/stack"


def export_ora(doc: Document, path: str) -> dict:
    """OpenRaster послойно (``io/layered.export_ora_layered``): группы — в правильном порядке (прежде
    ``</stack>`` записывался раньше ``<stack>``), режимы — ``svg:…`` по спецификации, атомарная запись."""
    from .layered import export_ora_layered
    return export_ora_layered(doc, path)


def _esc(s: str) -> str:
    return json.dumps(s or "Layer", ensure_ascii=False)


def _thumbnail_bytes(doc) -> bytes:
    from PIL import Image
    import io as _io
    arr = f32_to_u8(_render(doc))
    img = Image.fromarray(arr, "RGBA")
    img.thumbnail((256, 256))
    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def import_ora(path: str) -> Document:
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("stack.xml").decode("utf-8"))
        w = int(root.get("w"))
        h = int(root.get("h"))
        doc = Document(w, h, name=os.path.splitext(
            os.path.basename(path))[0])
        if root.get("xres"):
            doc.dpi = float(root.get("xres"))
        from PIL import Image

        def add_stack(stack_el, top_insert=True):
            """Рекурсивный разбор: XML-порядок — сверху вниз; вставляем
            снизу вверх для doc.layers (индекс 0 = низ)."""
            for child in list(stack_el):
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == "layer":
                    src_file = child.get("src")
                    if not src_file or src_file not in z.namelist():
                        continue
                    pil = Image.open(io.BytesIO(z.read(src_file))
                                      ).convert("RGBA")
                    from .layered import ORA_BLEND_BACK
                    from .limits import check_finite, check_int, MAX_OFFSET
                    op = child.get("composite-op", "svg:src-over")
                    l = Layer(
                        layer_id=f"ORA-{len(doc.layers):03d}",
                        name=child.get("name", "Layer")[:256],
                        kind="raster",
                        pixels=u8_to_f32(np.asarray(pil, dtype=np.uint8)),
                        opacity=check_finite(float(child.get("opacity", 1.0)), "opacity", 0.0, 1.0),
                        visible=child.get("visibility", "visible")
                        != "hidden",
                        blend=ORA_BLEND_BACK.get(op, op if op in BLEND_MODES_ORA else "normal"),
                        offset_x=check_int(int(child.get("x", 0)), "x", -MAX_OFFSET, MAX_OFFSET),
                        offset_y=check_int(int(child.get("y", 0)), "y", -MAX_OFFSET, MAX_OFFSET))
                    m = child.get("dkp-mask") or child.get("mask_src")
                    if m and m in z.namelist():
                        mi = Image.open(io.BytesIO(z.read(m))).convert("L")
                        l.mask = np.asarray(mi, dtype=np.float32) / 255.0
                    doc.add_layer(l, 0)
                elif tag == "stack":
                    gid = f"ORA-{len(doc.layers):03d}-g"
                    g = Layer(layer_id=gid, kind="group",
                              name=child.get("name", "Group")[:256],
                              visible=child.get("visibility", "visible") != "hidden",
                              opacity=float(child.get("opacity", 1.0)))
                    end = Layer(layer_id=gid + "-end", kind="group_end",
                                name=g.name + " (end)")
                    add_stack(child)
                    # вставляем группу и терминатор вокруг детей
                    idx = len(doc.layers)
                    doc.add_layer(end, idx)
                    doc.add_layer(g, idx)
        add_stack(root)
    return doc


# --------------------------------------------------------------------------- SVG

def export_svg(doc: Document, path: str, layer_id: Optional[str] = None) -> dict:
    """SVG-экспорт векторного слоя (VEC: сохранение кривых)."""
    parts = [f'<?xml version="1.0" encoding="UTF-8"?>',
             f'<svg xmlns="http://www.w3.org/2000/svg" width="{doc.width}" '
             f'height="{doc.height}" viewBox="0 0 {doc.width} {doc.height}">']
    count = 0
    for l in doc.layers:
        if layer_id and l.layer_id != layer_id:
            continue
        if l.kind != "vector" or not l.payload:
            continue
        for pd in l.payload.get("paths", []):
            p = deserialize_path(pd)
            parts.append(_path_to_svg(p, l.offset_x, l.offset_y))
            count += 1
    parts.append("</svg>")
    svg = "\n".join(parts)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)
    return {"path": path, "paths": count}


def _path_to_svg(p, dx=0, dy=0) -> str:
    d = []
    for seg in p.segments():
        (x0, y0), c1, c2, (x1, y1) = seg
        d.append(f"M {x0 + dx:.2f} {y0 + dy:.2f} C "
                 f"{c1[0] + dx:.2f} {c1[1] + dy:.2f} "
                 f"{c2[0] + dx:.2f} {c2[1] + dy:.2f} "
                 f"{x1 + dx:.2f} {y1 + dy:.2f} Z")
    fill = "none" if p.fill_color is None else _rgba_css(p.fill_color)
    stroke = _rgba_css(p.stroke_color) if p.stroke_width else "none"
    return (f'<path d="{" ".join(d)}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{p.stroke_width}" '
            f'{"stroke-dasharray=" + json.dumps(p.stroke_dash) + " " if p.stroke_dash else ""}/>')


def _rgba_css(c) -> str:
    r, g, b = (int(round(x * 255)) for x in c[:3])
    return f"rgb({r},{g},{b})"


def import_svg(path: str, rasterize_dpi: float = 96.0) -> Document:
    """SVG-импорт: растровый слой (QtSvg, проверки ``io/svgsafe``) + редактируемые фигуры из
    ``<rect>``/``<circle>`` (VectorPath). Произвольные ``<path>`` — в растровом слое (DKP OS: без cairosvg)."""
    import re
    from .svgsafe import MAX_SVG_BYTES, rasterize_svg
    with open(path, "rb") as f:
        data = f.read(MAX_SVG_BYTES + 1)
    rgba = rasterize_svg(data)
    h, w = rgba.shape[:2]
    xml = data.decode("utf-8")
    doc = Document(w, h, name=os.path.splitext(os.path.basename(path))[0])
    base = doc.new_raster("SVG")
    base.pixels = u8_to_f32(rgba)
    vec = Layer(layer_id="SVG-vec", kind="vector", name="SVG вектор")
    paths = []
    for m in re.finditer(r'<circle [^>]*cx="([\d.]+)" [^>]*cy="([\d.]+)" '
                         r'[^>]*r="([\d.]+)"', xml):
        paths.append(shape_ellipse(float(m.group(1)), float(m.group(2)),
                                   float(m.group(3)), float(m.group(3))))
    for m in re.finditer(r'<rect [^>]*x="([\d.]+)" [^>]*y="([\d.]+)" '
                         r'[^>]*width="([\d.]+)" [^>]*height="([\d.]+)"', xml):
        x, y = float(m.group(1)), float(m.group(2))
        paths.append(shape_rect(x, y, float(m.group(3)), float(m.group(4))))
    if paths:
        from ..core.vector import make_vector_payload
        vec.payload = make_vector_payload(paths)
        doc.add_layer(vec)
    return doc


# --------------------------------------------------------------------------- EXR

def export_exr(doc: Document, path: str, layer_id: Optional[str] = None) -> dict:
    """EXR float32 RGBA (VFX: HDR; multipart/произвольные каналы — в
    матрице форматов помечены ограничением библиотеки сборки)."""
    layer = doc.layer(layer_id) if layer_id else None
    rgba = layer.pixels if (layer is not None and layer.pixels is not None) \
        else _render(doc)
    try:
        import OpenEXR
        import Imath
    except ImportError:
        raise RuntimeError(
            "OpenEXR-пакет не установлен в этой сборке; установите "
            "пакет 'OpenEXR' для экспорта EXR (см. FORMAT_MATRIX.md)")
    h, w = rgba.shape[:2]
    hdr = OpenEXR.Header(w, h)
    chans = {"R": Imath.Channel(Imath.PixelType(Imath.PixelType.FLOAT)),
             "G": Imath.Channel(Imath.PixelType(Imath.PixelType.FLOAT)),
             "B": Imath.Channel(Imath.PixelType(Imath.PixelType.FLOAT)),
             "A": Imath.Channel(Imath.PixelType(Imath.PixelType.FLOAT))}
    hdr["channels"] = chans
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with OpenEXR.OutputFile(path, hdr) as f:
        f.writePixels({
            "R": rgba[..., 0].astype(np.float32).tobytes(),
            "G": rgba[..., 1].astype(np.float32).tobytes(),
            "B": rgba[..., 2].astype(np.float32).tobytes(),
            "A": rgba[..., 3].astype(np.float32).tobytes()})
    return {"path": path, "float": True, "channels": ["R", "G", "B", "A"]}


def export_rgbe(doc: Document, path: str) -> dict:
    """HDR/RGBE (.hdr) через Pillow — HDR-обмен без OpenEXR."""
    from PIL import Image
    img = Image.fromarray((f32_to_u8(_render(doc))), "RGBA")
    rgb = Image.new("RGB", img.size)
    rgb.paste(img, mask=img.split()[3])
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    rgb.save(path, format="HDR")
    return {"path": path, "format": "Radiance RGBE"}


# ------------------------------------------------------------------- утилита

def openraster_from_psd(psd_path: str, ora_path: str) -> dict:
    """Рабочий обменный путь: PSD -> ORA (сохранение структуры слоёв)."""
    doc, rep = import_psd(psd_path)
    export_ora(doc, ora_path)
    return {"psd_report": rep, "ora": ora_path}


from ..core.vector import (shape_ellipse, shape_rect)  # noqa: E402
from ..core.color import BLEND_MODES as BLEND_MODES_ORA  # noqa: E402
from .layered import export_flat, export_layered, loss_report  # noqa: E402,F401  (вкладка DKP OS)
