# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.color — цветовые преобразования и режимы смешивания.

Математика смешивания — numpy, работает и с uint8, и с float32 (straight
alpha, не premultiplied).  Гамма-корректное смешивание — опция документа
(см. Document.linear_blend): по умолчанию смешивание в гамма-пространстве
(как в большинстве редакторов), опционально — в линейном.
"""
from __future__ import annotations

import numpy as np

# ---------------------------------------------------------------------------
# режимы смешивания (b = backdrop, s = source, оба в [0,1], straight alpha)
# ---------------------------------------------------------------------------

def _nv(x):
    return np.nan_to_num(x)


def blend_normal(b, s):
    return s


def blend_multiply(b, s):
    return b * s


def blend_screen(b, s):
    return b + s - b * s


def blend_darken(b, s):
    return np.minimum(b, s)


def blend_lighten(b, s):
    return np.maximum(b, s)


def blend_difference(b, s):
    return np.abs(b - s)


def blend_add(b, s):
    return np.clip(b + s, 0.0, 1.0)


def blend_subtract(b, s):
    return np.clip(b - s, 0.0, 1.0)


def blend_overlay(b, s):
    return np.where(b <= 0.5, 2.0 * b * s, 1.0 - 2.0 * (1.0 - b) * (1.0 - s))


def blend_soft_light(b, s):
    # формула W3C (SVG compositing)
    return _nv((1.0 - 2.0 * s) * b * b + 2.0 * s * b)


def blend_hard_light(b, s):
    return blend_overlay(s, b)


def blend_color_dodge(b, s):
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(s >= 1.0, 1.0, np.minimum(1.0, b / (1.0 - s)))
    return _nv(r)


def blend_color_burn(b, s):
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(s <= 0.0, 0.0, 1.0 - np.minimum(1.0, (1.0 - b) / s))
    return _nv(r)


def blend_exclusion(b, s):
    return b + s - 2.0 * b * s


BLEND_MODES = {
    "normal": blend_normal,
    "multiply": blend_multiply,
    "screen": blend_screen,
    "darken": blend_darken,
    "lighten": blend_lighten,
    "difference": blend_difference,
    "add": blend_add,
    "subtract": blend_subtract,
    "overlay": blend_overlay,
    "soft_light": blend_soft_light,
    "hard_light": blend_hard_light,
    "color_dodge": blend_color_dodge,
    "color_burn": blend_color_burn,
    "exclusion": blend_exclusion,
}


def composite_rgba(backdrop, source, opacity=1.0, mode="normal"):
    """Смешать source поверх backdrop (оба float32 RGBA в [0,1], straight
    alpha), вернуть результат float32 RGBA.  opacity — скаляр."""
    b_rgb = backdrop[..., :3]
    b_a = backdrop[..., 3:4]
    s_rgb = source[..., :3]
    s_a = source[..., 3:4] * opacity
    fn = BLEND_MODES.get(mode, blend_normal)
    blended = fn(b_rgb, s_rgb)
    out_a = s_a + b_a * (1.0 - s_a)
    with np.errstate(divide="ignore", invalid="ignore"):
        out_rgb = (blended * s_a + b_rgb * b_a * (1.0 - s_a)) / np.maximum(out_a, 1e-12)
    out_rgb = np.where(out_a > 1e-12, out_rgb, 0.0)
    return np.concatenate([out_rgb, out_a], axis=-1).astype(np.float32)


# ---------------------------------------------------------------------------
# цветовые пространства
# ---------------------------------------------------------------------------

def srgb_to_linear(c):
    """Воспринимаемая гамма sRGB -> линейная (piecewise)."""
    c = np.asarray(c, dtype=np.float32)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.asarray(c, dtype=np.float32)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.maximum(c, 0.0) ** (1.0 / 2.4) - 0.055)


def rgb_to_hsv(rgb):
    """RGB (…,3) в [0,1] -> HSV (…,3)."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = rgb.max(axis=-1)
    mn = rgb.min(axis=-1)
    df = mx - mn
    h = np.zeros_like(mx)
    m = (mx > 0) & (df > 1e-12)
    rm = df > 1e-12
    h = np.where((mx == r) & rm, (60.0 * ((g - b) / df) % 360.0), h)
    h = np.where((mx == g) & rm, (60.0 * ((b - r) / df) + 120.0), h)
    h = np.where((mx == b) & rm, (60.0 * ((r - g) / df) + 240.0), h)
    s = np.where(mx > 0, df / np.maximum(mx, 1e-12), 0.0)
    return np.stack([h, s, mx], axis=-1)


def hsv_to_rgb(hsv):
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    c = v * s
    hp = (h % 360.0) / 60.0
    x = c * (1.0 - np.abs(hp % 2.0 - 1.0))
    z = np.zeros_like(c)
    r = np.select([(hp < 1), (hp < 2), (hp < 3), (hp < 4), (hp < 5)],
                  [c, x, z, z, x]) + v - c
    g = np.select([(hp < 1), (hp < 2), (hp < 3), (hp < 4), (hp < 5)],
                  [x, c, c, x, z]) + v - c
    b = np.select([(hp < 1), (hp < 2), (hp < 3), (hp < 4), (hp < 5)],
                  [z, z, x, c, c]) + v - c
    return np.stack([r, g, b], axis=-1)


def rgb_to_grayscale(rgb):
    """Канонические веса Rec. 709 (как в редакторах)."""
    return (rgb * np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)).sum(axis=-1, keepdims=True)


def rgb_to_cmyk(rgb):
    """Наивное преобразование без ICC (для экспорта; настоящий CMYK-путь —
    через профиль, см. io/pdfx и CLR-требования реестра)."""
    k = 1.0 - rgb.max(axis=-1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        c = np.where(k < 1.0, (1.0 - rgb[..., 0:1] - k) / np.maximum(1.0 - k, 1e-12), 0.0)
        m = np.where(k < 1.0, (1.0 - rgb[..., 1:2] - k) / np.maximum(1.0 - k, 1e-12), 0.0)
        y = np.where(k < 1.0, (1.0 - rgb[..., 2:3] - k) / np.maximum(1.0 - k, 1e-12), 0.0)
    return np.concatenate([c, m, y, k], axis=-1)


def cmyk_to_rgb(cmyk):
    rgb = 1.0 - cmyk[..., :3] * (1.0 - cmyk[..., 3:4]) - cmyk[..., 3:4]
    return np.clip(rgb, 0.0, 1.0)


def rgb_to_lab(rgb):
    """sRGB -> CIE Lab (D65).  Численно стабильно; используется в
    color-based выделениях и корректировках."""
    lin = srgb_to_linear(rgb)
    m = np.array([[0.4124564, 0.3575761, 0.1804375],
                  [0.2126729, 0.7151522, 0.0721750],
                  [0.0193339, 0.1191920, 0.9503041]], dtype=np.float32)
    xyz = lin @ m.T
    white = np.array([0.95047, 1.0, 1.08883], dtype=np.float32)
    t = xyz / white
    delta = 6.0 / 29.0
    f = np.where(t > delta ** 3, np.cbrt(t), t / (3 * delta ** 2) + 4.0 / 29.0)
    L = 116.0 * f[..., 1:2] - 16.0
    a = 500.0 * (f[..., 0:1] - f[..., 1:2])
    b = 200.0 * (f[..., 1:2] - f[..., 2:3])
    return np.concatenate([L, a, b], axis=-1)


def u8_to_f32(arr_u8):
    return (arr_u8.astype(np.float32) / 255.0)


def f32_to_u8(arr_f32):
    return (np.clip(arr_f32, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
