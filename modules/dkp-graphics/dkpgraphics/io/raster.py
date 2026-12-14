# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.raster — растровые и фотографические форматы (§3).

Импорт/экспорт: PNG/APNG, JPEG, TIFF/BigTIFF, WebP, GIF, BMP, ICO, TGA,
HEIF/HEIC, AVIF, JPEG XL, JPEG 2000, HDR/RGBE — по фактическим возможностям
сборки Pillow (+ плагины); матрица поддержки собирается автоматически
(features()) и попадает в отчёт форматов.  EXIF/IPTC/XMP: чтение/запись
через Pillow + удаление GPS (OUT).  Ориентация: авто-поворот по EXIF.
"""
from __future__ import annotations

import io
import os
from typing import Optional

import numpy as np

from ..core.color import f32_to_u8, u8_to_f32


def open_image(path: str) -> np.ndarray:
    """Открыть файл -> float32 RGBA [0,1] с учётом EXIF-ориентации."""
    from PIL import Image, ImageOps
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img.mode == "I;16" or img.mode == "I":
        # 16-битные TIFF/PNG: нормализация
        arr = np.asarray(img).astype(np.float32)
        if arr.max() > 255:
            arr = arr / 65535.0
        else:
            arr = arr / 255.0
        if arr.ndim == 2:
            h, w = arr.shape
            out = np.zeros((h, w, 4), dtype=np.float32)
            out[..., :3] = arr[..., None]
            out[..., 3] = 1.0
            return out
        return arr
    img = img.convert("RGBA")
    return u8_to_f32(np.asarray(img, dtype=np.uint8))


def open_image_metadata(path: str) -> dict:
    """EXIF/IPTC/XMP: получить (для управления метаданными при экспорте)."""
    from PIL import Image
    img = Image.open(path)
    exif = img.getexif()
    info = {k: v for k, v in (img.info or {}).items()
            if k in ("exif", "icc_profile", "xmptoolkit", "dpi")}
    gps = None
    try:
        ifd = exif.get_ifd(0x8825)   # GPSInfo
        gps = bool(ifd and len(ifd))
    except Exception:
        gps = None
    return {"has_exif": bool(len(exif)), "has_gps": gps,
            "has_icc": "icc_profile" in (img.info or {}),
            "raw_keys": sorted((img.info or {}).keys())}


def save_image(rgba: np.ndarray, path: str, quality: int = 92,
              keep_metadata: bool = False, remove_gps: bool = True,
              source_exif: Optional[bytes] = None,
              icc_profile: Optional[bytes] = None,
              background: str = "white") -> dict:
    """Экспорт.  background: 'white'|'black'|'transparent' — фон для
    форматов без альфы (JPEG).  remove_gps применяется к EXIF."""
    from PIL import Image
    ext = os.path.splitext(path)[1].lower()
    img = Image.fromarray(f32_to_u8(rgba), "RGBA")
    params = {}
    fmt = None
    if ext in (".png",):
        fmt = "PNG"
    elif ext in (".jpg", ".jpeg"):
        fmt = "JPEG"
        # склейка на фон (без альфы)
        bg = Image.new("RGB", img.size,
                       (255, 255, 255) if background == "white"
                       else (0, 0, 0) if background == "black"
                       else None or (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
        params["quality"] = quality
        params["subsampling"] = 0
    elif ext in (".tiff", ".tif"):
        fmt = "TIFF"
        params["compression"] = "tiff_lzw"
    elif ext == ".webp":
        fmt = "WEBP"
        params["quality"] = quality
    elif ext == ".gif":
        fmt = "GIF"
    elif ext == ".bmp":
        fmt = "BMP"
    elif ext == ".ico":
        fmt = "ICO"
    elif ext == ".tga":
        fmt = "TGA"
    else:
        raise ValueError(f"unsupported raster export: {ext}")
    if keep_metadata and source_exif:
        exif = _strip_gps(source_exif) if remove_gps else source_exif
        params["exif"] = exif
    if icc_profile:
        params["icc_profile"] = icc_profile
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    img.save(path, format=fmt, **params)
    return {"path": path, "format": fmt, "size": os.path.getsize(path)}


def _strip_gps(exif_bytes: bytes) -> bytes:
    """Удалить GPS-теги из EXIF (OUT: удаление GPS)."""
    from PIL import Image
    from PIL.Image import Exif
    img = Image.new("RGB", (2, 2))
    img.info["exif"] = exif_bytes
    ex = img.getexif()
    try:
        if 0x8825 in ex:
            del ex[0x8825]
    except Exception:
        pass
    try:
        ex.get_ifd(0x8825).clear()
    except Exception:
        pass
    out = ex.tobytes()
    return out if out else exif_bytes


def features() -> dict:
    """Матрица фактических возможностей кодеков сборки (§3)."""
    from PIL import features as pil_features
    return {
        "webp": bool(pil_features.check("webp")),
        "webp_anim": bool(pil_features.check("webp_anim")),
        "jpg_2000": bool(pil_features.check("jpg_2000")),
        "avif": _plugin_ok("AVIF"),
        "jxl": _plugin_ok("JXL"),
        "heif": _plugin_ok("HEIF"),
    }


def _plugin_ok(fmt: str) -> bool:
    try:
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", (2, 2)).save(b, format=fmt)
        return True
    except Exception:
        return False


# ------------------------------------------------------------- анимация

def save_apng(frames: list, path: str, fps: float = 12,
              loop: int = 0) -> dict:
    """APNG из списка float32 RGBA."""
    from PIL import Image
    imgs = [Image.fromarray(f32_to_u8(f), "RGBA") for f in frames]
    dur = int(1000 / max(0.1, fps))
    imgs[0].save(path, format="PNG", save_all=True, append_images=imgs[1:],
                 duration=dur, loop=loop, disposal=2)
    return {"frames": len(imgs), "fps": fps}


def save_gif(frames: list, path: str, fps: float = 12,
             loop: int = 0) -> dict:
    from PIL import Image
    imgs = [Image.fromarray(f32_to_u8(f), "RGBA").convert("RGB")
            for f in frames]
    dur = int(1000 / max(0.1, fps))
    imgs[0].save(path, format="GIF", save_all=True, append_images=imgs[1:],
                 duration=dur, loop=loop)
    return {"frames": len(imgs), "fps": fps}


def save_webp_anim(frames: list, path: str, fps: float = 12,
                   loop: int = 0) -> dict:
    from PIL import Image
    imgs = [Image.fromarray(f32_to_u8(f), "RGBA") for f in frames]
    imgs[0].save(path, format="WEBP", save_all=True, append_images=imgs[1:],
                 duration=int(1000 / max(0.1, fps)), loop=loop,
                 method=3)
    return {"frames": len(imgs), "fps": fps}


def save_png_sequence(frames: list, dir_path: str, prefix: str = "frame") -> dict:
    """Последовательность PNG (ANI: экспорт кадров)."""
    os.makedirs(dir_path, exist_ok=True)
    files = []
    for i, f in enumerate(frames):
        p = os.path.join(dir_path, f"{prefix}-{i:04d}.png")
        save_image(f, p)
        files.append(p)
    return {"frames": len(files), "files": files[:5], "dir": dir_path}
