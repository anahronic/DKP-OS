# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.filters — обратимые фильтры и корректировки.

Стек фильтров слоя (FX): [{"op", "params", "enabled", "mask"?}] —
применяется при рендере (не деструктивно), порядок изменяем, каждый
эффект редактируется после переоткрытия (контроль FX).  Adjustment-слои
(CLR) используют те же операции через payload.

Семейства: размытие, резкость, шум, освещение, текстуры, искажения,
пикселизация, морфология, художественные, свёртки; кривые/уровни/
экспозиция/HSL/ч-б — как операции корректировки.
"""
from __future__ import annotations

from typing import List, Optional

import numpy as np

# ---------------------------------------------------------------------------
# отдельные операции (вход/выход: float32 RGBA [0,1])
# ---------------------------------------------------------------------------

def op_gaussian_blur(rgba, radius=3.0):
    from scipy.ndimage import gaussian_filter
    rgba = np.asarray(rgba, dtype=np.float32)
    sigma = max(0.01, float(radius) / 2.0)
    # DKP OS: размывается цвет, умноженный на альфу (premultiplied), затем делится на размытую альфу;
    # прежняя версия размывала прямой цвет — прозрачные (чёрные) пиксели давали тёмную кайму у краёв
    pre = np.concatenate([rgba[..., :3] * rgba[..., 3:4], rgba[..., 3:4]], axis=-1)
    out = np.empty_like(pre)
    for c in range(4):
        out[..., c] = gaussian_filter(pre[..., c], sigma, mode="nearest")
    a = out[..., 3:4]
    with np.errstate(divide="ignore", invalid="ignore"):
        rgb = np.where(a > 1e-6, out[..., :3] / np.maximum(a, 1e-12), 0.0)
    return np.concatenate([np.clip(rgb, 0, 1), np.clip(a, 0, 1)], axis=-1).astype(np.float32)


def op_box_blur(rgba, radius=3):
    from scipy.ndimage import uniform_filter
    out = rgba.copy()
    r = max(1, int(radius))
    for c in range(4):
        out[..., c] = uniform_filter(out[..., c], r, mode="nearest")
    return out.astype(np.float32)


def op_motion_blur(rgba, length=10, angle=0.0):
    length = max(1, int(length))
    k = np.zeros((length, length), dtype=np.float32)
    import math
    ang = math.radians(float(angle))
    for i in range(length):
        x = int((i - length / 2) * (1 + abs(math.cos(ang))) + length / 2)
        y = int((i - length / 2) * abs(math.sin(ang)) + length / 2)
        k[min(length - 1, y), min(length - 1, x)] = 1.0
    k /= max(1.0, k.sum())
    from scipy.ndimage import convolve
    out = rgba.copy()
    for c in range(4):
        out[..., c] = convolve(out[..., c], k, mode="nearest")
    return out


def op_sharpen(rgba, amount=1.0):
    """Unsharp mask: количество — сила, базовое размытие фиксированное."""
    blurred = op_gaussian_blur(rgba, 2.0)
    out = rgba + float(amount) * (rgba - blurred)
    return np.clip(out, 0.0, 1.0).astype(np.float32)


def op_unsharp_mask(rgba, amount=1.0, radius=2.0, threshold=0.0):
    blurred = op_gaussian_blur(rgba, float(radius))
    diff = rgba - blurred
    if threshold > 0:
        diff = np.where(np.abs(diff) > threshold / 255.0, diff, 0.0)
    out = rgba + float(amount) * diff
    return np.clip(out, 0.0, 1.0).astype(np.float32)


def op_noise(rgba, amount=0.1, monochrome=False):
    rng = np.random.default_rng(0xC0FFEE)   # детерминированный шум
    n = rng.uniform(-1.0, 1.0, rgba.shape[:2] + (() if monochrome else (3,)))
    n = (n * float(amount)).astype(np.float32)
    out = rgba.copy()
    if monochrome:
        out[..., :3] = np.clip(out[..., :3] + n[..., None], 0, 1)
    else:
        out[..., :3] = np.clip(out[..., :3] + n, 0, 1)
    return out


def op_pixelate(rgba, size=8):
    size = max(2, int(size))
    h, w = rgba.shape[:2]
    nh, nw = max(1, h // size), max(1, w // size)
    small = rgba[:nh * size, :nw * size].reshape(nh, size, nw, size, 4)
    small = small.mean(axis=(1, 3))
    # векторизованная раскладка блоков
    ys = (np.arange(h) * nh // max(1, h))
    xs = (np.arange(w) * nw // max(1, w))
    out = small[np.ix_(ys, xs)]
    return np.clip(out, 0, 1).astype(np.float32)


def op_morphology(rgba, op="dilate", radius=3):
    from scipy.ndimage import binary_dilation, binary_erosion, grey_dilation, grey_erosion
    r = max(1, int(radius))
    structure = np.ones((r, r), dtype=bool)
    out = rgba.copy()
    fn = grey_dilation if op == "dilate" else grey_erosion
    for c in range(4):
        out[..., c] = fn(out[..., c], structure=structure)
    return out


def op_emboss(rgba, strength=1.0):
    k = np.array([[-2, -1, 0], [-1, 1, 1], [0, 1, 2]], dtype=np.float32)
    from scipy.ndimage import convolve
    out = rgba.copy()
    for c in range(3):
        c1 = convolve(out[..., c], k, mode="nearest")
        out[..., c] = np.clip(0.5 + (c1 - 0.5) * float(strength), 0, 1)
    return out.astype(np.float32)


def op_convolve(rgba, kernel=None):
    k = np.asarray(kernel or [[0, 0, 0], [0, 1, 0], [0, 0, 0]],
                  dtype=np.float32)
    k = k / max(1e-12, float(np.abs(k).sum()) or 1.0) if k.sum() == 0 else k
    from scipy.ndimage import convolve
    out = rgba.copy()
    for c in range(3):
        out[..., c] = np.clip(convolve(out[..., c], k, mode="nearest"), 0, 1)
    return out.astype(np.float32)


def op_twirl(rgba, strength=1.0, radius=None):
    """Искажение: вращение вокруг центра (базовая деформация FX)."""
    h, w = rgba.shape[:2]
    R = float(radius or min(h, w) / 2)
    yy, xx = np.mgrid[0:h, 0:w]
    cy, cx = h / 2.0, w / 2.0
    d = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
    ang = np.where(d < R, float(strength) * (1 - d / R) ** 2, 0.0)
    x = (xx - cx) * np.cos(ang) + (yy - cy) * np.sin(ang) + cx
    y = -(xx - cx) * np.sin(ang) + (yy - cy) * np.cos(ang) + cy
    xi = np.clip(x.astype(np.int32), 0, w - 1)
    yi = np.clip(y.astype(np.int32), 0, h - 1)
    return rgba[yi, xi].astype(np.float32)


def op_vignette(rgba, strength=0.5):
    h, w = rgba.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.sqrt(((yy - h / 2) / (h / 2)) ** 2 + ((xx - w / 2) / (w / 2)) ** 2)
    v = np.clip(1.0 - float(strength) * np.maximum(0, d - 0.5) ** 1.5, 0, 1)
    out = rgba.copy()
    out[..., :3] = np.clip(out[..., :3] * v[..., None], 0, 1)
    return out


# ---------------------------------------------------------------------------
# корректировки (CLR)
# ---------------------------------------------------------------------------

def op_curves(rgba, points=None, channel="rgb"):
    """points: [(0,0),(255,255)] — контрольные точки кривой (0..255);
    интерполяция монотонной кубической."""
    from scipy.interpolate import PchipInterpolator
    pts = sorted(points or [(0, 0), (255, 255)])
    xs = np.array([p[0] for p in pts], dtype=np.float32) / 255.0
    ys = np.array([p[1] for p in pts], dtype=np.float32) / 255.0
    f = PchipInterpolator(xs, ys)
    out = rgba.copy()
    if channel == "rgb":
        out[..., :3] = np.clip(f(np.clip(out[..., :3], 0, 1)), 0, 1)
    else:
        idx = {"r": 0, "g": 1, "b": 2}[channel]
        out[..., idx] = np.clip(f(np.clip(out[..., idx], 0, 1)), 0, 1)
    return out.astype(np.float32)


def op_levels(rgba, in_black=0, in_white=255, gamma=1.0, out_black=0,
              out_white=255):
    in_b = in_black / 255.0
    in_w = in_white / 255.0
    out_b = out_black / 255.0
    out_w = out_white / 255.0
    def lvl(x):
        x = np.clip((x - in_b) / max(1e-6, in_w - in_b), 0, 1)
        x = x ** (1.0 / max(1e-6, float(gamma)))
        return out_b + x * (out_w - out_b)
    out = rgba.copy()
    out[..., :3] = np.clip(lvl(out[..., :3]), 0, 1)
    return out.astype(np.float32)


def op_exposure(rgba, stops=0.0):
    out = rgba.copy()
    out[..., :3] = np.clip(out[..., :3] * (2.0 ** float(stops)), 0, 1)
    return out.astype(np.float32)


def op_brightness_contrast(rgba, brightness=0.0, contrast=0.0):
    out = rgba.copy()
    c = float(contrast)
    rgb = out[..., :3]
    rgb = rgb + float(brightness)
    if c != 0:
        f = (259.0 * (c * 255.0 + 255.0)) / (255.0 * (259.0 - c * 255.0))
        rgb = f * (rgb - 0.5) + 0.5
    out[..., :3] = np.clip(rgb, 0, 1)
    return out.astype(np.float32)


def op_invert(rgba):
    out = rgba.copy()
    out[..., :3] = 1.0 - out[..., :3]
    return out


def op_hsl(rgba, hue=0.0, saturation=0.0, lightness=0.0):
    from .color import hsv_to_rgb, rgb_to_hsv
    hsv = rgb_to_hsv(rgba[..., :3])
    hsv[..., 0] = (hsv[..., 0] + float(hue) * 360.0) % 360.0
    hsv[..., 1] = np.clip(hsv[..., 1] * (1.0 + float(saturation)), 0, 1)
    hsv[..., 2] = np.clip(hsv[..., 2] + float(lightness), 0, 1)
    out = rgba.copy()
    out[..., :3] = np.clip(hsv_to_rgb(hsv), 0, 1)
    return out.astype(np.float32)


def op_color_balance(rgba, r=0.0, g=0.0, b=0.0):
    out = rgba.copy()
    out[..., 0] = np.clip(out[..., 0] + r, 0, 1)
    out[..., 1] = np.clip(out[..., 1] + g, 0, 1)
    out[..., 2] = np.clip(out[..., 2] + b, 0, 1)
    return out.astype(np.float32)


def op_grayscale(rgba):
    from .color import rgb_to_grayscale
    out = rgba.copy()
    g = rgb_to_grayscale(out[..., :3])
    out[..., :3] = g
    return out.astype(np.float32)


def op_threshold(rgba, level=0.5):
    out = rgba.copy()
    from .color import rgb_to_grayscale
    g = rgb_to_grayscale(out[..., :3])[..., 0]
    out[..., :3] = np.where(g >= float(level), 1.0, 0.0)[..., None].astype(np.float32)
    return out


OPERATIONS = {
    "gaussian_blur": op_gaussian_blur,
    "box_blur": op_box_blur,
    "motion_blur": op_motion_blur,
    "sharpen": op_sharpen,
    "unsharp_mask": op_unsharp_mask,
    "noise": op_noise,
    "pixelate": op_pixelate,
    "morphology": op_morphology,
    "emboss": op_emboss,
    "convolve": op_convolve,
    "twirl": op_twirl,
    "vignette": op_vignette,
    "curves": op_curves,
    "levels": op_levels,
    "exposure": op_exposure,
    "brightness_contrast": op_brightness_contrast,
    "invert": op_invert,
    "hsl": op_hsl,
    "color_balance": op_color_balance,
    "grayscale": op_grayscale,
    "threshold": op_threshold,
}


_POINTWISE = frozenset({"curves", "levels", "exposure", "brightness_contrast", "invert", "hsl", "color_balance",
                        "grayscale", "threshold"})


def op_margin(op: str, params: dict) -> Optional[int]:
    """Поле окрестности фильтра в пикселях: 0 — точечный, N — зависит от соседей на расстоянии ≤ N,
    None — зависит от геометрии всего изображения (центр, сетка, шум по координатам) или неизвестен."""
    params = params or {}
    try:
        if op in _POINTWISE:
            return 0
        if op == "gaussian_blur":
            return int(np.ceil(2.0 * float(params.get("radius", 3.0)))) + 2
        if op == "unsharp_mask":
            return int(np.ceil(2.0 * float(params.get("radius", 2.0)))) + 2
        if op == "sharpen":
            return 6
        if op == "box_blur":
            return int(params.get("radius", 3)) + 1
        if op == "motion_blur":
            return 2 * int(params.get("length", 10)) + 1
        if op == "morphology":
            return int(params.get("radius", 3)) + 1
        if op == "emboss":
            return 2
        if op == "convolve":
            k = np.asarray(params.get("kernel") or [[0]])
            return max(k.shape) // 2 + 1
    except (TypeError, ValueError):
        return None
    return None


def stack_margin(stack) -> Optional[int]:
    """Суммарное поле стека фильтров (см. ``op_margin``); фильтр с маской — None."""
    total = 0
    for f in stack or []:
        if not f.get("enabled", True):
            continue
        if f.get("mask") is not None:
            return None
        m = op_margin(f.get("op"), f.get("params", {}))
        if m is None:
            return None
        total += m
    return total


def apply_filter_stack(rgba: np.ndarray, stack: List[dict]) -> np.ndarray:
    """Применить обратимый стек фильтров (FX).  Каждый элемент:
    {"op": имя, "params": {...}, "enabled": bool, "mask": [...]?}.
    Маска фильтра ограничивает область применения (частичная сила)."""
    out = rgba
    for f in stack or []:
        if not f.get("enabled", True):
            continue
        fn = OPERATIONS.get(f.get("op"))
        if fn is None:
            continue   # неизвестная операция не деструктивно пропускается
        full = fn(out, **f.get("params", {}))
        m = f.get("mask")
        if m is not None:
            mask = np.asarray(m, dtype=np.float32)
            if mask.shape != out.shape[:2]:
                from .compositor import _resample_nn
                mask = _resample_nn(mask, out.shape[1], out.shape[0])
            out = out * (1 - mask[..., None]) + full * mask[..., None]
        else:
            out = full
    return out.astype(np.float32)


def apply_adjustment(rgba: np.ndarray, payload: dict) -> np.ndarray:
    """Adjustment-слой (CLR): payload {"op", "params"} применяется к
    нижележащему backdrop."""
    fn = OPERATIONS.get(payload.get("op"))
    if fn is None:
        return rgba
    opa = float(payload.get("opacity", 1.0))
    full = fn(rgba, **payload.get("params", {}))
    return (rgba * (1 - opa) + full * opa).astype(np.float32)
