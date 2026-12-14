# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.anim — покадровая анимация (ANI).

Кадры, экспозиция, onion skin, метки, циклы, кадровые параметры слоёв
(Layer.anim), экспорт: PNG-последовательность, APNG, GIF, WebP.
3D-референсы glTF/GLB — интерфейс импорта (trimesh при наличии).
"""
from __future__ import annotations

from typing import List, Optional

import numpy as np

from ..core.compositor import render
from ..core.document import Document, Layer


def ensure_frames(doc: Document, frame_count: int) -> None:
    doc.animation["frame_count"] = max(1, int(frame_count))


def set_layer_frame(doc: Document, layer_id: str, frame: int,
                    visible: Optional[bool] = None,
                    offset_x: Optional[int] = None,
                    offset_y: Optional[int] = None,
                    opacity: Optional[float] = None) -> None:
    """Кадровые параметры слоя (кадры с 0)."""
    layer = doc.layer(layer_id)
    if layer is None:
        raise KeyError(layer_id)
    frame_count = doc.animation.get("frame_count", 1)
    if not 0 <= frame < frame_count:
        raise ValueError(f"кадр {frame} вне диапазона 0..{frame_count - 1}")
    fr = layer.anim.setdefault(str(frame), {})
    if visible is not None:
        fr["visible"] = bool(visible)
    if offset_x is not None:
        fr["offset_x"] = int(offset_x)
    if offset_y is not None:
        fr["offset_y"] = int(offset_y)
    if opacity is not None:
        fr["opacity"] = float(opacity)


def set_exposure(doc: Document, frame: int, ticks: int) -> None:
    doc.animation.setdefault("exposure", {})[str(frame)] = max(1, int(ticks))


def set_loop(doc: Document, loop_start: int, loop_end: int) -> None:
    doc.animation["loop"] = {"start": int(loop_start), "end": int(loop_end)}


def set_marker(doc: Document, frame: int, text: str) -> None:
    doc.animation.setdefault("markers", {})[str(frame)] = text


def frame_layer_visible(layer: Layer, frame: int) -> bool:
    if not layer.visible:
        return False
    fr = (layer.anim or {}).get(str(frame))
    if fr and "visible" in fr:
        return fr["visible"]
    return layer.visible


def render_frame(doc: Document, frame: int, **kw) -> np.ndarray:
    """Рендер кадра с учётом кадровой видимости/прозрачности слоёв."""
    frame_count = doc.animation.get("frame_count", 1)
    if not 0 <= frame < frame_count:
        raise ValueError(f"кадр {frame} вне 0..{frame_count - 1}")
    saved_vis, saved_op = {}, {}
    try:
        for l in doc.layers:
            saved_vis[l.layer_id] = l.visible
            l.visible = frame_layer_visible(l, frame)
            fr = (l.anim or {}).get(str(frame))
            if fr and "opacity" in fr:
                saved_op[l.layer_id] = l.opacity
                l.opacity = fr["opacity"]
        return render(doc, frame=frame, **kw)
    finally:
        for l in doc.layers:
            l.visible = saved_vis.get(l.layer_id, l.visible)
            if l.layer_id in saved_op:
                l.opacity = saved_op[l.layer_id]


def onion_skin_frames(doc: Document, frame: int,
                      before: int = 1, after: int = 1) -> List[dict]:
    frame_count = doc.animation.get("frame_count", 1)
    out = []
    for d in range(1, before + 1):
        f = frame - d
        if f >= 0:
            out.append({"frame": f, "tint": "red",
                        "alpha": max(0.1, 0.4 - 0.1 * (d - 1))})
    for d in range(1, after + 1):
        f = frame + d
        if f < frame_count:
            out.append({"frame": f, "tint": "green",
                        "alpha": max(0.1, 0.4 - 0.1 * (d - 1))})
    return out


def render_all_frames(doc: Document, **kw) -> List[np.ndarray]:
    return [render_frame(doc, i, **kw)
            for i in range(doc.animation.get("frame_count", 1))]


# ------------------------------------------------------------- 3D-референсы

def import_gltf_reference(path: str, output_size: int = 512,
                          angle_deg: float = 30.0) -> dict:
    """3D-референс glTF/GLB для иллюстрации/комиксов (ANI): силуэтная
    проекция через trimesh, если пакет установлен."""
    try:
        import trimesh
    except ImportError:
        return {
            "ok": False,
            "reason": "пакет trimesh не установлен в этой сборке "
                      "(интерфейс готов; см. FEATURE_REGISTRY.md ANI-14)",
        }
    try:
        scene = trimesh.load(path)
    except Exception as e:
        return {"ok": False, "reason": f"не удалось загрузить: {e}"}
    geoms = scene.dump() if hasattr(scene, "dump") else [scene]
    if not isinstance(geoms, list):
        geoms = [geoms]
    meshes = [g for g in geoms if hasattr(g, "vertices")]
    if not meshes:
        return {"ok": False, "reason": "нет геометрии в файле"}
    import math
    a = math.radians(angle_deg)
    rot = trimesh.transformations.rotation_matrix(a, [0, 1, 0])
    verts = [m.vertices @ rot[:3, :3].T + rot[:3, 3] for m in meshes]
    all_v = np.vstack(verts)
    mn, mx = all_v.min(axis=0), all_v.max(axis=0)
    span = np.maximum(mx - mn, 1e-9)
    norm = (all_v - mn) / span
    h = w = output_size
    mask = np.zeros((h, w), dtype=np.float32)
    for v in norm:
        xs = (v[:, 0] * (w - 1)).astype(int)
        ys = ((1.0 - v[:, 1]) * (h - 1)).astype(int)
        mask[ys, xs] = 1.0
    from scipy.ndimage import binary_dilation
    mask = binary_dilation(mask > 0, iterations=1).astype(np.float32)
    rgba = np.zeros((h, w, 4), dtype=np.float32)
    rgba[..., 0], rgba[..., 1], rgba[..., 2] = 0.6, 0.6, 0.65
    rgba[..., 3] = mask * 0.8
    return {"ok": True, "rgba": rgba, "meshes": len(meshes)}
