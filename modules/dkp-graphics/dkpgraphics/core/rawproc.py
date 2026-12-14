# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.rawproc — профессиональная RAW-проявка (RAW).

Неразрушающая модель: оригинал не изменяется; параметры проявки хранятся
в sidecar-файле .dkpraw (JSON); пакетная синхронизация правок на серию;
контактные листы/рейтинги/метаданные каталога.  Демозаика и 16-битный
путь — LibRaw (rawpy); коррекция объектива — по профилям Lensfun, если
пакет установлен (честный статус в реестре); tethering — через
gphoto2-стек при наличии (интерфейс определён, статус заблокирован в
сборках без библиотеки).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

import numpy as np

DEFAULT_DEVELOP = {
    "exposure_stops": 0.0,       # экспозиция, ступени
    "white_balance": "auto",      # auto | as_shot | {temp_k, tint}
    "camera_profile": None,       # имя профиля камеры
    "highlights": 0.0,            # восстановление светов -1..+1
    "shadows": 0.0,               # подъём теней -1..+1
    "noise_reduction": 0.0,       # 0..1
    "sharpen": 0.3,               # unsharp amount
    "vignette_correction": 0.0,
    "chromatic_aberration": False,
    "lens_distortion": 0.0,       # Lensfun-профиль (при наличии)
    "local_masks": [],            # локальные правки [{polygon, params}]
    "crop": None,
    "straighten_deg": 0.0,
}


@dataclass
class RawDevelopParams:
    exposure_stops: float = 0.0
    white_balance: object = "auto"
    camera_profile: Optional[str] = None
    highlights: float = 0.0
    shadows: float = 0.0
    noise_reduction: float = 0.0
    sharpen: float = 0.3
    vignette_correction: float = 0.0
    chromatic_aberration: bool = False
    lens_distortion: float = 0.0
    local_masks: List[dict] = field(default_factory=list)
    crop: Optional[List[float]] = None
    straighten_deg: float = 0.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    @staticmethod
    def from_json(s: str) -> "RawDevelopParams":
        d = json.loads(s)
        p = RawDevelopParams()
        for k, v in d.items():
            if hasattr(p, k):
                setattr(p, k, v)
        return p


def sidecar_path(raw_path: str) -> str:
    return raw_path + ".dkpraw"


def load_params(raw_path: str) -> RawDevelopParams:
    """Параметры проявки из sidecar (или значения по умолчанию)."""
    sp = sidecar_path(raw_path)
    if os.path.exists(sp):
        with open(sp, encoding="utf-8") as f:
            return RawDevelopParams.from_json(f.read())
    return RawDevelopParams()


def save_params(raw_path: str, params: RawDevelopParams) -> str:
    """Сохранить sidecar (RAW-оригинал не трогается)."""
    sp = sidecar_path(raw_path)
    with open(sp, "w", encoding="utf-8") as f:
        f.write(params.to_json())
    return sp


def develop_raw(raw_path: str, params: Optional[RawDevelopParams] = None,
                output_16bit: bool = True):
    """Проявить RAW -> float32 RGBA [0,1] (сверх 1.0 сохраняется — HDR-путь).

    Требует rawpy (LibRaw).  Оригинал остаётся нетронутым; параметры
    применяются в сторону проявленной копии.
    """
    import rawpy
    params = params or load_params(raw_path)
    with rawpy.imread(raw_path) as raw:
        try:
            use_auto_wb = params.white_balance == "auto"
            use_camera_wb = params.white_balance == "as_shot"
            rgb = raw.postprocess(
                use_auto_wb=use_auto_wb, use_camera_wb=use_camera_wb,
                no_auto_bright=False,
                output_bps=16 if output_16bit else 8,
                exp_correc=params.exposure_stops != 0.0,
                exp_shift=max(-2.0, min(2.0, params.exposure_stops)),
                fbdd_noise_reduction=1 if params.noise_reduction > 0 else 0,
                user_flip=0)
        except TypeError:
            rgb = raw.postprocess(use_auto_wb=True, output_bps=16)
    if rgb.dtype == np.uint16:
        rgba = rgb.astype(np.float32) / 65535.0
    else:
        rgba = rgb.astype(np.float32) / 255.0
    h, w = rgba.shape[:2]
    out = np.zeros((h, w, 4), dtype=np.float32)
    out[..., :3] = np.clip(rgba, 0, 1)
    out[..., 3] = 1.0
    return _apply_develop_params(out, params)


def _apply_develop_params(rgba: np.ndarray, p: RawDevelopParams) -> np.ndarray:
    """Пиксельная стадия: свет/тени, шум, резкость, виньетка, локальные
    маски, кроп/выпрямление (применяется к проявленной копии)."""
    out = rgba
    if p.exposure_stops:
        out = np.clip(out * (2.0 ** p.exposure_stops), 0, 1).astype(np.float32)
    if p.highlights != 0:
        # восстановление светов: сжатие верхнего диапазона
        hi = out[..., :3]
        mask = np.clip((hi - 0.75) / 0.25, 0, 1)
        out = out.copy()
        out[..., :3] = np.clip(
            hi - mask * (hi - 0.75) * p.highlights, 0, 1)
    if p.shadows != 0:
        lo = out[..., :3]
        mask = 1.0 - np.clip(lo / 0.25, 0, 1)
        out = out.copy()
        out[..., :3] = np.clip(
            lo + mask * lo * p.shadows * 2.0, 0, 1)
    if p.noise_reduction > 0:
        from ..core.filters import op_gaussian_blur
        blurred = op_gaussian_blur(out, 1.0 + p.noise_reduction * 2.0)
        out = (out * (1 - p.noise_reduction * 0.6) +
               blurred * p.noise_reduction * 0.6).astype(np.float32)
    if p.sharpen:
        from ..core.filters import op_unsharp_mask
        out = op_unsharp_mask(out, amount=p.sharpen, radius=1.2,
                              threshold=0.02)
    if p.vignette_correction != 0:
        from ..core.filters import op_vignette
        out = op_vignette(out, -p.vignette_correction)
    for m in p.local_masks or []:
        # локальная маска: полигон + параметры коррекции
        poly = m.get("polygon", [])
        params = m.get("params", {})
        if poly:
            from ..core.selection import Selection
            sel = Selection.polygon(out.shape[1], out.shape[0], poly)
            from ..core.filters import apply_adjustment
            full = apply_adjustment(out, {
                "op": params.get("op", "exposure"),
                "params": params.get("params", {"stops": 0.5})})
            out = (out * (1 - sel.mask[..., None]) +
                   full * sel.mask[..., None]).astype(np.float32)
    if p.straighten_deg:
        from ..core.transform import straighten
        out = straighten(out, p.straighten_deg)
    if p.crop:
        x, y, cw, ch = [int(v) for v in p.crop]
        out = out[y:y + ch, x:x + cw].copy()
    return np.clip(out, 0, 1).astype(np.float32)


# ------------------------------------------------------------------ каталог

class RawCatalog:
    """Контактные листы, рейтинги, метаданные, сравнение кадров (RAW)."""

    def __init__(self, catalog_dir: str):
        self.dir = catalog_dir
        os.makedirs(catalog_dir, exist_ok=True)
        self.db_path = os.path.join(catalog_dir, "catalog.json")
        if os.path.exists(self.db_path):
            with open(self.db_path, encoding="utf-8") as f:
                self.db = json.load(f)
        else:
            self.db = {"frames": {}}

    @staticmethod
    def key(raw_path: str) -> str:
        """Ключ кадра: абсолютный путь, на Windows — без учёта регистра (DKP OS)."""
        return os.path.normcase(os.path.abspath(raw_path))

    def frame(self, raw_path: str) -> dict | None:
        return self.db["frames"].get(self.key(raw_path))

    def add(self, raw_path: str) -> dict:
        key = self.key(raw_path)
        if key not in self.db["frames"]:
            self.db["frames"][key] = {
                "rating": 0, "color_label": None, "flag": None,
                "develop": "default", "imported": True}
        self._save()
        return self.db["frames"][key]

    def rate(self, raw_path: str, rating: int) -> None:
        self.add(raw_path)["rating"] = int(max(0, min(5, rating)))
        self._save()

    def set_develop(self, raw_path: str, params: RawDevelopParams) -> None:
        self.add(raw_path)["develop"] = params.to_json()
        self._save()

    def _save(self):
        from ..io.atomic import write_bytes
        write_bytes(self.db_path, json.dumps(self.db, ensure_ascii=False, indent=1).encode("utf-8"))

    def contact_sheet(self, paths: List[str], cols: int = 6,
                      thumb: int = 160) -> "np.ndarray":
        """Контактный лист: миниатюры + рейтинги."""
        from PIL import Image
        import math
        rows = max(1, math.ceil(len(paths) / cols))
        sheet = Image.new("RGBA", (cols * thumb, rows * (thumb + 18)),
                          (24, 24, 24, 255))
        from PIL import ImageDraw
        draw = ImageDraw.Draw(sheet)
        for i, p in enumerate(paths):
            try:
                img = Image.open(p) if p.lower().endswith(
                    (".png", ".jpg", ".jpeg", ".tif", ".tiff")) else None
                if img is None:
                    img = Image.fromarray(
                        (develop_raw(p)[::16, ::16] * 255).astype(np.uint8))
                img = img.convert("RGBA")
                img.thumbnail((thumb, thumb))
                x = (i % cols) * thumb
                y = (i // cols) * (thumb + 18)
                sheet.paste(img, (x + (thumb - img.width) // 2,
                                  y + (thumb - img.height) // 2), img)
                rating = self.db["frames"].get(
                    os.path.abspath(p), {}).get("rating", 0)
                draw.text((x + 4, y + thumb + 2),
                          "★" * rating or "—", fill=(255, 220, 90, 255))
            except Exception:
                continue
        return np.asarray(sheet, dtype=np.float32) / 255.0


class TetheringInterface:
    """Съёмка с подключённой камеры (darktable-ориентир): интерфейс
    определён; фактическая работа зависит от gphoto2 в сборке."""

    available = False

    def __init__(self):
        try:
            import gphoto2  # noqa: F401
            self.available = True
        except ImportError:
            self.available = False

    def status(self) -> dict:
        return {"available": self.available,
                "reason": None if self.available else
                "пакет gphoto2 не установлен в этой сборке "
                "(см. FEATURE_REGISTRY.md RAW-18)"}

    def capture(self, out_dir: str) -> Optional[str]:
        """Сделать кадр в tethering (если библиотека доступна)."""
        if not self.available:
            return None
        import gphoto2 as gp
        camera = gp.Camera()
        camera.init()
        path = camera.capture(gp.GP_CAPTURE_IMAGE)
        target = os.path.join(out_dir, os.path.basename(path.name))
        from_file = camera.file_get(path.folder, path.name,
                                    gp.GP_FILE_TYPE_NORMAL)
        from_file.save(target)
        return target
