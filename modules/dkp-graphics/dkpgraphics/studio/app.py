# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.studio.app — рабочая область редактора (R1.2).

GraphicsWorkspace — QWidget с холстом, панелями, инструментами и
таймлайном: встраивается в окно-обёртку (автономный запуск) И в штатную
вкладку DKP-OS (dkpgraphics.adapters.dkpos.GraphicsTab) — одна и та же
рабочая область, один движок правок.

Холст: зум/панорамирование/планшетный ввод (нажим/наклон); поворот вида.
"""
from __future__ import annotations

import math
import os
from typing import Optional

import numpy as np

from PySide6 import QtCore, QtGui, QtWidgets

from ..core import anim as anim_mod
from ..core import automation
from ..core.brush import BrushEngine, BrushParams, StrokePoint
from ..core.commands import EditEngine
from ..core.document import Document, Layer
from ..core.selection import Selection
from ..core.text import make_text_payload
from ..core.vector import make_vector_payload, shape_ellipse, shape_rect
from ..adapters.i18n import is_rtl, tr

APP_NAME = "DKP Graphics Studio"
TOOLS = ["brush", "eraser", "fill", "text", "rect", "ellipse", "lasso",
         "wand", "move", "smudge"]
# Названия инструментов для интерфейса (DKP OS: переводы оболочки RU/EN/HE); идентификаторы — внутренние.
TOOL_TITLES = {"brush": "Кисть", "eraser": "Ластик", "fill": "Заливка", "text": "Текст",
               "rect": "Прямоугольник", "ellipse": "Эллипс", "lasso": "Лассо",
               "wand": "Волшебная палочка", "move": "Перемещение", "smudge": "Палец"}
BLEND_TITLES = {"normal": "Обычный", "multiply": "Умножение", "screen": "Экран",
                "overlay": "Перекрытие", "soft_light": "Мягкий свет"}


class CanvasView(QtWidgets.QGraphicsView):
    """Холст: зум колесом, панорамирование пробелом/средней кнопкой,
    планшетный ввод с нажимом (давление, наклон), поворот вида."""

    tablet_input = QtCore.Signal(object)      # StrokePoint
    cursor_moved = QtCore.Signal(float, float)

    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self._scene = QtWidgets.QGraphicsScene()
        self.setScene(self._scene)
        # DKP OS: тайловый холст — рисуются только видимые изменённые тайлы (прежде — весь документ на мазок)
        from .canvas import TiledCanvasItem
        self.item = TiledCanvasItem(studio)
        self._scene.addItem(self.item)
        self.setViewportUpdateMode(QtWidgets.QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setRenderHints(QtGui.QPainter.RenderHint(
            QtGui.QPainter.RenderHint.Antialiasing))
        self.zoom = 1.0
        self.rotation = 0.0
        self.panning = False
        self._pan_start = None
        self.show_grid = False

    def refresh(self) -> None:
        """Изменённые области перерисовываются сами (Document.region_listeners); здесь — только размер сцены."""
        doc = self.studio.doc
        if self.item._doc is not doc:
            self.item.bind(doc)
        self._scene.setSceneRect(0, 0, doc.width, doc.height)
        self.item.update()

    def drawForeground(self, painter, rect) -> None:
        """Пиксельная сетка — только видимая часть и только при сильном увеличении."""
        if not self.show_grid or self.zoom < 4.0:
            return
        pen = QtGui.QPen(QtGui.QColor(255, 255, 255, 60), 0)
        painter.setPen(pen)
        doc = self.studio.doc
        x0, x1 = max(0, int(rect.left())), min(doc.width, int(rect.right()) + 1)
        y0, y1 = max(0, int(rect.top())), min(doc.height, int(rect.bottom()) + 1)
        for x in range(x0, x1 + 1):
            painter.drawLine(QtCore.QLineF(x, y0, x, y1))
        for y in range(y0, y1 + 1):
            painter.drawLine(QtCore.QLineF(x0, y, x1, y))

    def wheelEvent(self, e) -> None:
        if e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            factor = 1.1 if e.angleDelta().y() > 0 else 0.9
            self.zoom = max(0.02, min(64.0, self.zoom * factor))
            self.apply_view()
        else:
            super().wheelEvent(e)

    def apply_view(self) -> None:
        self.setTransform(QtGui.QTransform().scale(self.zoom, self.zoom))
        self.studio.status(f"зум {round(self.zoom * 100)}%")

    def keyPressEvent(self, e) -> None:
        if e.key() == QtCore.Qt.Key.Key_Space:
            self.panning = True
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:
        if e.key() == QtCore.Qt.Key.Key_Space:
            self.panning = False
            self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        super().keyReleaseEvent(e)

    def mousePressEvent(self, e) -> None:
        if self.panning or e.button() == QtCore.Qt.MouseButton.MiddleButton:
            self._pan_start = (e.position().x(), e.position().y(),
                                self.horizontalScrollBar().value(),
                                self.verticalScrollBar().value())
            return
        pos = self.map_to_doc(e.position())
        self.studio.tool_down(pos, pressure=0.5, tilt=0.0)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:
        pos = self.map_to_doc(e.position())
        self.cursor_moved.emit(pos[0], pos[1])
        if self._pan_start:
            sx, sy, hv, vv = self._pan_start
            self.horizontalScrollBar().setValue(
                int(hv - (e.position().x() - sx)))
            self.verticalScrollBar().setValue(
                int(vv - (e.position().y() - sy)))
            return
        if self.studio.tool_active:
            self.studio.tool_move(pos, pressure=0.5, tilt=0.0)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        self._pan_start = None
        if self.studio.tool_active:
            self.studio.tool_up()
        super().mouseReleaseEvent(e)

    def tabletEvent(self, e) -> None:
        """Планшет: давление/наклон — в динамику кисти (PNT)."""
        pos = self.map_to_doc(e.position())
        pressure = e.pressure() if e.pointerType() != \
            QtGui.QPointingDevice.PointerType.Unknown else 0.5
        tilt = 0.5
        try:
            tilt = min(1.0, abs(e.xTilt()) / 60.0 + abs(e.yTilt()) / 60.0)
        except Exception:
            pass
        if e.type() == QtCore.QEvent.Type.TabletPress:
            self.studio.tool_down(pos, pressure=pressure, tilt=tilt)
        elif e.type() == QtCore.QEvent.Type.TabletMove:
            self.studio.tool_move(pos, pressure=pressure, tilt=tilt)
        elif e.type() == QtCore.QEvent.Type.TabletRelease:
            self.studio.tool_up()
        e.accept()

    def map_to_doc(self, pos) -> tuple:
        sp = self.mapToScene(int(pos.x()), int(pos.y()))
        return (sp.x(), sp.y())


class LayersPanel(QtWidgets.QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.list = QtWidgets.QListWidget()
        self.list.setAccessibleName(tr("Слои"))
        self.list.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        form = QtWidgets.QFormLayout(self)
        form.addWidget(self.list)
        buttons = QtWidgets.QHBoxLayout()
        for text, tip, fn in (("+", "Добавить слой", studio.add_layer),
                              ("⤒", "Поднять слой", studio.raise_layer),
                              ("⤓", "Опустить слой", studio.lower_layer),
                              ("🗑", "Удалить слой", studio.delete_layer)):
            b = QtWidgets.QPushButton(text)
            b.setToolTip(tr(tip))
            b.setAccessibleName(tr(tip))
            b.clicked.connect(fn)
            buttons.addWidget(b)
        form.addRow(buttons)
        self.list.currentRowChanged.connect(self._select)

    def refresh(self) -> None:
        self.list.clear()
        for l in reversed(self.studio.doc.layers):
            if l.kind == "group_end":
                continue
            label = f"{'📁 ' if l.kind == 'group' else ''}{l.name}"
            item = QtWidgets.QListWidgetItem(label)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, l.layer_id)
            self.list.addItem(item)

    def _select(self, row) -> None:
        item = self.list.item(row) if row >= 0 else None
        if item:
            self.studio.active_layer_id = item.data(
                QtCore.Qt.ItemDataRole.UserRole)

    def _menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        if not item:
            return
        lid = item.data(QtCore.Qt.ItemDataRole.UserRole)
        l = self.studio.doc.layer(lid)
        if l is None:
            return
        menu = QtWidgets.QMenu(self)
        menu.addAction(tr("Переименовать"), lambda: self.studio.rename_layer(lid))
        menu.addAction(tr("Дублировать"), lambda: self.studio.duplicate_layer(lid))
        menu.addSection(tr("Режим смешивания"))
        for mode in ("normal", "multiply", "screen", "overlay", "soft_light"):
            act = menu.addAction(tr(BLEND_TITLES[mode]), lambda m=mode: self.studio.set_blend(lid, m))
            act.setCheckable(True)
            act.setChecked(l.blend == mode)
        menu.addSection(tr("Прозрачность"))
        op = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        op.setRange(0, 100)
        op.setValue(int(l.opacity * 100))
        op.setAccessibleName(tr("Прозрачность слоя"))
        wa = QtWidgets.QWidgetAction(menu)
        wa.setDefaultWidget(op)
        menu.addAction(wa)
        op.valueChanged.connect(
            lambda v, lid=lid: self.studio.set_opacity(lid, v / 100.0))
        menu.exec(self.list.mapToGlobal(pos))


class TimelinePanel(QtWidgets.QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        layout = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        self.spin_frames = QtWidgets.QSpinBox()
        self.spin_frames.setRange(1, 999)
        self.spin_frames.setValue(1)
        self.spin_frames.setAccessibleName(tr("Количество кадров"))
        bar.addWidget(QtWidgets.QLabel(tr("Кадры:")))
        bar.addWidget(self.spin_frames)
        self.btn_onion = QtWidgets.QCheckBox(tr("Соседние кадры"))
        self.btn_onion.setToolTip(tr("Показывать соседние кадры полупрозрачными (калька)"))
        self.btn_onion.setChecked(True)
        bar.addWidget(self.btn_onion)
        self.frame = QtWidgets.QSpinBox()
        self.frame.setRange(0, 0)
        self.frame.setAccessibleName(tr("Текущий кадр"))
        bar.addWidget(QtWidgets.QLabel(tr("Кадр:")))
        bar.addWidget(self.frame)
        bar.addStretch(1)
        btn_add_frame = QtWidgets.QPushButton(tr("+ кадр"))
        btn_add_frame.clicked.connect(self.add_frame)
        bar.addWidget(btn_add_frame)
        layout.addLayout(bar)
        self.frames_bar = QtWidgets.QHBoxLayout()
        self.refresh_frames()
        layout.addLayout(self.frames_bar)
        self.spin_frames.valueChanged.connect(self.set_frames)
        self.frame.valueChanged.connect(self.goto_frame)
        self.btn_onion.toggled.connect(
            lambda v: setattr(self.studio, "onion", v))

    def set_frames(self, n: int) -> None:
        anim_mod.ensure_frames(self.studio.doc, n)
        self.frame.setRange(0, max(0, n - 1))
        self.refresh_frames()
        self.studio.refresh_all()

    def add_frame(self) -> None:
        self.spin_frames.setValue(self.spin_frames.value() + 1)

    def goto_frame(self, f: int) -> None:
        self.studio.current_frame = f
        self.studio.refresh_all()

    def refresh_frames(self) -> None:
        while self.frames_bar.count():
            item = self.frames_bar.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        n = self.studio.doc.animation.get("frame_count", 1)
        for i in range(n):
            btn = QtWidgets.QPushButton(str(i))
            btn.setCheckable(True)
            btn.setChecked(i == self.studio.current_frame)
            btn.clicked.connect(lambda _=False, i=i: self.frame.setValue(i))
            self.frames_bar.addWidget(btn)
        self.frames_bar.addStretch(1)


class GraphicsWorkspace(QtWidgets.QWidget):
    """Рабочая область редактора: холст, слои, инструменты, таймлайн.

    host: окно DKP-OS (метод status()) или None; on_modified: callback
    изменения dirty-состояния (вкладка излучает modifiedChanged).
    """

    def __init__(self, host=None, on_modified=None):
        super().__init__()
        self.host = host
        self._on_modified = on_modified
        self.doc = Document(1024, 768, name="Без имени")
        self.engine = EditEngine(self.doc)
        self.engine.listeners.append(lambda _l: self._history_changed())
        self.active_layer_id: Optional[str] = None
        self.tool = "brush"
        self.tool_active = False
        self.brush = BrushParams(size=24, color=(0.2, 0.3, 0.8, 1.0))
        self._brush_engine = BrushEngine(self.engine)
        self._stroke_points = []
        self.selection: Optional[Selection] = None
        self.current_frame = 0
        self.onion = True
        self._last_dirty = None
        self._build_ui()
        # стартовый слой — исходное состояние нового документа, не правка (не в истории)
        self.active_layer_id = self.doc.new_raster(tr("Слой 1")).layer_id
        self.canvas.item.bind(self.doc)
        self.refresh_all()
        self.doc.dirty = False

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        toolbar = QtWidgets.QToolBar(tr("Инструменты"))
        toolbar.setMovable(False)
        self._toolbar = toolbar
        for tool_id in TOOLS:
            act = QtGui.QAction(tr(TOOL_TITLES[tool_id]), self)
            act.setToolTip(f"{tr(TOOL_TITLES[tool_id])} (Ctrl+{TOOLS.index(tool_id) + 1})")
            act.setCheckable(True)
            act.setData(tool_id)
            act.triggered.connect(lambda c=False, t=tool_id: self.set_tool(t))
            act.setShortcut(f"Ctrl+{TOOLS.index(tool_id) + 1}")
            toolbar.addAction(act)
            self.addAction(act)
        self.size_spin = QtWidgets.QSpinBox()
        self.size_spin.setRange(1, 500)
        self.size_spin.setValue(24)
        self.size_spin.setAccessibleName(tr("Размер кисти"))
        toolbar.addWidget(QtWidgets.QLabel(tr("Размер:")))
        toolbar.addWidget(self.size_spin)
        self.size_spin.valueChanged.connect(
            lambda v: setattr(self.brush, "size", float(v)))
        root.addWidget(toolbar)

        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        root.addWidget(split, 1)
        self.canvas = CanvasView(self)
        split.addWidget(self.canvas)
        right = QtWidgets.QTabWidget()
        self.layers_panel = LayersPanel(self)
        right.addTab(self.layers_panel, tr("Слои"))
        self.history_list = QtWidgets.QListWidget()
        self.history_list.setAccessibleName(tr("История"))
        right.addTab(self.history_list, tr("История"))
        split.addWidget(right)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)

        self.timeline = TimelinePanel(self)
        root.addWidget(self.timeline)
        # иврит (DKP OS): панели справа налево; холст — всегда слева направо (координаты изображения)
        self.setLayoutDirection(QtCore.Qt.LayoutDirection.RightToLeft if is_rtl()
                                else QtCore.Qt.LayoutDirection.LeftToRight)
        self.canvas.setLayoutDirection(QtCore.Qt.LayoutDirection.LeftToRight)
        self.canvas.apply_view()
        self._emit_modified()

    # ------------------------------------------------------ документ/состояние
    def bind_document(self, doc: Document) -> None:
        self.doc = doc
        self.canvas.item.bind(doc)
        self.engine = EditEngine(doc)
        self.engine.listeners.append(lambda _l: self._history_changed())
        # кисти перезапускаются на новом движке (иначе — мазки в старый
        # документ; R1.2)
        self._brush_engine = BrushEngine(self.engine)
        self.active_layer_id = next(
            (l.layer_id for l in reversed(doc.layers) if l.kind == "raster"),
            None)
        self.timeline.spin_frames.setValue(doc.animation.get("frame_count", 1))
        self.timeline.frame.setRange(
            0, max(0, doc.animation.get("frame_count", 1) - 1))
        self.refresh_all()
        # открытие/импорт — исходное состояние, не правка (R1.2)
        doc.dirty = False
        self._last_dirty = False
        self._emit_modified()

    def _history_changed(self) -> None:
        self._emit_modified()
        if hasattr(self, "history_list"):
            self.refresh_history()

    def _emit_modified(self) -> None:
        dirty = bool(self.doc.dirty)
        if dirty != getattr(self, "_last_dirty", None):
            self._last_dirty = dirty
            if self._on_modified:
                self._on_modified(dirty)

    # ------------------------------------------------------------ слои
    def add_layer(self) -> None:
        from ..core.document import Layer, new_layer_pixels
        import uuid
        l = Layer(layer_id=f"L-{uuid.uuid4().hex[:10]}", name=tr(f"Слой {len(self.doc.layers) + 1}"), kind="raster",
                  pixels=new_layer_pixels(self.doc.width, self.doc.height))
        self.engine.add_layer(l)
        self.active_layer_id = l.layer_id
        self.refresh_all()

    def raise_layer(self) -> None:
        if self.active_layer_id:
            idx = next(i for i, l in enumerate(self.doc.layers)
                       if l.layer_id == self.active_layer_id)
            self.doc.reorder(self.active_layer_id, idx + 1)
            self.refresh_all()

    def lower_layer(self) -> None:
        if self.active_layer_id:
            idx = next(i for i, l in enumerate(self.doc.layers)
                       if l.layer_id == self.active_layer_id)
            self.doc.reorder(self.active_layer_id, idx - 1)
            self.refresh_all()

    def delete_layer(self) -> None:
        if self.active_layer_id:
            self.engine.remove_layer(self.active_layer_id)
            self.active_layer_id = next(
                (l.layer_id for l in reversed(self.doc.layers)
                 if l.kind == "raster"), None)
            self.refresh_all()

    def rename_layer(self, lid: str) -> None:
        l = self.doc.layer(lid)
        name, ok = QtWidgets.QInputDialog.getText(self, "Имя слоя",
                                                  "Имя:", text=l.name)
        if ok:
            self.engine.set_layer_attr(lid, name=name)
            self.refresh_all()

    def duplicate_layer(self, lid: str) -> None:
        l = self.doc.layer(lid)
        if l:
            self.engine.add_layer(l.duplicate(), self.doc.layers.index(l) + 1)
            self.refresh_all()

    def set_blend(self, lid: str, mode: str) -> None:
        if self.doc.layer(lid):
            self.engine.set_layer_attr(lid, blend=mode)
            self.refresh_all()

    def set_opacity(self, lid: str, v: float) -> None:
        if self.doc.layer(lid):
            self.engine.set_layer_attr(lid, opacity=float(v))
            self.refresh_all()

    # ------------------------------------------------------------ инструменты
    def set_tool(self, tool: str) -> None:
        self.tool = tool
        for a in self._toolbar.actions():
            if a.data() == tool:
                a.setChecked(True)

    def tool_down(self, pos, pressure=0.5, tilt=0.0) -> None:
        if self.active_layer_id is None:
            return
        x, y = pos
        self.tool_active = True
        if self.tool in ("brush", "eraser", "smudge"):
            self.brush.mode = {"brush": "paint", "eraser": "erase",
                               "smudge": "smudge"}[self.tool]
            self.brush.size = float(self.size_spin.value())
            self._brush_engine.begin_stroke(
                self.active_layer_id, self.brush,
                StrokePoint(x, y, pressure, tilt))
        elif self.tool == "fill":
            layer = self.doc.layer(self.active_layer_id)
            if layer is not None:
                self.engine.fill_selection(
                    self.active_layer_id, self.brush.color[:3],
                    self.selection.mask if self.selection else None)
            self.tool_active = False
            self._emit_modified()
        elif self.tool in ("rect", "ellipse", "lasso"):
            self._stroke_points = [(x, y)]
        elif self.tool == "text":
            text, ok = QtWidgets.QInputDialog.getText(
                self, "Текст", "Текст (иврит/русский/английский):",
                text="שלום Привет Hello")
            if ok and text:
                l = Layer(layer_id=f"T-{len(self.doc.layers)}",
                          name=text[:18], kind="text",
                          payload=make_text_payload(
                              text, size=self.size_spin.value() * 2,
                              color=self.brush.color))
                l.offset_x, l.offset_y = int(x), int(y)
                self.engine.add_layer(l)
                self.active_layer_id = l.layer_id
            self.tool_active = False
        elif self.tool == "wand":
            layer = self.doc.layer(self.active_layer_id)
            if layer is not None and layer.pixels is not None:
                self.selection = Selection.wand(
                    self.render_visible(), int(x), int(y))
                self.status(f"Выделено: {self.selection.area} пикс.")
            self.tool_active = False
        elif self.tool == "move":
            self._stroke_points = [(x, y)]

    def tool_move(self, pos, pressure=0.5, tilt=0.0) -> None:
        if not self.tool_active:
            return
        x, y = pos
        if self.tool in ("brush", "eraser", "smudge"):
            self._brush_engine.move(StrokePoint(x, y, pressure, tilt))
        elif self.tool in ("rect", "ellipse", "lasso", "move"):
            self._stroke_points.append((x, y))

    def tool_up(self) -> None:
        if not self.tool_active:
            return
        self.tool_active = False
        if self.tool in ("brush", "eraser", "smudge"):
            self._brush_engine.end_stroke("Мазок")
            self.refresh_history()
        elif self._stroke_points and len(self._stroke_points) >= 2:
            (x0, y0), (x1, y1) = self._stroke_points[0], \
                self._stroke_points[-1]
            if self.tool == "rect":
                p = shape_rect(min(x0, x1), min(y0, y1),
                               abs(x1 - x0), abs(y1 - y0))
                p.fill_color = self.brush.color
                p.stroke_width = 0
                self._add_vector(p)
            elif self.tool == "ellipse":
                p = shape_ellipse((x0 + x1) / 2, (y0 + y1) / 2,
                                  abs(x1 - x0) / 2, abs(y1 - y0) / 2)
                p.fill_color = self.brush.color
                p.stroke_width = 0
                self._add_vector(p)
            elif self.tool == "lasso" and len(self._stroke_points) > 2:
                self.selection = Selection.polygon(
                    self.doc.width, self.doc.height, self._stroke_points)
                self.status(f"Лассо: {self.selection.area} пикс.")
            elif self.tool == "move" and self.active_layer_id:
                layer = self.doc.layer(self.active_layer_id)
                if layer:
                    self.engine.set_layer_attr(self.active_layer_id, offset_x=layer.offset_x + int(x1 - x0),
                                               offset_y=layer.offset_y + int(y1 - y0))
        self._stroke_points = []
        self._emit_modified()
        self.canvas.refresh()

    def _add_vector(self, path) -> None:
        l = Layer(layer_id=f"V-{len(self.doc.layers)}", kind="vector",
                  name="Фигура", payload=make_vector_payload([path]))
        self.engine.add_layer(l)
        self.active_layer_id = l.layer_id

    def apply_filter(self, op: str) -> None:
        if self.active_layer_id is None:
            return
        layer = self.doc.layer(self.active_layer_id)
        if layer is None:
            return
        params = {"gaussian_blur": {"radius": 4.0},
                  "unsharp_mask": {"amount": 1.0, "radius": 2.0,
                                   "threshold": 0.02},
                  "noise": {"amount": 0.08},
                  "pixelate": {"size": 8},
                  "vignette": {"strength": 0.4}}.get(op, {})
        self.engine.set_layer_attr(layer.layer_id, filter_stack=list(layer.filter_stack) + [
            {"op": op, "params": params, "enabled": True}])
        self.refresh_all()

    # ------------------------------------------------------------ вид/рендер
    def render_visible(self) -> np.ndarray:
        return anim_mod.render_frame(self.doc, self.current_frame)

    def refresh_all(self) -> None:
        self.canvas.refresh()
        self.layers_panel.refresh()
        self.timeline.refresh_frames()
        self._emit_modified()

    def refresh_history(self) -> None:
        self.history_list.clear()
        for i, txn in enumerate(self.engine.undo_stack[-30:]):
            label = txn[0].params.get("layer_id", "")[:8]
            self.history_list.addItem(
                f"{i + 1}. {'; '.join({c.op for c in txn})} {label}")

    def toggle_grid(self) -> None:
        self.canvas.show_grid = not self.canvas.show_grid
        self.canvas.refresh()

    def apply_theme(self, dark: bool) -> None:
        from .theme import apply_theme
        apply_theme(self, dark)

    def undo(self) -> bool:
        if self.engine.undo():
            self.refresh_all()
            return True
        return False

    def redo(self) -> bool:
        if self.engine.redo():
            self.refresh_all()
            return True
        return False

    def set_engine(self, engine) -> None:
        """Движок правок с историей (например, после восстановления аварийной копии)."""
        self.engine = engine
        self.engine.listeners.append(lambda _l: self._history_changed())
        self._brush_engine = BrushEngine(self.engine)
        self.refresh_history()

    def status(self, msg: str) -> None:
        if self.host is not None and hasattr(self.host, "status"):
            self.host.status(msg)


class GraphicsStudio(QtWidgets.QMainWindow):
    """Автономное окно редактора (разработка/отдельный запуск).
    Внутри DKP-OS рабочая область встраивается вкладкой GraphicsTab
    (dkpgraphics.adapters.dkpos) — код редактирования один и тот же.
    """

    def __init__(self, host=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1280, 800)
        self._status_host = host
        self.workspace = GraphicsWorkspace(host=None)
        self._build_menus()
        self.setCentralWidget(self.workspace)
        self.workspace.status = self.status
        self.apply_theme(True)

    # делегирование рабочей области (совместимость API UI-тестов)
    @property
    def doc(self):
        return self.workspace.doc

    @property
    def engine(self):
        return self.workspace.engine

    @property
    def canvas(self):
        return self.workspace.canvas

    @property
    def layers_panel(self):
        return self.workspace.layers_panel

    @property
    def timeline(self):
        return self.workspace.timeline

    @property
    def active_layer_id(self):
        return self.workspace.active_layer_id

    @active_layer_id.setter
    def active_layer_id(self, v):
        self.workspace.active_layer_id = v

    def __getattr__(self, name):
        try:
            return getattr(self.__dict__["workspace"], name)
        except KeyError:
            raise AttributeError(name)

    # ------------------------------------------------------------ меню окна
    def _build_menus(self) -> None:
        menubar = self.menuBar()
        file_menu = menubar.addMenu("Файл")
        file_menu.addAction("Новый…", self.new_document, "Ctrl+N")
        file_menu.addAction("Открыть…", self.open_document, "Ctrl+O")
        file_menu.addAction("Сохранить", self.save_document, "Ctrl+S")
        file_menu.addAction("Сохранить как…", self.save_document_as)
        file_menu.addSeparator()
        file_menu.addAction("Экспорт PNG…", self.export_png, "Ctrl+E")
        file_menu.addAction("Экспорт ORA…", self.export_ora)
        file_menu.addAction("Экспорт SVG (вектор)…", self.export_svg)
        file_menu.addAction("Экспорт печатного PDF…", self.export_pdf)
        file_menu.addSeparator()
        file_menu.addAction("Пакетная обработка…", self.open_batch_dialog)

        edit_menu = menubar.addMenu("Правка")
        self.act_undo = QtGui.QAction("Отменить", self)
        self.act_undo.setShortcut("Ctrl+Z")
        self.act_undo.triggered.connect(self.undo)
        self.act_redo = QtGui.QAction("Повторить", self)
        self.act_redo.setShortcut("Ctrl+Shift+Z")
        self.act_redo.triggered.connect(self.redo)
        edit_menu.addAction(self.act_undo)
        edit_menu.addAction(self.act_redo)

        filter_menu = menubar.addMenu("Фильтры")
        for label, op in (("Размытие по Гауссу", "gaussian_blur"),
                          ("Резкость (Unsharp)", "unsharp_mask"),
                          ("Шум", "noise"), ("Пикселизация", "pixelate"),
                          ("Тиснение", "emboss"), ("Виньетка", "vignette"),
                          ("Инверсия", "invert")):
            filter_menu.addAction(label, lambda o=op: self.apply_filter(o))

        view_menu = menubar.addMenu("Вид")
        view_menu.addAction("Пиксельная сетка", self.toggle_grid, "Ctrl+'")
        self._act_theme = QtGui.QAction("Тёмная тема", self)
        self._act_theme.setCheckable(True)
        self._act_theme.setChecked(True)
        self._act_theme.toggled.connect(self.apply_theme)
        view_menu.addAction(self._act_theme)

        anim_menu = menubar.addMenu("Анимация")
        anim_menu.addAction("Экспорт кадров PNG…", self.export_frames)
        anim_menu.addAction("Экспорт APNG…", self.export_apng)

    # ------------------------------------------------------------ файловые
    def new_document(self) -> None:
        from .dialogs import NewDocumentDialog
        d = NewDocumentDialog(self)
        if d.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.workspace.bind_document(d.create())

    def open_document(self, path: Optional[str] = None) -> None:
        from ..io.native import load_document
        from ..io import exchange
        if path is None:
            path, sel = QtWidgets.QFileDialog.getOpenFileName(
                self, "Открыть", "",
                "Изображения (*.dkpg *.png *.jpg *.jpeg *.tif *.tiff "
                "*.webp *.psd *.psb *.ora *.svg *.bmp)")
            if not path:
                return
        ext = os.path.splitext(path)[1].lower()
        if ext == ".dkpg":
            self.workspace.bind_document(load_document(path))
        elif ext in (".psd", ".psb"):
            doc, rep = exchange.import_psd(path)
            self.workspace.bind_document(doc)
            self.status(f"PSD: слоёв {rep['layers']}, предупреждений "
                        f"{len(rep['warnings'])}")
        elif ext == ".ora":
            self.workspace.bind_document(exchange.import_ora(path))
        elif ext == ".svg":
            self.workspace.bind_document(exchange.import_svg(path))
        else:
            from ..io.raster import open_image
            px = open_image(path)
            doc = Document(px.shape[1], px.shape[0],
                           name=os.path.basename(path))
            l = doc.new_raster(os.path.basename(path))
            l.pixels = px
            self.workspace.bind_document(doc)
        self.status(f"Открыто: {os.path.basename(path)}")

    def save_document(self) -> None:
        from ..io.native import save_document
        if not self.doc.saved_path:
            return self.save_document_as()
        try:
            save_document(self.doc, self.doc.saved_path)
            self.status(f"Сохранено: {self.doc.saved_path}")
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, APP_NAME,
                                           f"Ошибка сохранения:\n{e}")
        self.workspace.refresh_all()

    def save_document_as(self) -> None:
        from ..io.native import save_document
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Сохранить", f"{self.doc.name or 'Без имени'}.dkpg",
            "Проект DKP Graphics (*.dkpg)")
        if path:
            try:
                save_document(self.doc, path)
                self.status(f"Сохранено: {path}")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, APP_NAME,
                                               f"Ошибка сохранения:\n{e}")
            self.workspace.refresh_all()

    def export_png(self) -> None:
        from ..io.raster import save_image
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Экспорт PNG", f"{self.doc.name or 'export'}.png",
            "PNG (*.png)")
        if path:
            save_image(self.render_visible(), path)
            self.status(f"Экспортировано: {path}")

    def export_ora(self) -> None:
        from ..io import exchange
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Экспорт ORA", f"{self.doc.name or 'export'}.ora",
            "OpenRaster (*.ora)")
        if path:
            exchange.export_ora(self.doc, path)
            self.status(f"Экспортировано: {path}")

    def export_svg(self) -> None:
        from ..io import exchange
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Экспорт SVG", f"{self.doc.name or 'vector'}.svg",
            "SVG (*.svg)")
        if path:
            rep = exchange.export_svg(self.doc, path)
            self.status(f"SVG: путей {rep['paths']}")

    def export_pdf(self) -> None:
        from ..io.pdfx import export_print_pdf
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Печатный PDF", f"{self.doc.name or 'print'}.pdf",
            "PDF (*.pdf)")
        if path:
            rep = export_print_pdf(self.doc, path)
            self.status(f"PDF: {rep['pages']} стр.")

    def export_frames(self) -> None:
        from ..io.raster import save_png_sequence
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Папка кадров")
        if d:
            frames = anim_mod.render_all_frames(self.doc)
            rep = save_png_sequence(frames, d)
            self.status(f"Кадры: {rep['frames']} -> {d}")

    def export_apng(self) -> None:
        from ..io.raster import save_apng
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Экспорт APNG", f"{self.doc.name or 'anim'}.png",
            "APNG (*.png)")
        if path:
            frames = anim_mod.render_all_frames(self.doc)
            save_apng(frames, path, fps=self.doc.animation.get("fps", 12))
            self.status(f"APNG: {len(frames)} кадров")

    def open_batch_dialog(self) -> None:
        from .dialogs import BatchDialog
        BatchDialog(self.workspace, self).exec()

    def apply_theme(self, dark: bool) -> None:
        self.workspace.apply_theme(dark)

    def status(self, msg: str) -> None:
        if self._status_host is not None and hasattr(self._status_host,
                                                      "status"):
            self._status_host.status(msg)
        else:
            self.statusBar().showMessage(msg)

    def closeEvent(self, e) -> None:
        if self.doc.dirty:
            from ..io.native import RecoveryManager
            RecoveryManager().write_snapshot(self.doc, self.engine)
        super().closeEvent(e)


def run_standalone(argv=None) -> int:
    """Отдельный запуск: python -m dkpgraphics.studio.app"""
    app = QtWidgets.QApplication(argv or [])
    win = GraphicsStudio()
    win.show()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_standalone())
