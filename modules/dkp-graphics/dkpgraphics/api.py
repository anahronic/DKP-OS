# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.api — встроенный API редактора (AUT: скрипты и плагины).

Единая точка входа для UI, скриптов и CLI: тот же EditEngine, тот же
реестр действий.  Скрипты получают ограниченный фасад (без доступа к
файловой системе за пределами явных операций).
"""
from __future__ import annotations

from typing import List, Optional

import numpy as np

from .core import automation
from .core.brush import BrushParams, StrokePoint, reference_stroke
from .core.commands import EditEngine
from .core.document import Document, Layer
from .core.filters import OPERATIONS


class StudioAPI:
    """Фасад редактора для скриптов/плагинов/CLI."""

    def __init__(self):
        self.doc: Optional[Document] = None
        self.engine: Optional[EditEngine] = None

    # документ
    def new(self, width: int, height: int, name: str = "Untitled",
            dpi: float = 96.0) -> dict:
        self.doc = Document(width, height, name=name, dpi=dpi)
        self.engine = EditEngine(self.doc)
        return self.doc.summary()

    def open(self, path: str) -> dict:
        from .io.native import load_document
        self.doc = load_document(path)
        self.engine = EditEngine(self.doc)
        return self.doc.summary()

    def save(self, path: Optional[str] = None) -> dict:
        from .io.native import save_document
        if self.doc is None:
            raise RuntimeError("нет открытого документа")
        return save_document(self.doc, path or self.doc.saved_path
                             or "api.dkpg")

    # слои
    def add_raster(self, name: str = "Слой") -> str:
        l = self.doc.new_raster(name)
        return l.layer_id

    def add_adjustment(self, op: str, params: Optional[dict] = None) -> str:
        l = Layer(layer_id=f"ADJ-{len(self.doc.layers)}", name=op,
                  kind="adjustment",
                  payload={"op": op, "params": params or {}})
        self.doc.add_layer(l)
        return l.layer_id

    def add_filter(self, layer_id: str, op: str,
                   params: Optional[dict] = None) -> int:
        layer = self.doc.layer(layer_id)
        if layer is None:
            raise KeyError(layer_id)
        if op not in OPERATIONS:
            raise KeyError(f"нет такой операции: {op}")
        layer.filter_stack.append({"op": op, "params": params or {},
                                  "enabled": True})
        return len(layer.filter_stack) - 1

    def set_attr(self, layer_id: str, **attrs) -> None:
        self.engine.set_layer_attr(layer_id, **attrs)

    def fill(self, layer_id: str, color, selection=None) -> None:
        self.engine.fill_selection(layer_id, color, selection)

    def paint(self, layer_id: str, points: List[dict],
              brush: Optional[dict] = None) -> None:
        """points: [{x, y, pressure, tilt}] — программный мазок."""
        from .core.brush import BrushEngine
        b = BrushParams(**(brush or {}))
        be = BrushEngine(self.engine)
        be.begin_stroke(layer_id, b, StrokePoint(
            points[0]["x"], points[0]["y"],
            points[0].get("pressure", 0.5), points[0].get("tilt", 0.0)))
        for p in points[1:]:
            be.move(StrokePoint(p["x"], p["y"], p.get("pressure", 0.5),
                                p.get("tilt", 0.0)))
        be.end_stroke("API-мазок")

    # экспорт
    def export_png(self, out: str, quality: int = 92) -> dict:
        from .core.compositor import render_u8
        from .io.raster import save_image
        return save_image(render_u8(self.doc), out, quality=quality)

    def export(self, out: str, fmt: str = "png", **kw) -> dict:
        ext = "." + fmt.lower().lstrip(".")
        if ext == ".dkpg":
            return self.save(out)
        if ext == ".ora":
            from .io import exchange
            return exchange.export_ora(self.doc, out)
        if ext == ".svg":
            from .io import exchange
            return exchange.export_svg(self.doc, out)
        from .core.compositor import render_u8
        from .io.raster import save_image
        return save_image(render_u8(self.doc), out, **kw)

    def render(self) -> np.ndarray:
        from .core.compositor import render
        return render(self.doc)

    # действия (AUT)
    def actions(self) -> List[str]:
        return sorted(automation.ACTIONS)

    def run_action(self, name: str, params: Optional[dict] = None) -> None:
        automation.run_action(self.doc, self.engine, name, params or {})

    def undo(self) -> bool:
        return self.engine.undo()

    def redo(self) -> bool:
        return self.engine.redo()
