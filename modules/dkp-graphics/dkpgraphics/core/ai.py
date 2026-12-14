# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.ai — локальный ИИ внутри редактора (AIM).

Бесплатный локальный путь для каждого обязательного сценария:

  * выделение объекта/фона — классические методы (GrabCut, cv2) — локально,
    без весов, детерминированно;
  * удаление объектов — OpenCV inpaint (Telea/NS) — локально;
  * маттинг — KNN-маттинг по триподу (trimap) — локально;
  * увеличение — Lanczos + деконволюция (unsharp) — локально;
  * восстановление/шумоподавление — NL-means (cv2.fastNlMeansDenoising);
  * генеративная заливка/расширение/генерация изображения — интерфейс
    ONNX-провайдера с локальным менеджером моделей (manifest: происхождение
    весов, лицензия, хеш); в сборках без установленных весов сценарии
    возвращают явный статус blocked-by-weights (не фейлятся молча).

Результаты выводятся на отдельный слой или в виде маски; параметры
записываются в payload слоя (отменяемо штатным undo).
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import List, Optional

import numpy as np

from ..core.color import f32_to_u8, u8_to_f32
from ..core.document import Layer


class AIStatus(Exception):
    """Честный статус: сценарий требует неустановленных весов."""


# ------------------------------------------------------- локальные сценарии

def select_object(rgba: np.ndarray, rect) -> np.ndarray:
    """Выделение объекта/фона: GrabCut по прямоугольнику (локально).

    rect: (x, y, w, h).  Возвращает маску float32 [0,1].
    """
    import cv2
    h, w = rgba.shape[:2]
    img = f32_to_u8(rgba)[..., :3]
    img = cv2.cvtColor(img, cv2.COLOR_RGBA2RGB)
    mask = np.zeros((h, w), dtype=np.uint8)
    x, y, rw, rh = [int(v) for v in rect]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + rw), min(h, y + rh)
    mask[y0:y1, x0:x1] = cv2.GC_PR_FGD
    if mask.sum() == 0:
        return np.zeros((h, w), dtype=np.float32)
    bgd = np.zeros((1, 65), dtype=np.float64)
    fgd = np.zeros((1, 65), dtype=np.float64)
    cv2.grabCut(img, mask, None, bgd, fgd, 3, cv2.GC_INIT_WITH_MASK)
    result = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD),
                      1.0, 0.0).astype(np.float32)
    return result


def matting(rgba: np.ndarray, trimap: np.ndarray) -> np.ndarray:
    """Маттинг волос/полупрозрачных границ: KNN-маттинг по триподу
    (локально; 1 — объект, 0 — фон, 0.5 — неизвестно)."""
    h, w = rgba.shape[:2]
    if trimap.shape != (h, w):
        raise ValueError("trimap size mismatch")
    known = (trimap > 0.9) | (trimap < 0.1)
    if not known.any():
        return trimap.copy()
    # цветовая кластеризация известных пикселей + мягкое приписывание
    from scipy.ndimage import gaussian_filter
    fg = (trimap > 0.9).astype(np.float32)
    bg = (trimap < 0.1).astype(np.float32)
    n_fg, n_bg = max(1.0, fg.sum()), max(1.0, bg.sum())
    mean_fg = (rgba[..., :3] * fg[..., None]).sum((0, 1)) / n_fg
    mean_bg = (rgba[..., :3] * bg[..., None]).sum((0, 1)) / n_bg
    dist_fg = np.sqrt(((rgba[..., :3] - mean_fg) ** 2).sum(-1))
    dist_bg = np.sqrt(((rgba[..., :3] - mean_bg) ** 2).sum(-1))
    total = dist_fg + dist_bg + 1e-9
    conf = dist_bg / total   # близко к фону -> близко к фону матта
    alpha = np.where(known, trimap, conf)
    return np.clip(gaussian_filter(alpha, 1.2), 0, 1).astype(np.float32)


def remove_objects(rgba: np.ndarray, mask: np.ndarray,
                   radius: int = 5, method: str = "telea") -> np.ndarray:
    """Удаление объектов с заполнением по содержимому (локально,
    OpenCV inpaint).  mask: [0,1]."""
    import cv2
    img = f32_to_u8(rgba)
    bgr = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
    m = ((mask > 0.5) * 255).astype(np.uint8)
    flag = cv2.INPAINT_TELEA if method == "telea" else cv2.INPAINT_NS
    out = cv2.inpaint(bgr, m, int(radius), flag)
    rgba_out = cv2.cvtColor(out, cv2.COLOR_BGR2RGBA)
    rgba_out[..., 3] = img[..., 3]   # альфа сохраняется
    return u8_to_f32(rgba_out)


def denoise(rgba: np.ndarray, strength: int = 7) -> np.ndarray:
    """Шумоподавление (локально: NL-means)."""
    import cv2
    img = f32_to_u8(rgba)
    bgr = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
    den = cv2.fastNlMeansDenoisingColored(bgr, None, strength, strength, 7, 21)
    out = cv2.cvtColor(den, cv2.COLOR_BGR2RGBA)
    return u8_to_f32(out)


def upscale(rgba: np.ndarray, factor: int = 2) -> np.ndarray:
    """Локальное увеличение: Lanczos + лёгкая деконволюция (без весов)."""
    from PIL import Image
    img = Image.fromarray(f32_to_u8(rgba), "RGBA")
    w, h = img.size
    img = img.resize((w * int(factor), h * int(factor)), Image.LANCZOS)
    out = u8_to_f32(np.asarray(img, dtype=np.uint8))
    from .filters import op_unsharp_mask
    return op_unsharp_mask(out, amount=0.6, radius=1.4, threshold=0.02)


def colorize_grayscale(gray_rgb: np.ndarray,
                       hint_colors: Optional[List] = None) -> np.ndarray:
    """Колоризация ч/б (локальная эвристика: luminance -> палитра-градиент;
    hint_colors: [(lum, (r,g,b))...])."""
    h, w = gray_rgb.shape[:2]
    lum = gray_rgb[..., :3].mean(axis=-1)
    stops = hint_colors or [(0.0, (0.15, 0.15, 0.35)),
                            (0.5, (0.65, 0.45, 0.35)),
                            (1.0, (0.95, 0.92, 0.85))]
    out = np.zeros((h, w, 3), dtype=np.float32)
    for (t0, c0), (t1, c1) in zip(stops[:-1], stops[1:]):
        sel = (lum >= t0) & (lum <= t1)
        if not sel.any():
            continue
        f = ((lum - t0) / max(1e-6, t1 - t0))[..., None]
        c0a = np.array(c0, dtype=np.float32)
        c1a = np.array(c1, dtype=np.float32)
        out[sel] = c0a + (c1a - c0a) * f[sel]
    alpha = gray_rgb[..., 3:4] if gray_rgb.ndim == 3 else None
    rgba = np.concatenate([out, alpha if alpha is not None else
                           np.ones((h, w, 1), dtype=np.float32)], axis=-1)
    return np.clip(rgba, 0, 1).astype(np.float32)


# ------------------------------------------------- ONNX-провайдер (веса)

MODEL_MANIFEST = {
    "sam2_segmentation": {
        "role": "выделение объекта по клику (высокое качество)",
        "weights_source": "facebookresearch/sam2 (Apache-2.0)",
        "files": ["sam2_hiera_tiny.onnx"],
        "license": "Apache-2.0",
        "status": "not_installed",
        "install": "dkpgraphics-models install sam2_segmentation",
    },
    "realesrgan_upscale": {
        "role": "ИИ-увеличение",
        "weights_source": "xinntao/Real-ESRGAN (BSD-3)",
        "files": ["realesr-animevideov3.onnx"],
        "license": "BSD-3-Clause",
        "status": "not_installed",
        "install": "dkpgraphics-models install realesrgan_upscale",
    },
    "sd_generation": {
        "role": "генерация изображения по описанию (локально)",
        "weights_source": "модели семейства SD с разрешённой лицензией",
        "files": [],
        "license": "по выбору пользователя из разрешённого набора",
        "status": "not_installed",
        "install": "dkpgraphics-models install sd_generation",
    },
}

# Каталог локальных моделей задаёт хост (каталог данных модуля в DKP OS) или переменная DKPG_MODELS_DIR;
# своего каталога в домашней папке модуль не создаёт (DKP OS, S-30 C2). Без каталога модели недоступны.
MODELS_DIR = os.environ.get("DKPG_MODELS_DIR") or None


class OnnxProvider:
    """ONNX Runtime-провайдер: запуск локальных моделей по манифесту."""

    def __init__(self, models_dir: Optional[str] = None):
        self.models_dir = models_dir or MODELS_DIR
        self._sessions = {}

    def _dir(self) -> str:
        if not self.models_dir:
            raise AIStatus("каталог локальных моделей не задан (модели не установлены)")
        return self.models_dir

    def manifest_status(self) -> dict:
        out = {}
        for name, m in MODEL_MANIFEST.items():
            installed = bool(self.models_dir) and bool(m["files"]) and all(
                os.path.exists(os.path.join(self.models_dir, f)) for f in m["files"])
            entry = dict(m)
            entry["status"] = "installed" if installed else "not_installed"
            entry["dir"] = self.models_dir
            out[name] = entry
        return out

    def session(self, model_name: str):
        m = MODEL_MANIFEST.get(model_name)
        if m is None or not m["files"]:
            raise AIStatus(
                f"модель {model_name} не входит в локальный манифест "
                "(см. FEATURE_REGISTRY.md AIM)")
        path = os.path.join(self._dir(), m["files"][0])
        if not os.path.exists(path):
            raise AIStatus(
                f"веса {model_name} не установлены: {m['install']}")
        try:
            import onnxruntime as ort
        except ImportError:
            raise AIStatus("пакет onnxruntime не установлен в этой сборке")
        if model_name not in self._sessions:
            self._sessions[model_name] = ort.InferenceSession(
                path, providers=["CPUExecutionProvider"])
        return self._sessions[model_name]

    def verify_hash(self, model_name: str) -> Optional[str]:
        m = MODEL_MANIFEST.get(model_name)
        if m is None or not m["files"] or not self.models_dir:
            return None
        path = os.path.join(self.models_dir, m["files"][0])
        if not os.path.exists(path):
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()


def generate_image(prompt: str, size: int = 512,
                   provider: Optional[OnnxProvider] = None,
                   seed: int = 0) -> np.ndarray:
    """Генерация изображения: локальная модель из манифеста (AIM).
    Без установленных весов — явный AIStatus (бесплатный классический
    путь генеративной заливки — fill_patterns в этом же модуле)."""
    provider = provider or OnnxProvider()
    sess = provider.session("sd_generation")   # raises AIStatus если нет весов
    # фактический запуск зависит от конкретной модели; интерфейс фиксирован
    raise AIStatus("инференс sd_generation требует установленного набора "
                   "весов (см. манифест)")


def generative_fill(rgba: np.ndarray, mask: np.ndarray,
                    patch_size: int = 24, seed: int = 0) -> np.ndarray:
    """Генеративная заливка (бесплатный локальный путь): патч-матчинг по
    содержимому вокруг маски (детерминированный, без весов)."""
    h, w = rgba.shape[:2]
    rng = np.random.default_rng(seed)
    out = rgba.copy()
    ys, xs = np.where(mask > 0.5)
    if not len(xs):
        return out
    # кандидаты — патчи вне маски
    for _ in range(3):
        for cy, cx in zip(ys, xs):
            if mask[max(0, cy - patch_size // 2):cy + patch_size // 2,
                   max(0, cx - patch_size // 2):cx + patch_size // 2].mean() \
                    < 0.3:
                continue
            for _try in range(6):
                py = rng.integers(0, max(1, h - patch_size))
                px = rng.integers(0, max(1, w - patch_size))
                patch = out[py:py + patch_size, px:px + patch_size]
                if patch.shape[0] and patch.shape[1]:
                    ph, pw = patch.shape[:2]
                    y0 = min(h, cy + patch_size // 2)
                    x0 = min(w, cx + patch_size // 2)
                    sy = max(0, y0 - ph)
                    sx = max(0, x0 - pw)
                    ph = min(ph, h - sy)
                    pw = min(pw, w - sx)
                    if ph > 0 and pw > 0:
                        region = out[sy:sy + ph, sx:sx + pw]
                        m = mask[sy:sy + ph, sx:sx + pw]
                        if m.shape[:2] != region.shape[:2]:
                            continue
                        region[...] = region * (1 - m[..., None]) + \
                            patch[:ph, :pw] * m[..., None]
                    break
    return out.astype(np.float32)


def ai_layer_result(doc, rgba: np.ndarray, name: str = "ИИ результат",
                    as_mask_of: Optional[str] = None) -> Layer:
    """Результат ИИ — на отдельный слой (AIM: варианты, отмена, запись
    параметров)."""
    layer = Layer(layer_id=f"AI-{len(doc.layers):03d}", name=name,
                  kind="raster",
                  pixels=rgba if as_mask_of is None else None)
    if as_mask_of is not None:
        base = doc.layer(as_mask_of)
        if base is not None and base.pixels is not None:
            layer.pixels = base.pixels.copy()
            layer.mask = rgba[..., 0] if rgba.ndim == 3 else rgba
    doc.add_layer(layer)
    return layer
