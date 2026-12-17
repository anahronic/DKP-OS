# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.commands — команды, транзакции, история (undo/redo).

Каждая операция документа — Command с do/undo; команды группируются в
транзакции (атомарная отмена); полный журнал команд параллельно пишется
как «действие» (AUT: запись и воспроизведение действий = replay журнала
на чистом документе).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .document import Document, Layer


@dataclass
class Command:
    op: str
    params: dict = field(default_factory=dict)
    # инверсионные данные (для undo)
    _before: dict = field(default_factory=dict)

    def describe(self) -> dict:
        return {"op": self.op, "params": {k: v for k, v in self.params.items()
                                          if not k.startswith("_")}}


class EditEngine:
    """Единое ядро правок: UI, автоматизация и CLI вызывают только его
    (архитектура §5).  Каждый вызов — команда с полным undo."""

    def __init__(self, doc: Document):
        self.doc = doc
        self.undo_stack: List[List[Command]] = []
        self.redo_stack: List[List[Command]] = []
        self._txn: Optional[List[Command]] = None
        # глубина undo-стека на момент сохранения (R1.3): undo/redo
        # возвращают документ к чистому состоянию, если вернулись к ней
        self._saved_depth: int = 0
        self.listeners: List[Callable] = []
        # AUT: журнал воспроизводимых действий
        self.action_log: List[dict] = []
        self.recording = False

    # ------------------------------------------------------------ транзакции
    def begin(self) -> None:
        if self._txn is not None:
            raise RuntimeError("nested transaction")
        self._txn = []

    def commit(self, label: str = "") -> None:
        if self._txn is None:
            raise RuntimeError("no transaction")
        if self._txn:
            # зафиксировать состояние «после» для layer_change (redo)
            for cmd in self._txn:
                if cmd.op == "layer_change" and not hasattr(cmd, "_after"):
                    layer = self.doc.layer(cmd.params["layer_id"])
                    if layer is not None:
                        cmd._after = {k: copy.deepcopy(getattr(layer, k))
                                      for k in cmd._before}
            self.undo_stack.append(self._txn)
            self.redo_stack.clear()
            if len(self.undo_stack) > 200:
                self.undo_stack = self.undo_stack[-100:]
            self._record_actions(self._txn)
        self._txn = None
        self._notify(label or (self._txn_name or ""))

    _txn_name: str = ""

    def transaction(self, label: str = ""):
        """Контекст-менеджер: with engine.transaction('рисование'):"""
        import contextlib

        @contextlib.contextmanager
        def _tx():
            self.begin()
            self._txn_name = label
            try:
                yield self
            except Exception:
                # откат незафиксированных изменений не требуется: команды
                # внутри транзакции применяются немедленно, но undo-данные
                # сохранены — отменяем применённую часть
                if self._txn:
                    for cmd in reversed(self._txn):
                        try:
                            self._undo_one(cmd)
                        except Exception:
                            pass
                self._txn = None
                raise
            self.commit(label)
            self._txn_name = ""
        return _tx()

    # ---------------------------------------------------------------- undo
    def mark_saved(self) -> None:
        """Зафиксировать точку сохранения: текущая глубина истории."""
        self._saved_depth = len(self.undo_stack)

    @property
    def at_saved_state(self) -> bool:
        return len(self.undo_stack) == self._saved_depth

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        txn = self.undo_stack.pop()
        for cmd in reversed(txn):
            self._undo_one(cmd)
        self.redo_stack.append(txn)
        self.doc.dirty = not self.at_saved_state
        self._notify("undo")
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        txn = self.redo_stack.pop()
        for cmd in txn:
            self._do_one(cmd)
        self.undo_stack.append(txn)
        self.doc.dirty = not self.at_saved_state
        self._notify("redo")
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self.redo_stack)

    # ------------------------------------------------------------ notify/log
    def _notify(self, label: str) -> None:
        for fn in self.listeners:
            fn(label)

    def _record_actions(self, txn: List[Command]) -> None:
        if self.recording:
            for cmd in txn:
                self.action_log.append(cmd.describe())

    # ============================================================ операции
    # каждая: begin → правка → commit; внутри пишутся пары do/undo

    def _do_one(self, cmd: Command) -> None:
        getattr(self, f"_op_{cmd.op}", lambda c: None)(cmd)

    def _undo_one(self, cmd: Command) -> None:
        getattr(self, f"_un_{cmd.op}", lambda c: None)(cmd)

    def _snap(self, layer_id: str, keys=("pixels", "mask", "visible", "opacity",
                                         "blend", "name", "offset_x", "offset_y",
                                         "filter_stack", "payload", "locked",
                                         "clip_to_below", "fill_opacity")) -> None:
        """Вызывается ПЕРЕД правкой: сохранить инверсионные данные в
        текущую транзакцию (или в последнюю открытую)."""
        layer = self.doc.layer(layer_id)
        if layer is None:
            raise KeyError(layer_id)
        if self._txn is None:
            self.begin()   # автотранзакция для одиночной команды
            self._autocommit = True
        cmd = Command(op="layer_change",
                      params={"layer_id": layer_id})
        cmd._before = {k: (copy.deepcopy(getattr(layer, k))
                           if not isinstance(getattr(layer, k), type(None))
                           or True else None) for k in keys}
        cmd._before = {k: copy.deepcopy(getattr(layer, k)) for k in keys}
        self._txn.append(cmd)
        self.doc._touch(f"edit:{layer_id}")

    _autocommit = False

    def _maybe_autocommit(self) -> None:
        if getattr(self, "_autocommit", False):
            self.commit()
            self._autocommit = False

    # --- прямые правки слоя (вызываются UI/CLI/скриптами) ---------------
    def set_layer_attr(self, layer_id: str, **attrs) -> None:
        self._snap(layer_id)
        layer = self.doc.layer(layer_id)
        for k, v in attrs.items():
            setattr(layer, k, v)
        self._maybe_autocommit()

    def paint_pixels(self, layer_id: str, x: int, y: int, patch) -> None:
        """Наложить патч (float32 RGBA) в (x, y) поверх пикселей слоя."""
        self._snap(layer_id)
        layer = self.doc.layer(layer_id)
        if layer.pixels is None:
            raise TypeError("not a raster layer")
        patch = np.asarray(patch, dtype=np.float32)
        h, w = patch.shape[:2]
        ph, pw = layer.pixels.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(pw, x + w), min(ph, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        sub = patch[y0 - y:y1 - y, x0 - x:x1 - x]
        region = layer.pixels[y0:y1, x0:x1]
        # альфа-композиция мазков поверх существующего содержимого
        s_a = sub[..., 3:4]
        b_a = region[..., 3:4]
        out_a = s_a + b_a * (1.0 - s_a)
        with np.errstate(divide="ignore", invalid="ignore"):
            out_rgb = (sub[..., :3] * s_a +
                       region[..., :3] * b_a * (1.0 - s_a)) / np.maximum(out_a, 1e-12)
        out_rgb = np.where(out_a > 1e-12, out_rgb, 0.0)
        layer.pixels[y0:y1, x0:x1] = np.concatenate(
            [out_rgb, out_a], axis=-1).astype(np.float32)
        self._maybe_autocommit()

    def replace_pixels(self, layer_id: str, pixels) -> None:
        """Полная замена пикселей (импорт, трансформация всего слоя)."""
        self._snap(layer_id)
        layer = self.doc.layer(layer_id)
        layer.pixels = pixels
        self._maybe_autocommit()

    def fill_selection(self, layer_id: str, color, selection=None) -> None:
        self._snap(layer_id)
        layer = self.doc.layer(layer_id)
        from .color import f32_to_u8
        fill_px = np.zeros_like(layer.pixels)
        fill_px[..., 0], fill_px[..., 1], fill_px[..., 2] = color[0], color[1], color[2]
        fill_px[..., 3] = 1.0
        if selection is not None:
            fill_px[..., 3] *= selection[..., None]
        from .color import composite_rgba
        layer.pixels = composite_rgba(layer.pixels, fill_px)
        self._maybe_autocommit()

    # --- структурные операции -------------------------------------------
    def add_layer(self, layer: Layer, index: Optional[int] = None) -> None:
        cmd = Command(op="add_layer",
                      params={"layer": layer, "index": index})
        self._do_one(cmd)
        if self._txn is None:
            self.begin(); self._txn.append(cmd); self.commit()
        else:
            self._txn.append(cmd)

    def remove_layer(self, layer_id: str) -> None:
        cmd = Command(op="remove_layer", params={"layer_id": layer_id})
        self._do_one(cmd)
        if self._txn is None:
            self.begin(); self._txn.append(cmd); self.commit()
        else:
            self._txn.append(cmd)

    # ============================================================ движки op/un
    def _op_layer_change(self, cmd: Command) -> None:
        # применение уже произошло до записи (правки in-place); повтор
        # (redo) воспроизводит сохранённые атрибуты как целевые
        if not cmd._before:
            return
        layer = self.doc.layer(cmd.params["layer_id"])
        if layer is None or not hasattr(cmd, "_after"):
            return
        for k, v in cmd._after.items():
            setattr(layer, k, copy.deepcopy(v))

    def _un_layer_change(self, cmd: Command) -> None:
        layer = self.doc.layer(cmd.params["layer_id"])
        if layer is None or not cmd._before:
            return
        if not hasattr(cmd, "_after"):
            cmd._after = {k: copy.deepcopy(getattr(layer, k))
                          for k in cmd._before}
        for k, v in cmd._before.items():
            setattr(layer, k, copy.deepcopy(v))

    def _op_add_layer(self, cmd: Command) -> None:
        self.doc.add_layer(cmd.params["layer"], cmd.params["index"])

    def _un_add_layer(self, cmd: Command) -> None:
        self.doc.remove_layer(cmd.params["layer"].layer_id)

    def _op_remove_layer(self, cmd: Command) -> None:
        layer = self.doc.layer(cmd.params["layer_id"])
        cmd._before["layer"] = layer
        cmd._before["index"] = self.doc.layers.index(layer)
        self.doc.remove_layer(cmd.params["layer_id"])

    def _un_remove_layer(self, cmd: Command) -> None:
        self.doc.add_layer(cmd._before["layer"], cmd._before["index"])

    # history для _op_layer_change при autocommit: сохранить "после"
    def _snap_done(self, layer_id: str) -> None:
        """После правок in-place зафиксировать состояние «после» в
        последней команде layer_change (для redo)."""
        layer = self.doc.layer(layer_id)
        if self._txn:
            for cmd in reversed(self._txn):
                if cmd.op == "layer_change" and \
                        cmd.params.get("layer_id") == layer_id:
                    cmd._after = {k: copy.deepcopy(getattr(layer, k))
                                  for k in cmd._before}
                    break


import numpy as np  # noqa: E402  (используется в paint/fill)
