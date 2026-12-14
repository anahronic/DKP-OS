# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.layered — послойный обмен и плоский экспорт (S-30 C6, GS-04, U06).

* **PSD послойно** (psd-tools 1.27, MIT): каждый растровый слой — пиксельный слой PSD по рамке содержимого
  (смещение сохраняется), имя в Юникоде (блок ``luni``), видимость, прозрачность, режим смешивания, маска слоя,
  отсечение (clipping), группы с видимостью и прозрачностью; композит документа — изображение «максимальной
  совместимости». Векторные и текстовые слои записываются растром, обратимые фильтры запекаются,
  корректирующие слои не записываются — **всё это перечисляется до записи** (``loss_report``), а не теряется
  молча. Чтение PSD (``read_psd``) восстанавливает те же свойства, в том числе пиксели скрытых слоёв.
* **ORA** — стек OpenRaster (группы в правильном порядке, ``composite-op`` по спецификации ``svg:…``).
* **Плоский экспорт** (PNG, JPEG, TIFF, WebP, BMP, SVG, PDF) — композит; потери — в ``loss_report``.

Вся запись атомарная (``io/atomic``): при ошибке прежний файл не изменяется.
"""
from __future__ import annotations

import io
import os
import zipfile
from typing import Optional

import numpy as np

from ..core.color import BLEND_MODES, f32_to_u8, u8_to_f32
from ..core.document import Document, Layer
from .atomic import write_atomic

# режимы смешивания: DKP <-> PSD (psd_tools.constants.BlendMode) <-> ORA (svg:…)
PSD_BLEND = {"normal": "NORMAL", "multiply": "MULTIPLY", "screen": "SCREEN", "darken": "DARKEN",
             "lighten": "LIGHTEN", "difference": "DIFFERENCE", "add": "LINEAR_DODGE", "subtract": "SUBTRACT",
             "overlay": "OVERLAY", "soft_light": "SOFT_LIGHT", "hard_light": "HARD_LIGHT",
             "color_dodge": "COLOR_DODGE", "color_burn": "COLOR_BURN", "exclusion": "EXCLUSION"}
PSD_BLEND_BACK = {v: k for k, v in PSD_BLEND.items()}
ORA_BLEND = {"normal": "svg:src-over", "multiply": "svg:multiply", "screen": "svg:screen", "darken": "svg:darken",
             "lighten": "svg:lighten", "difference": "svg:difference", "add": "svg:plus", "overlay": "svg:overlay",
             "soft_light": "svg:soft-light", "hard_light": "svg:hard-light", "color_dodge": "svg:color-dodge",
             "color_burn": "svg:color-burn", "exclusion": "svg:exclusion"}
ORA_BLEND_BACK = {v: k for k, v in ORA_BLEND.items()}
FLAT_FORMATS = ("png", "jpg", "jpeg", "tif", "tiff", "webp", "bmp", "svg", "pdf")


# ------------------------------------------------------------------ потери
def loss_report(doc: Document, fmt: str) -> dict:
    """Перечень свойств документа, которые формат не сохранит (показывается до записи)."""
    fmt = fmt.lower().lstrip(".")
    kinds = {l.kind for l in doc.layers}
    losses = []
    if fmt == "dkpg":
        return {"format": fmt, "losses": []}
    flat = fmt in FLAT_FORMATS
    if flat and len([l for l in doc.layers if l.kind not in ("group_end",)]) > 1:
        losses.append("слои — сливаются в одно изображение")
    if kinds & {"vector", "text"}:
        losses.append("редактируемые векторные фигуры и текст — записываются растром")
    if any(l.filter_stack for l in doc.layers):
        losses.append("обратимые фильтры — запекаются в пиксели")
    if "adjustment" in kinds:
        losses.append("корректирующие слои — " + ("применяются к изображению" if flat else "не записываются"))
    if doc.animation.get("frame_count", 1) > 1:
        losses.append("анимация — записывается один кадр")
    if fmt == "ora" and any(l.mask is not None for l in doc.layers):
        losses.append("маски слоёв — расширение DKP (другие программы его не читают)")
    if fmt == "ora" and any(l.clip_to_below for l in doc.layers):
        losses.append("маски отсечения — не поддерживаются OpenRaster")
    if fmt in ("jpg", "jpeg", "bmp"):
        losses.append("прозрачность — фон заливается белым")
    if fmt in ("jpg", "jpeg", "webp"):
        losses.append("точность цвета — сжатие с потерями")
    if any(l.blend not in PSD_BLEND for l in doc.layers) and fmt == "psd":
        losses.append("часть режимов смешивания — заменяется обычным")
    if fmt in ("psd", "ora"):
        losses.append("история правок — не записывается")
    return {"format": fmt, "losses": losses}


# ------------------------------------------------------------------ PSD
def _layer_rgba_and_box(doc: Document, layer: Layer):
    """Пиксели слоя по рамке содержимого (u8) и положение на холсте; растр вектора, текста и фильтров."""
    from ..core.compositor import effective_image
    img = effective_image(doc, layer)
    if img is None:
        return None, None
    box = img.bbox()
    if box is None:
        return None, None
    bx, by, bw, bh = box
    px = img.read(bx, by, bw, bh)
    alpha = px[..., 3]
    ys, xs = np.nonzero(alpha > 0)
    if len(xs) == 0:
        return None, None
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    return f32_to_u8(px[y0:y1, x0:x1]), (bx + x0 + layer.offset_x, by + y0 + layer.offset_y)


def export_psd_layered(doc: Document, path: str) -> dict:
    from PIL import Image
    from psd_tools import PSDImage
    from psd_tools.api import layers as P
    from psd_tools.constants import BlendMode
    from ..core.compositor import render_u8
    composite = Image.fromarray(render_u8(doc), "RGBA")
    psd = PSDImage.frompil(composite)
    report = {"path": os.path.abspath(path), "layers": 0, "groups": 0, "masks": 0, "skipped": []}
    stack = [psd]

    def set_common(pl, layer):
        pl.name = (layer.name or "Layer")[:255]
        pl.visible = bool(layer.visible)
        pl.opacity = int(round(max(0.0, min(1.0, layer.opacity * layer.fill_opacity)) * 255))
        pl.blend_mode = getattr(BlendMode, PSD_BLEND.get(layer.blend, "NORMAL"))

    for layer in doc.layers:
        parent = stack[-1]
        if layer.kind == "group":
            g = P.Group.new(parent, "G")
            set_common(g, layer)
            stack.append(g)
            report["groups"] += 1
            continue
        if layer.kind == "group_end":
            if len(stack) > 1:
                stack.pop()
            continue
        if layer.kind == "adjustment":
            report["skipped"].append(layer.name)
            continue
        rgba, pos = _layer_rgba_and_box(doc, layer)
        if rgba is None:
            rgba, pos = np.zeros((1, 1, 4), np.uint8), (0, 0)
        pl = P.PixelLayer.frompil(Image.fromarray(rgba, "RGBA"), parent, "L", int(pos[1]), int(pos[0]))
        set_common(pl, layer)
        if layer.clip_to_below:
            try:
                pl._record.clipping = 1
            except AttributeError:
                report["skipped"].append(layer.name + " (отсечение)")
        if layer.mask is not None and layer.mask_enabled:
            m = np.asarray(layer.mask, dtype=np.float32)
            pl.create_mask(Image.fromarray((np.clip(m, 0, 1) * 255 + 0.5).astype(np.uint8), "L"), top=0, left=0)
            report["masks"] += 1
        report["layers"] += 1

    def _write(tmp):
        psd.save(tmp)
    write_atomic(path, _write)
    return report


def read_psd(path: str) -> Document:
    """PSD -> документ: пиксели слоя по его рамке со смещением (в том числе скрытых), маски, режимы, отсечение,
    группы. Неподдерживаемые слои (эффекты, смарт-объекты, текст Photoshop) — растром с пометкой в отчёте."""
    from psd_tools import PSDImage
    psd = PSDImage.open(path)
    doc = Document(psd.width, psd.height, name=os.path.splitext(os.path.basename(path))[0])
    doc.import_report = {"layers": 0, "groups": 0, "masks": 0, "rasterized": [], "warnings": []}

    def blend_of(item):
        name = getattr(getattr(item, "blend_mode", None), "name", "NORMAL")
        if name not in PSD_BLEND_BACK and name not in ("NORMAL", "PASS_THROUGH"):
            doc.import_report["warnings"].append(f"{item.name}: режим {name} заменён обычным")
        return PSD_BLEND_BACK.get(name, "normal")

    def walk(group):
        for item in group:
            lid = f"PSD-{len(doc.layers):04d}"
            if item.is_group():
                doc.add_layer(Layer(layer_id=lid + "-g", name=item.name, kind="group", visible=item.visible,
                                    opacity=item.opacity / 255.0, blend=blend_of(item)))
                doc.import_report["groups"] += 1
                walk(item)
                doc.add_layer(Layer(layer_id=lid + "-e", name=item.name + " (конец)", kind="group_end"))
                continue
            pil = item.topil()
            if pil is None:
                continue
            if item.kind != "pixel":
                doc.import_report["rasterized"].append(f"{item.name} ({item.kind})")
            arr = u8_to_f32(np.asarray(pil.convert("RGBA"), dtype=np.uint8))
            l = Layer(layer_id=lid, name=item.name, kind="raster", visible=item.visible,
                      opacity=item.opacity / 255.0, blend=blend_of(item), offset_x=int(item.left),
                      offset_y=int(item.top), clip_to_below=bool(getattr(item, "clipping_layer", False)))
            l.pixels = arr
            mask = item.mask if item.has_mask() else None
            if mask is not None and getattr(mask, "width", 0) and getattr(mask, "height", 0):
                mpil = mask.topil()
                if mpil is not None:
                    full = np.full((doc.height, doc.width), (mask.background_color or 0) / 255.0, np.float32)
                    m = np.asarray(mpil.convert("L"), dtype=np.float32) / 255.0
                    x0, y0 = max(0, mask.left), max(0, mask.top)
                    x1, y1 = min(doc.width, mask.left + m.shape[1]), min(doc.height, mask.top + m.shape[0])
                    if x1 > x0 and y1 > y0:
                        full[y0:y1, x0:x1] = m[y0 - mask.top:y1 - mask.top, x0 - mask.left:x1 - mask.left]
                    l.mask = full
                    l.mask_enabled = not bool(getattr(mask, "disabled", False))
                    doc.import_report["masks"] += 1
            doc.add_layer(l)
            doc.import_report["layers"] += 1
    walk(psd)
    if not doc.layers:
        doc.new_raster("Композит").pixels = u8_to_f32(np.asarray(psd.composite().convert("RGBA"), dtype=np.uint8))
        doc.import_report["rasterized"].append("только композит (слоёв нет)")
    return doc


# ------------------------------------------------------------------ ORA
def export_ora_layered(doc: Document, path: str) -> dict:
    from PIL import Image
    from ..core.compositor import render_u8, thumbnail
    from .exchange import _esc
    items, n = [], 0

    def png_bytes(arr, mode="RGBA"):
        buf = io.BytesIO()
        Image.fromarray(arr, mode).save(buf, format="PNG")
        return buf.getvalue()

    def _write(tmp):
        nonlocal n
        with zipfile.ZipFile(tmp, "w") as z:
            z.writestr(zipfile.ZipInfo("mimetype"), "image/openraster")        # первый, без сжатия
            parts = []
            # ORA: первый элемент стека — верхний; doc.layers — снизу вверх
            for layer in reversed(doc.layers):
                if layer.kind == "group_end":
                    g = _group_of(doc, layer)
                    vis = "visible" if (g is None or g.visible) else "hidden"
                    op = round(g.opacity, 4) if g is not None else 1.0
                    parts.append(f'<stack name={_esc(g.name if g else "Group")} visibility="{vis}" opacity="{op}">')
                    continue
                if layer.kind == "group":
                    parts.append("</stack>")
                    continue
                if layer.kind == "adjustment":
                    continue
                rgba, pos = _layer_rgba_and_box(doc, layer)
                if rgba is None:
                    continue
                name = f"data/layer{n:04d}.png"
                z.writestr(name, png_bytes(rgba), compress_type=zipfile.ZIP_DEFLATED)
                attrs = (f'name={_esc(layer.name)} src="{name}" x="{pos[0]}" y="{pos[1]}" '
                         f'opacity="{round(layer.opacity * layer.fill_opacity, 4)}" '
                         f'visibility="{"visible" if layer.visible else "hidden"}" '
                         f'composite-op="{ORA_BLEND.get(layer.blend, "svg:src-over")}"')
                if layer.mask is not None:
                    mname = f"data/layer{n:04d}.mask.png"
                    m = (np.clip(np.asarray(layer.mask, np.float32), 0, 1) * 255 + 0.5).astype(np.uint8)
                    z.writestr(mname, png_bytes(m, "L"), compress_type=zipfile.ZIP_DEFLATED)
                    attrs += f' dkp-mask="{mname}"'
                parts.append(f"<layer {attrs}/>")
                n += 1
            xml = (f'<?xml version="1.0" encoding="UTF-8"?><image version="0.0.5" w="{doc.width}" '
                   f'h="{doc.height}" xres="{int(doc.dpi)}" yres="{int(doc.dpi)}"><stack>{"".join(parts)}</stack>'
                   f'</image>')
            z.writestr("stack.xml", xml, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("mergedimage.png", png_bytes(render_u8(doc)), compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("Thumbnails/thumbnail.png", png_bytes(thumbnail(doc, 256)), compress_type=zipfile.ZIP_DEFLATED)
    write_atomic(path, _write)
    return {"path": os.path.abspath(path), "layers": n}


def _group_of(doc: Document, end: Layer) -> Optional[Layer]:
    """Заголовок группы для её завершающего слоя."""
    depth = 0
    idx = doc.layers.index(end)
    for l in reversed(doc.layers[:idx]):
        if l.kind == "group_end":
            depth += 1
        elif l.kind == "group":
            if depth == 0:
                return l
            depth -= 1
    return None


def export_layered(doc: Document, path: str) -> dict:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".psd":
        return export_psd_layered(doc, path)
    if ext == ".ora":
        return export_ora_layered(doc, path)
    raise ValueError(f"послойная запись в {ext} не поддерживается")


# ------------------------------------------------------------------ плоский экспорт
def export_flat(doc: Document, path: str, frame: Optional[int] = None) -> dict:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        from .pdfx import export_print_pdf
        return export_print_pdf(doc, path, dpi=int(doc.dpi) if doc.dpi else 300, bleed_mm=0.0, crop_marks=False)
    if ext == ".svg":
        return _export_svg_full(doc, path)
    from ..core.compositor import render
    from .raster import save_image
    rgba = render(doc, frame=frame)
    write_atomic(path, lambda tmp: _save_with_ext(save_image, rgba, tmp, ext))
    return {"path": os.path.abspath(path), "format": ext.lstrip(".")}


def _save_with_ext(save_image, rgba, tmp, ext):
    """Pillow определяет формат по расширению: пишем во временный файл с нужным расширением рядом и переносим
    его содержимое во временный файл атомарной записи."""
    side = tmp + ext
    try:
        save_image(rgba, side)
        with open(side, "rb") as src, open(tmp, "wb") as dst:
            while chunk := src.read(1 << 20):
                dst.write(chunk)
    finally:
        try:
            os.remove(side)
        except OSError:
            pass


def _export_svg_full(doc: Document, path: str) -> dict:
    """SVG: композит растром (data:image/png) и редактируемые векторные фигуры поверх."""
    import base64
    from ..core.compositor import render_u8
    from ..core.vector import deserialize_path
    from .exchange import _path_to_svg
    from PIL import Image
    buf = io.BytesIO()
    raster_layers = [l for l in doc.layers if l.kind not in ("vector", "group", "group_end")]
    parts = [f'<?xml version="1.0" encoding="UTF-8"?>',
             f'<svg xmlns="http://www.w3.org/2000/svg" width="{doc.width}" height="{doc.height}" '
             f'viewBox="0 0 {doc.width} {doc.height}">']
    if raster_layers:
        tmp = Document(doc.width, doc.height)
        for l in raster_layers:
            tmp.add_layer(l.duplicate(l.layer_id))
        Image.fromarray(render_u8(tmp), "RGBA").save(buf, format="PNG")
        data = base64.b64encode(buf.getvalue()).decode("ascii")
        parts.append(f'<image width="{doc.width}" height="{doc.height}" href="data:image/png;base64,{data}"/>')
    paths = 0
    for l in doc.layers:
        if l.kind == "vector" and l.visible and l.payload:
            for pd in l.payload.get("paths", []):
                parts.append(_path_to_svg(deserialize_path(pd), l.offset_x, l.offset_y))
                paths += 1
    parts.append("</svg>")
    from .atomic import write_bytes
    write_bytes(path, "\n".join(parts).encode("utf-8"))
    return {"path": os.path.abspath(path), "format": "svg", "paths": paths}


__all__ = ["loss_report", "export_layered", "export_psd_layered", "export_ora_layered", "export_flat", "read_psd",
           "BLEND_MODES"]
