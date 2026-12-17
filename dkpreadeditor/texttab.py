# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Вкладка текстового документа: Word (DOCX/DOC), ODT, RTF, HTML и простой текст."""
import math
import os
import re

from PySide6.QtCore import Qt, Signal, QRect, QRectF, QPoint, QPointF, QSize, QUrl, QTimer, QMimeData
from PySide6.QtGui import (QTextCursor, QTextCharFormat, QTextBlockFormat, QTextListFormat,
                           QTextTableFormat, QTextImageFormat, QTextLength, QTextDocument, QFont,
                           QColor, QPainter, QPalette, QIcon, QPixmap, QKeySequence, QAction,
                           QActionGroup, QDesktopServices, QImage, QBrush, QTextFormat, QIconEngine,
                           QPen, QPolygonF)
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QToolBar, QTextEdit, QPlainTextEdit, QFontComboBox,
    QComboBox, QLabel, QColorDialog, QFileDialog, QMessageBox, QDialog, QFormLayout, QSpinBox,
    QDialogButtonBox, QLineEdit, QCheckBox, QPushButton, QGridLayout, QInputDialog, QMenu,
    QApplication, QDoubleSpinBox, QToolTip, QGroupBox)

from . import officeio, bookio
from .utils import APP_NAME, settings
from . import theme
from .toolbars import REGISTRY
from .i18n import _t, language
from .core.diskstate import CHANGED, MISSING, SAME, DiskVersion

FONT_SIZES = [8, 9, 10, 10.5, 11, 12, 14, 16, 18, 20, 22, 24, 28, 32, 36, 48, 72]
STYLE_NAMES = [_t("Обычный"), _t("Заголовок 1"), _t("Заголовок 2"), _t("Заголовок 3"), _t("Заголовок 4")]
ENCODINGS = [("UTF-8", "utf-8"), (_t("UTF-8 с BOM"), "utf-8-sig"), ("Windows-1251", "cp1251"),
             ("UTF-16", "utf-16"), ("DOS (CP866)", "cp866"), ("KOI8-R", "koi8-r"),
             ("Windows-1252", "cp1252")]
NEWLINES = [("Windows (CRLF)", "\r\n"), ("Unix (LF)", "\n"), ("Mac (CR)", "\r")]

RICH_FILTERS = (_t("Документ Word (*.docx);;Документ OpenDocument (*.odt);;Текст RTF (*.rtf);;"
                "Электронная книга EPUB (*.epub);;Электронная книга FB2 (*.fb2);;"
                "Веб-страница (*.html *.htm);;Простой текст (*.txt)"))
BOOK_SAVE_EXTS = {".epub", ".fb2", ".fbz"}
BOOK_PAGE = {"w": 535.0, "h": 760.0, "l": 42.5, "r": 42.5, "t": 42.5, "b": 42.5}  # колонка книги — 450 pt
CM = 96 / 2.54  # пикселей в сантиметре (при масштабе 100 %)
ZOOM_MIN, ZOOM_MAX = 0.4, 4.0
FIT_GAP = 12  # просвет между листом и краем окна в режимах «по ширине»
PT_CM = 72 / 2.54  # пунктов в сантиметре
PLAIN_FILTERS = _t("Текстовые файлы (*.txt);;Markdown (*.md);;Все файлы (*.*)")


class _GlyphEngine(QIconEngine):
    """Значок, который рисуется заново при каждом показе — цвет берётся из текущей темы."""

    def __init__(self, draw):
        super().__init__()
        self.draw = draw

    def paint(self, p, rect, mode, state):
        pal = QApplication.palette()
        col = pal.color(QPalette.Disabled if mode == QIcon.Disabled else QPalette.Active, QPalette.WindowText)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(rect.topLeft())
        p.scale(rect.width() / 22, rect.height() / 22)
        self.draw(p, col)
        p.restore()

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, size.width(), size.height()), mode, state)
        p.end()
        return pm

    def clone(self):
        return _GlyphEngine(self.draw)


def _icon_text(text, bold=False, italic=False, underline=False, strike=False, color=None):
    def draw(p, col):
        f = QFont("Times New Roman")
        f.setPixelSize(17)
        f.setBold(bold)
        f.setItalic(italic)
        f.setUnderline(underline)
        f.setStrikeOut(strike)
        p.setFont(f)
        p.setPen(col)
        p.drawText(QRect(0, -2, 22, 22), Qt.AlignCenter, text)
        if color is not None:
            p.fillRect(3, 18, 16, 3, color)
    return QIcon(_GlyphEngine(draw))


def _icon_lines(kind):
    def draw(p, col):
        for k, y in enumerate((4, 8, 12, 16)):
            full, w = 16, (10 if k % 2 else 16)
            if kind == "left":
                x = 3
            elif kind == "center":
                x = 3 + (full - w) // 2
            elif kind == "right":
                x = 3 + full - w
            else:
                x, w = 3, full
            p.fillRect(x, y, w, 2, col)
    return QIcon(_GlyphEngine(draw))


def _icon_list(numbered):
    def draw(p, col):
        p.setPen(col)
        f = QFont("Segoe UI")
        f.setPixelSize(8)
        p.setFont(f)
        for k, y in enumerate((4, 10, 16)):
            if numbered:
                p.drawText(QRect(0, y - 4, 7, 9), Qt.AlignCenter, str(k + 1))
            else:
                p.setBrush(col)
                p.drawEllipse(2, y - 1, 3, 3)
            p.fillRect(8, y, 12, 2, col)
    return QIcon(_GlyphEngine(draw))


# ====================================================================== редакторы
PAGE_W, PAGE_H = QTextFormat.UserProperty + 1, QTextFormat.UserProperty + 2  # размер листа (pt) в рамке


class RichEdit(QTextEdit):
    """Редактор форматированного текста с видом «лист на сером фоне».

    Размер листа и поля хранятся в формате корневой рамки документа: поля — её отступами,
    размер — пользовательскими свойствами. Поэтому смена полей отменяется Ctrl+Z и попадает в печать.

    Масштаб — настоящий: раскладка документа считается для устройства с DPI 96 × масштаб, поэтому
    вместе с текстом растут лист, поля, отступы и рисунки. Режимы: fit_width — лист по ширине окна,
    full_width — текст во всю ширину окна (режим чтения, лист не ограничивает строку).
    """
    zoomRequested = Signal(int)
    pageChanged = Signal()
    zoomChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.page_w = 794
        self._last_size = (officeio.DEFAULT_PAGE["w"], officeio.DEFAULT_PAGE["h"])
        self.zoom = 1.0
        self.fit_width = False
        self.full_width = False
        self._zoom_dev = None
        self.guide_x = None  # пунктирная направляющая при перетаскивании на линейке (x во viewport)
        self.setAcceptRichText(True)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(QPalette.Window, theme.qcolor("editor_around"))
        self.setPalette(pal)
        vp = self.viewport().palette()
        vp.setColor(QPalette.Base, QColor("white"))
        vp.setColor(QPalette.Text, QColor("black"))
        self.viewport().setPalette(vp)
        self.document().setDocumentMargin(56)
        self.setTabStopDistance(48)
        self.setFrameShape(QTextEdit.NoFrame)
        self.document().contentsChanged.connect(self._sync_page)  # в т. ч. после отмены смены полей
        self.set_page(officeio.DEFAULT_PAGE)

    def page(self):
        """Лист в пунктах: {"w", "h", "l", "r", "t", "b"}."""
        f = self.document().rootFrame().frameFormat()
        # пока документ загружается, рамка сброшена — берём последний заданный размер листа
        w = f.doubleProperty(PAGE_W) or self._last_size[0]
        h = f.doubleProperty(PAGE_H) or self._last_size[1]
        return {"w": w, "h": h, "l": f.leftMargin() / officeio.PX, "r": f.rightMargin() / officeio.PX,
                "t": f.topMargin() / officeio.PX, "b": f.bottomMargin() / officeio.PX}

    def set_page(self, page):
        root = self.document().rootFrame()
        f = root.frameFormat()
        f.setProperty(PAGE_W, float(page["w"]))
        f.setProperty(PAGE_H, float(page["h"]))
        f.setLeftMargin(page["l"] * officeio.PX)
        f.setRightMargin(page["r"] * officeio.PX)
        f.setTopMargin(page["t"] * officeio.PX)
        f.setBottomMargin(page["b"] * officeio.PX)
        self._last_size = (float(page["w"]), float(page["h"]))
        root.setFrameFormat(f)
        self._sync_page()

    def _sync_page(self):
        w = round(self.page()["w"] * officeio.PX * self.zoom)
        if w != self.page_w:
            self.page_w = w
            if self.fit_width:
                self._fit()
            self._margins()
        self.pageChanged.emit()

    # ------------------------------------------------ масштаб и режимы просмотра
    def set_zoom(self, z, fit=False):
        z = min(ZOOM_MAX, max(ZOOM_MIN, z))
        self.fit_width = fit
        if abs(z - self.zoom) < 1e-4:
            return
        top = self._top_position()
        self.zoom = z
        if abs(z - 1) < 1e-4:
            self._zoom_dev = None
            self.document().documentLayout().setPaintDevice(None)
        else:
            dev = QImage(1, 1, QImage.Format_ARGB32)  # «устройство» с DPI 96 × z
            dev.setDotsPerMeterX(round(96 * z / 0.0254))
            dev.setDotsPerMeterY(round(96 * z / 0.0254))
            self._zoom_dev = dev
            self.document().documentLayout().setPaintDevice(dev)
        self.page_w = round(self.page()["w"] * officeio.PX * z)
        self._margins(force=True)
        self._restore_top(top)
        self.pageChanged.emit()
        self.zoomChanged.emit()

    def set_fit_width(self, on=True):
        self.fit_width = on
        if on:
            self._fit()

    def _fit(self):
        sb = self.verticalScrollBar().sizeHint().width()
        avail = self.width() - sb - 2 * FIT_GAP
        if avail > 50 and not self.full_width:
            self.set_zoom(avail / (self.page()["w"] * officeio.PX), fit=True)

    def set_full_width(self, on):
        if on == self.full_width:
            return
        top = self._top_position()
        self.full_width = on
        if self.fit_width and not on:
            self._fit()
        self._margins(force=True)
        self._restore_top(top)
        self.pageChanged.emit()
        self.zoomChanged.emit()

    def _top_position(self):
        """Позиция текста в левом верхнем углу окна — чтобы не потерять место при смене масштаба."""
        return self.cursorForPosition(QPoint(2, 2)).position()

    def _restore_top(self, pos):
        c = QTextCursor(self.document())
        c.setPosition(min(pos, self.document().characterCount() - 1))
        sb = self.verticalScrollBar()
        sb.setValue(sb.value() + self.cursorRect(c).top() - 2)

    def text_width_px(self):
        p = self.page()
        return (p["w"] - p["l"] - p["r"]) * officeio.PX

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.guide_x is not None:
            p = QPainter(self.viewport())
            p.setPen(QPen(theme.qcolor("paper_fg"), 1, Qt.DashLine))
            p.drawLine(self.guide_x, 0, self.guide_x, self.viewport().height())
            p.end()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit_width and not self.full_width:
            self._fit()
        self._margins()
        self.pageChanged.emit()

    def _margins(self, force=False):
        sb = self.verticalScrollBar().sizeHint().width()
        if self.full_width:
            m = FIT_GAP
        else:
            m = max(0, (self.width() - sb - self.page_w) // 2)
        if self.viewportMargins().left() != m:
            self.setViewportMargins(m, 12, m, 0)
        if force or abs(self.document().pageSize().width() - self.viewport().width()) > 1:
            # сам QTextEdit перекомпоновывает текст только при изменении своего размера, а не листа
            self.setLineWrapColumnOrWidth(self.lineWrapColumnOrWidth())

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.zoomRequested.emit(1 if e.angleDelta().y() > 0 else -1)
            return
        super().wheelEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if e.modifiers() & Qt.ControlModifier and e.button() == Qt.LeftButton:
            href = self.anchorAt(e.position().toPoint())
            if href and not href.startswith("#"):
                QDesktopServices.openUrl(QUrl(href))

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        href = self.anchorAt(e.position().toPoint())
        self.viewport().setToolTip(_t(f"{href}\nCtrl + щелчок — открыть ссылку") if href else "")

    def canInsertFromMimeData(self, src):
        return src.hasImage() or src.hasUrls() or super().canInsertFromMimeData(src)

    def insertFromMimeData(self, src: QMimeData):
        if src.hasImage():
            img = src.imageData()
            if isinstance(img, QImage) and not img.isNull():
                self.insert_image(img)
                return
        if src.hasUrls():
            done = False
            for u in src.urls():
                if u.isLocalFile() and re.search(r"\.(png|jpe?g|gif|bmp|webp)$", u.toLocalFile(), re.I):
                    with open(u.toLocalFile(), "rb") as f:
                        self.insert_image_bytes(f.read())
                    done = True
            if done:
                return
        super().insertFromMimeData(src)

    def insert_image(self, img: QImage):
        from PySide6.QtCore import QBuffer, QIODevice
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        self.insert_image_bytes(bytes(buf.data()))

    def insert_image_bytes(self, data):
        name, img = officeio.add_image_resource(self.document(), data)
        if not name:
            return False
        f = QTextImageFormat()
        f.setName(name)
        w, h = img.width(), img.height()
        maxw = self.text_width_px() - 4
        if w > maxw:
            w, h = maxw, h * maxw / w
        f.setWidth(w)
        f.setHeight(h)
        self.textCursor().insertImage(f)
        return True


def _cm(v):
    """Число сантиметров с десятичным разделителем языка интерфейса."""
    s = f"{v:.2f}"
    return s.replace(".", ",") if language() == "ru" else s


RULER_TIPS = {"ml": _t("Левое поле"), "mr": _t("Правое поле"), "first": _t("Отступ первой строки"),
              "left": _t("Выступ"), "both": _t("Левый отступ"), "right": _t("Правый отступ")}


class Ruler(QWidget):
    """Горизонтальная линейка над листом, как в Word.

    Перетаскиваются поля страницы (серые участки и их границы) и отступы текущего абзаца:
    верхний треугольник — первая строка, нижний — выступ, прямоугольник под ним — левый отступ
    целиком, треугольник справа — правый отступ. Шаг — 0,25 см, с Alt — без привязки.
    Двойной щелчок — «Параметры страницы».
    """
    H = 26
    TOP, BOTTOM = 4, 22  # полоса листа

    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.editor = tab.editor
        self.drag = None
        self.setFixedHeight(self.H)
        self.setMouseTracking(True)
        self.editor.pageChanged.connect(self.update)
        self.editor.cursorPositionChanged.connect(self.update)
        self.editor.horizontalScrollBar().valueChanged.connect(self.update)

    # ------------------------------------------------ геометрия
    def _block_left(self, block):
        """Левый отступ абзаца в пикселях (при 100 %): поле абзаца + уровни отступа и списка."""
        bf = block.blockFormat()
        lst = block.textList()
        lvl = bf.indent() + (lst.format().indent() if lst else 0)
        return bf.leftMargin() + lvl * self.editor.document().indentWidth()

    def _geom(self):
        """Экранные координаты на линейке: края листа (x0, x1) и текста (tl, tr), маркеры отступов;
        z — масштаб, cm — пикселей в сантиметре при этом масштабе."""
        ed = self.editor
        z = ed.zoom
        vp = ed.viewport()
        vx = self.mapFromGlobal(vp.mapToGlobal(QPoint(0, 0))).x()
        x0 = vx - ed.horizontalScrollBar().value()
        pw = vp.width()
        f = ed.document().rootFrame().frameFormat()
        g = {"z": z, "cm": CM * z, "vx": vx, "x0": x0, "x1": x0 + pw,
             "tl": x0 + f.leftMargin() * z, "tr": x0 + pw - f.rightMargin() * z}
        c = ed.textCursor()
        if c.currentTable() is None:
            bf = c.blockFormat()
            g["left"] = g["tl"] + self._block_left(c.block()) * z
            g["first"] = g["left"] + bf.textIndent() * z
            g["right"] = g["tr"] - bf.rightMargin() * z
        return g

    def _shown(self):
        """Геометрия с учётом перетаскиваемого маркера."""
        g = self._geom()
        d = self.drag
        if not d or d["val"] is None:
            return g
        kind, v = d["kind"], d["val"]
        if kind == "ml":
            shift = g["x0"] + v - g["tl"]
            for k in ("tl", "left", "first"):
                if k in g:
                    g[k] += shift
        elif kind == "mr":
            shift = g["x1"] - v - g["tr"]
            for k in ("tr", "right"):
                if k in g:
                    g[k] += shift
        elif kind == "first":
            g["first"] = g["tl"] + v
        elif kind == "left":
            g["left"] = g["tl"] + v
        elif kind == "both":
            shift = g["tl"] + v - g["left"]
            g["left"] += shift
            g["first"] += shift
        elif kind == "right":
            g["right"] = g["tr"] - v
        return g

    def _hit(self, pos):
        g = self._geom()
        x, y = pos.x(), pos.y()
        if "first" in g:
            if abs(x - g["first"]) <= 5 and y <= 9:
                return "first"
            if abs(x - g["left"]) <= 5 and y >= self.H - 6:
                return "both"
            if abs(x - g["left"]) <= 5 and y >= 14:
                return "left"
            if abs(x - g["right"]) <= 5 and y >= 14:
                return "right"
        if g["x0"] <= x <= g["tl"] + 4:
            return "ml"
        if g["tr"] - 4 <= x <= g["x1"]:
            return "mr"
        return None

    # ------------------------------------------------ рисование
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), theme.qcolor("editor_around"))
        g = self._shown()
        top, bot = self.TOP, self.BOTTOM
        fg = theme.qcolor("ruler_fg")
        p.fillRect(QRectF(g["x0"], top, g["x1"] - g["x0"], bot - top), theme.qcolor("ruler_margin"))
        p.fillRect(QRectF(g["tl"], top, max(0, g["tr"] - g["tl"]), bot - top), theme.qcolor("paper_bg"))
        # деления через 0,25 см от левого края текста, числа — через 1 см
        f = QFont(self.font())
        f.setPixelSize(10)
        p.setFont(f)
        p.setPen(QPen(fg, 1))
        step = g["cm"] / 4
        mid = (top + bot) / 2
        for k in range(math.floor((g["x0"] - g["tl"]) / step), math.ceil((g["x1"] - g["tl"]) / step) + 1):
            x = g["tl"] + k * step
            if not g["x0"] < x < g["x1"]:
                continue
            if k % 4 == 0:
                if k:
                    p.drawText(QRectF(x - 12, top, 24, bot - top), Qt.AlignCenter, str(abs(k) // 4))
            elif k % 2 == 0:
                p.drawLine(QPointF(x, mid - 3), QPointF(x, mid + 3))
            else:
                p.drawLine(QPointF(x, mid - 1), QPointF(x, mid + 1))
        if "first" in g:
            active = self.drag["kind"] if self.drag else None
            self._marker(p, g["first"], "down", active == "first")
            self._marker(p, g["left"], "up", active in ("left", "both"))
            self._marker(p, g["left"], "box", active == "both")
            self._marker(p, g["right"], "up", active == "right")
        p.end()

    def _marker(self, p, x, shape, active):
        p.setPen(QPen(theme.qcolor("ruler_fg"), 1))
        p.setBrush(QApplication.palette().color(QPalette.Highlight) if active else theme.qcolor("ruler_marker"))
        if shape == "down":
            p.drawPolygon(QPolygonF([QPointF(x - 4.5, 1), QPointF(x + 4.5, 1), QPointF(x, 8)]))
        elif shape == "up":
            p.drawPolygon(QPolygonF([QPointF(x, 14), QPointF(x + 4.5, 20), QPointF(x - 4.5, 20)]))
        else:
            p.drawRect(QRectF(x - 4.5, 20, 9, 5))

    # ------------------------------------------------ мышь
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        kind = self._hit(e.position())
        if kind:
            self.drag = {"kind": kind, "x": e.position().x(), "g": self._geom(), "page": self.editor.page(),
                         "val": None, "moved": False}
            self._drag_to(e)

    def mouseMoveEvent(self, e):
        if self.drag:
            self.drag["moved"] = self.drag["moved"] or abs(e.position().x() - self.drag["x"]) >= 2
            self._drag_to(e)
            return
        kind = self._hit(e.position())
        self.setCursor(Qt.SizeHorCursor if kind else Qt.ArrowCursor)
        tip = RULER_TIPS.get(kind)
        self.setToolTip(_t(f"{tip}. Двойной щелчок — параметры страницы") if tip
                        else _t("Двойной щелчок — параметры страницы"))

    def _drag_to(self, e):
        d = self.drag
        g, kind = d["g"], d["kind"]
        dx = e.position().x() - d["x"]
        snap = not (e.modifiers() & Qt.AltModifier)
        cm = g["cm"]  # все значения — в экранных пикселях при текущем масштабе

        def sn(v):
            return round(v / (cm / 4)) * (cm / 4) if snap else v

        width = g["x1"] - g["x0"]
        lm, rm = g["tl"] - g["x0"], g["x1"] - g["tr"]
        if kind == "ml":
            v = min(max(sn(lm + dx), 0), width - rm - 2 * cm)
            x = g["x0"] + v
        elif kind == "mr":
            v = min(max(sn(rm - dx), 0), width - lm - 2 * cm)
            x = g["x1"] - v
        else:
            if "first" not in g:
                return
            tw = g["tr"] - g["tl"]
            first, left, right = g["first"] - g["tl"], g["left"] - g["tl"], g["tr"] - g["right"]
            if kind == "first":
                v = min(max(sn(first + dx), 0), tw - right - cm)
            elif kind in ("left", "both"):
                v = min(max(sn(left + dx), 0), tw - right - cm)
            else:
                v = min(max(sn(right - dx), 0), tw - max(left, first) - cm)
            x = g["tl"] + v if kind != "right" else g["tr"] - v
        d["val"] = v
        self.editor.guide_x = round(x - g["vx"])
        self.editor.viewport().update()
        QToolTip.showText(e.globalPosition().toPoint(), _t(f"{RULER_TIPS[kind]}: {_cm(v / cm)} см"), self)
        self.update()

    def mouseReleaseEvent(self, e):
        d = self.drag
        if not d:
            return
        self.drag = None
        self.editor.guide_x = None
        self.editor.viewport().update()
        QToolTip.hideText()
        if d["moved"] and d["val"] is not None:
            v = d["val"] / d["g"]["z"]  # в пиксели документа (масштаб 100 %)
            if d["kind"] in ("ml", "mr"):
                page = dict(d["page"])
                page["l" if d["kind"] == "ml" else "r"] = v / officeio.PX
                self.editor.set_page(page)
            else:
                self.tab.set_indent(d["kind"], v)
        self.update()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.tab.page_setup()

    def leaveEvent(self, e):
        if not self.drag:
            self.setCursor(Qt.ArrowCursor)


class _LineNumbers(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.number_width(), 0)

    def paintEvent(self, e):
        self.editor.paint_numbers(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            c = self.editor.cursorForPosition(QPoint(0, int(e.position().y())))
            self.editor.gutter_pressed(c.blockNumber(), int(e.position().x()))
            return
        super().mousePressEvent(e)


class PlainEdit(QPlainTextEdit):
    """Редактор простого текста с номерами строк."""
    zoomRequested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.numbers = _LineNumbers(self)
        self.show_numbers = True
        f = QFont("Consolas", 11)
        f.setStyleHint(QFont.Monospace)
        self.setFont(f)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.blockCountChanged.connect(self._update_width)
        self.updateRequest.connect(self._update_area)
        self.cursorPositionChanged.connect(self._highlight_line)
        self._update_width()

    gutter_marks_width = 0  # место слева от номеров для отметок (точки останова в редакторе кода)
    gutter_fold_width = 0   # место справа от номеров для значков сворачивания (редактор кода)

    def number_width(self):
        if not self.show_numbers:
            return 0
        digits = len(str(max(1, self.blockCount())))
        return (12 + self.gutter_marks_width + self.gutter_fold_width
                + self.fontMetrics().horizontalAdvance("9") * max(3, digits))

    def paint_line_mark(self, painter, line, top, height):
        """Отметка строки ``line`` (с 0) в колонке номеров; в простом тексте отметок нет."""

    def paint_fold_mark(self, painter, line, top, height):
        """Значок сворачивания строки ``line`` (с 0) справа от номера; в простом тексте его нет."""

    def gutter_clicked(self, line):
        """Щелчок по колонке номеров строк (строка с 0)."""

    def gutter_pressed(self, line, x):
        """Щелчок по колонке номеров с координатой ``x`` (значки сворачивания — справа)."""
        self.gutter_clicked(line)

    def _update_width(self, *_):
        self.setViewportMargins(self.number_width(), 0, 0, 0)

    def _update_area(self, rect, dy):
        if dy:
            self.numbers.scroll(0, dy)
        else:
            self.numbers.update(0, rect.y(), self.numbers.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_width()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cr = self.contentsRect()
        self.numbers.setGeometry(QRect(cr.left(), cr.top(), self.number_width(), cr.height()))

    def paint_numbers(self, e):
        p = QPainter(self.numbers)
        p.fillRect(e.rect(), theme.qcolor("gutter_bg"))
        block = self.firstVisibleBlock()
        num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        cur = self.textCursor().blockNumber()
        h = self.fontMetrics().height()
        while block.isValid() and top <= e.rect().bottom():
            if block.isVisible() and bottom >= e.rect().top():
                p.setPen(theme.qcolor("gutter_cur") if num == cur else theme.qcolor("gutter_fg"))
                p.drawText(0, top, self.numbers.width() - 6 - self.gutter_fold_width, h, Qt.AlignRight, str(num + 1))
                self.paint_line_mark(p, num, top, h)
                self.paint_fold_mark(p, num, top, h)
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            num += 1

    def set_numbers_visible(self, on):
        self.show_numbers = on
        self.numbers.setVisible(on)
        self._update_width()

    def _highlight_line(self):
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(theme.qcolor("current_line"))
        sel.format.setProperty(QTextFormat.FullWidthSelection, True)
        sel.cursor = self.textCursor()
        sel.cursor.clearSelection()
        others = [s for s in self.extraSelections() if not s.format.hasProperty(QTextFormat.FullWidthSelection)]
        self.setExtraSelections([sel] + others)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.zoomRequested.emit(1 if e.angleDelta().y() > 0 else -1)
            return
        super().wheelEvent(e)


# ====================================================================== диалоги
class TableDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Вставить таблицу"))
        lay = QFormLayout(self)
        self.rows = QSpinBox()
        self.rows.setRange(1, 200)
        self.rows.setValue(3)
        self.cols = QSpinBox()
        self.cols.setRange(1, 30)
        self.cols.setValue(3)
        lay.addRow(_t("Строк:"), self.rows)
        lay.addRow(_t("Столбцов:"), self.cols)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)


class ReplaceDialog(QDialog):
    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.setWindowTitle(_t("Найти и заменить"))
        lay = QGridLayout(self)
        self.find = QLineEdit()
        self.repl = QLineEdit()
        self.case = QCheckBox(_t("Учитывать регистр"))
        self.whole = QCheckBox(_t("Только целые слова"))
        lay.addWidget(QLabel(_t("Найти:")), 0, 0)
        lay.addWidget(self.find, 0, 1)
        lay.addWidget(QLabel(_t("Заменить на:")), 1, 0)
        lay.addWidget(self.repl, 1, 1)
        lay.addWidget(self.case, 2, 1)
        lay.addWidget(self.whole, 3, 1)
        col = QVBoxLayout()
        for text, slot in ((_t("Найти далее"), self.do_find), (_t("Заменить"), self.do_replace),
                           (_t("Заменить все"), self.do_replace_all), (_t("Закрыть"), self.close)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            col.addWidget(b)
        col.addStretch()
        lay.addLayout(col, 0, 2, 5, 1)
        self.info = QLabel("")
        lay.addWidget(self.info, 4, 0, 1, 2)
        self.find.returnPressed.connect(self.do_find)

    def do_find(self):
        r = self.tab.find(self.find.text(), self.case.isChecked(), self.whole.isChecked(), True)
        self.info.setText(_t(f"{r[0]} из {r[1]}") if r else _t("Не найдено"))

    def do_replace(self):
        self.tab.replace_current(self.find.text(), self.repl.text(), self.case.isChecked(), self.whole.isChecked())
        self.do_find()

    def do_replace_all(self):
        n = self.tab.replace_all(self.find.text(), self.repl.text(), self.case.isChecked(), self.whole.isChecked())
        self.info.setText(_t(f"Заменено: {n}"))


class PageSetupDialog(QDialog):
    """Размер бумаги, ориентация и поля (в сантиметрах)."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Параметры страницы"))
        lay = QVBoxLayout(self)

        def spin(lo, hi):
            s = QDoubleSpinBox()
            s.setRange(lo, hi)
            s.setDecimals(2)
            s.setSingleStep(0.25)
            s.setSuffix(_t(" см"))
            return s

        paper = QGroupBox(_t("Бумага"))
        fl = QFormLayout(paper)
        self.paper = QComboBox()
        for name, w, h in officeio.PAPER_SIZES:
            self.paper.addItem(_t(f"{name} ({w:g} × {h:g} мм)"), (w, h))
        self.paper.addItem(_t("Другой размер"), None)
        self.orient = QComboBox()
        self.orient.addItems([_t("Книжная"), _t("Альбомная")])
        self.w, self.h = spin(2, 300), spin(2, 300)
        fl.addRow(_t("Размер:"), self.paper)
        fl.addRow(_t("Ориентация:"), self.orient)
        fl.addRow(_t("Ширина:"), self.w)
        fl.addRow(_t("Высота:"), self.h)
        lay.addWidget(paper)

        margins = QGroupBox(_t("Поля"))
        gl = QGridLayout(margins)
        self.top, self.bottom, self.left, self.right = (spin(0, 100) for _ in range(4))
        for k, (label, s) in enumerate(((_t("Верхнее:"), self.top), (_t("Нижнее:"), self.bottom),
                                        (_t("Левое:"), self.left), (_t("Правое:"), self.right))):
            gl.addWidget(QLabel(label), k // 2, (k % 2) * 2)
            gl.addWidget(s, k // 2, (k % 2) * 2 + 1)
        lay.addWidget(margins)

        for s, k in ((self.w, "w"), (self.h, "h"), (self.top, "t"), (self.bottom, "b"),
                     (self.left, "l"), (self.right, "r")):
            s.setValue(page[k] / PT_CM)
        self._sync_paper()
        self.paper.activated.connect(self._paper_chosen)
        self.orient.activated.connect(self._orient_chosen)
        self.w.valueChanged.connect(self._sync_paper)
        self.h.valueChanged.connect(self._sync_paper)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _set_size(self, w, h):
        for s, v in ((self.w, w), (self.h, h)):
            s.blockSignals(True)
            s.setValue(v)
            s.blockSignals(False)
        self._sync_paper()

    def _sync_paper(self):
        w, h = self.w.value() * 10, self.h.value() * 10
        k = next((i for i, (_, pw, ph) in enumerate(officeio.PAPER_SIZES)
                  if abs(min(w, h) - pw) < 1 and abs(max(w, h) - ph) < 1), self.paper.count() - 1)
        self.paper.setCurrentIndex(k)
        self.orient.setCurrentIndex(1 if w > h else 0)

    def _paper_chosen(self, k):
        size = self.paper.itemData(k)
        if size:
            w, h = size[0] / 10, size[1] / 10
            self._set_size(*((h, w) if self.orient.currentIndex() == 1 else (w, h)))

    def _orient_chosen(self, k):
        w, h = self.w.value(), self.h.value()
        if (w > h) != (k == 1):
            self._set_size(h, w)
        self.orient.setCurrentIndex(k)

    def values(self):
        return {k: s.value() * PT_CM for k, s in (("w", self.w), ("h", self.h), ("t", self.top),
                                                  ("b", self.bottom), ("l", self.left), ("r", self.right))}

    def accept(self):
        v = self.values()
        if v["w"] - v["l"] - v["r"] < 2 * PT_CM or v["h"] - v["t"] - v["b"] < 2 * PT_CM:
            QMessageBox.warning(self, APP_NAME, _t("Поля слишком большие: на листе не остаётся места для текста."))
            return
        super().accept()


# ====================================================================== вкладка
def _utf16_len(s):
    return len(s.encode("utf-16-le")) // 2


def _common_prefix(a, b):
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:  # двоичный поиск по срезам: сравнение срезов идёт в C
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def replace_text_minimal(doc, new):
    """Заменить текст документа на ``new`` одной отменяемой правкой, меняя только отличающийся
    участок: курсор, закладки и подсветка за его пределами не сбрасываются."""
    old = doc.toPlainText()
    if old == new:
        return False
    p = _common_prefix(old, new)
    limit = min(len(old), len(new)) - p
    lo, hi = 0, limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if old[len(old) - mid:] == new[len(new) - mid:]:
            lo = mid
        else:
            hi = mid - 1
    q = lo
    start = _utf16_len(old[:p])
    end = start + _utf16_len(old[p:len(old) - q])
    c = QTextCursor(doc)
    c.beginEditBlock()
    c.setPosition(start)
    c.setPosition(end, QTextCursor.KeepAnchor)
    c.insertText(new[p:len(new) - q])
    c.endEditBlock()
    return True


class TextDocTab(QWidget):
    modifiedChanged = Signal(bool)
    statusChanged = Signal()

    def __init__(self, main, path=None, rich=True):
        super().__init__()
        self.main = main
        self.path = path
        self.rich = rich
        self.modified = False
        self.readonly_format = False
        self.encoding = "utf-8"
        self.newline = "\r\n"
        self.template = None  # исходный DOCX — из него берутся поля, колонтитулы и стили
        self.search_term = None
        self._search_hits = 0
        self.zoom_steps = 0
        self._replace_dlg = None
        self.disk = DiskVersion(path)  # версия файла на диске: внешние изменения (агент, другая программа)
        self.disk_bar = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.toolbar = QToolBar()
        self.toolbar.setIconSize(QSize(20, 20))
        lay.addWidget(self.toolbar)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet(theme.banner_style())
        self.banner.hide()
        lay.addWidget(self.banner)
        self.book_meta = None  # метаданные книги (EPUB/FB2)
        self.loaded_page = None  # лист, как он записан в файле, — чтобы не трогать шаблон DOCX без нужды
        self.editor = self._make_editor()
        self.ruler = None
        if isinstance(self.editor, RichEdit):
            self.ruler = Ruler(self)
            self.ruler.setVisible(settings().value("ui/ruler", True, type=bool))
            lay.addWidget(self.ruler)
            self._apply_view_settings()
            self.editor.zoomChanged.connect(self.statusChanged)
        lay.addWidget(self.editor)
        self.editor.document().modificationChanged.connect(self.set_modified)
        self.editor.cursorPositionChanged.connect(self.statusChanged)
        self.editor.textChanged.connect(self._text_changed)
        self.editor.zoomRequested.connect(self.zoom)
        self.editor.undoAvailable.connect(lambda _: self.main.update_actions())
        self.editor.redoAvailable.connect(lambda _: self.main.update_actions())
        self._apply_paper()
        if rich:
            self._build_rich_toolbar()
            self.editor.currentCharFormatChanged.connect(self._sync_char)
            self.editor.cursorPositionChanged.connect(self._sync_block)
            self.editor.setContextMenuPolicy(Qt.CustomContextMenu)
            self.editor.customContextMenuRequested.connect(self._context_menu)
        else:
            self._build_plain_toolbar()
        REGISTRY.register(self.toolbar_kind(), self.toolbar, self)

    def toolbar_kind(self):
        return "rich" if self.rich else "plain"

    @property
    def tab_kind(self):  # core/tabs.py
        return self.toolbar_kind()

    def _apply_paper(self):
        if not isinstance(self.editor, RichEdit):
            return
        vp = self.editor.viewport().palette()
        if theme.is_dark() and settings().value("ui/dark_paper", True, type=bool):
            vp.setColor(QPalette.Base, theme.qcolor("paper_bg"))
            vp.setColor(QPalette.Text, theme.qcolor("paper_fg"))
        else:
            vp.setColor(QPalette.Base, QColor("white"))
            vp.setColor(QPalette.Text, QColor("black"))
        self.editor.viewport().setPalette(vp)
        pal = self.editor.palette()
        pal.setColor(QPalette.Window, theme.qcolor("editor_around"))
        self.editor.setPalette(pal)

    def refresh_theme(self):
        self.banner.setStyleSheet(theme.banner_style())
        self._apply_paper()
        self.editor.viewport().update()
        if self.ruler:
            self.ruler.update()
        if hasattr(self.editor, "numbers"):
            self.editor.numbers.update()
            self.editor._highlight_line()

    def _make_editor(self):
        return RichEdit() if self.rich else PlainEdit()

    # ------------------------------------------------ загрузка
    @classmethod
    def open_file(cls, main, path):
        if bookio.is_book(path):
            return cls.open_book(main, path)
        rich = officeio.is_rich(path)
        tab = cls(main, path, rich)
        if rich:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                meta = officeio.load_rich(path, tab.editor.document())
            finally:
                QApplication.restoreOverrideCursor()
            tab.editor.set_page(meta.get("page") or officeio.DEFAULT_PAGE)  # загрузка сбрасывает рамку листа
            tab.loaded_page = tab.editor.page()
            if officeio.ext_of(path) == ".docx":
                tab.template = path
            tab.omml_formulas = meta.get("omml_formulas", 0)
            if tab.omml_formulas:
                tab.show_banner(_t(f"В документе формулы Word: {tab.omml_formulas}. Они показаны линейным текстом; "
                                   "при сохранении в DOCX формулы станут обычным текстом. Чтобы сохранить "
                                   "исходные формулы, сохраните изменения в новый файл («Сохранить как»). "
                                   "Автосохранение в этот файл отключено."))
            if meta.get("readonly"):
                tab.readonly_format = True
                tab.show_banner(_t("Старый формат Word 97–2003 (DOC) открыт только как текст, без оформления. "
                                "Изменения можно сохранить в формате DOCX («Сохранить как»)."))
        else:
            text, enc, nl = officeio.read_text(path)
            tab.encoding, tab.newline = enc, nl
            tab.editor.setPlainText(text)
            tab._sync_plain_combos()
        tab.editor.document().setModified(False)
        tab.editor.document().clearUndoRedoStacks()
        tab.editor.moveCursor(QTextCursor.Start)
        tab._sync_block()
        tab.disk.remember(path)
        return tab

    @classmethod
    def open_book(cls, main, path):
        tab = cls(main, path, True)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            tab.editor.document().setDefaultFont(QFont("Georgia", 12))
            tab.book_meta = bookio.load_book(path, tab.editor.document())
        finally:
            QApplication.restoreOverrideCursor()
        tab.editor.set_page(BOOK_PAGE)
        if bookio.book_ext(path) not in bookio.EDITABLE_BOOK_EXTS:
            tab.readonly_format = True
            tab.show_banner(_t("Книга преобразована для редактирования. Сохранить её можно в формате EPUB или FB2 "
                            "(«Сохранить как»)."))
        else:
            tab.show_banner(_t("Редактирование книги. Главы разделяются разрывом страницы (Ctrl+Enter) или "
                            "заголовком 1-го уровня. Название, автора и обложку можно изменить кнопкой «📚 Книга»."))
        tab.editor.document().setModified(False)
        tab.editor.document().clearUndoRedoStacks()
        tab.editor.moveCursor(QTextCursor.Start)
        tab._sync_block()
        tab.disk.remember(path)
        return tab

    @classmethod
    def new_document(cls, main, rich=True):
        tab = cls(main, None, rich)
        if rich:
            f = QFont("Calibri", 11)
            tab.editor.document().setDefaultFont(f)
            tab.editor.set_page(officeio.DEFAULT_PAGE)  # A4, поля 2 см
            tab._sync_char(tab.editor.currentCharFormat())
        tab.editor.document().setModified(False)
        tab.editor.document().clearUndoRedoStacks()
        return tab

    def show_banner(self, text):
        self.banner.setText(text)
        self.banner.show()

    # ------------------------------------------------ внешние изменения файла
    def disk_conflict(self):
        """Файл на диске изменён или удалён другой программой после открытия или сохранения, и
        пользователь ещё не решил, какую версию оставить."""
        return self.disk.check() != SAME

    def sync_with_disk(self):
        """Сверка с диском. Без несохранённых правок изменённый файл перечитывается; при правках
        показывается предупреждение (автосохранение этот файл не перезаписывает)."""
        state = self.disk.check()
        if state == SAME:
            self._hide_disk_bar()
            return SAME
        if state == CHANGED and not self.editor.document().isModified():
            try:
                self.reload_from_disk()
            except Exception as e:  # noqa: BLE001 — файл не прочитан: оставить текст и предупредить
                self._show_disk_bar(state, str(e))
                return state
            return "reloaded"
        self._show_disk_bar(state)
        return state

    def reload_from_disk(self):
        """Перечитать файл. Для текста и кода — одной правкой, которую можно отменить (Ctrl+Z)."""
        path = self.path
        sb = self.editor.verticalScrollBar().value()
        if self.book_meta is not None:
            self.book_meta = bookio.load_book(path, self.editor.document())
        elif self.rich:
            pos = self.editor.textCursor().position()
            meta = officeio.load_rich(path, self.editor.document())
            if isinstance(self.editor, RichEdit):
                self.editor.set_page(meta.get("page") or officeio.DEFAULT_PAGE)
                self.loaded_page = self.editor.page()
            self.omml_formulas = meta.get("omml_formulas", 0)
            c = self.editor.textCursor()
            c.setPosition(min(pos, max(0, self.editor.document().characterCount() - 1)))
            self.editor.setTextCursor(c)
        else:
            text, enc, nl = officeio.read_text(path)
            replace_text_minimal(self.editor.document(), text)
            self.encoding, self.newline = enc, nl
            self._sync_plain_combos()
        self.editor.document().setModified(False)
        self.disk.remember(path)
        self._hide_disk_bar()
        self.editor.verticalScrollBar().setValue(sb)
        self.statusChanged.emit()

    def disk_text(self):
        """Текст файла на диске (для сравнения с редактором)."""
        if self.rich:
            doc = QTextDocument()
            if self.book_meta is not None:
                bookio.load_book(self.path, doc)
            else:
                officeio.load_rich(self.path, doc)
            return doc.toPlainText()
        return officeio.read_text(self.path)[0]

    def show_disk_diff(self):
        from .studios.code.diff import DiffDialog, unified_diff
        if not self.path or not os.path.exists(self.path):
            QMessageBox.information(self, APP_NAME, _t("Файла на диске нет — сравнивать не с чем."))
            return None
        name = os.path.basename(self.path)
        res = unified_diff(self.disk_text(), self.editor.toPlainText(), _t("на диске: ") + name,
                           _t("в редакторе: ") + name)
        dlg = DiffDialog(self, _t("Различия с файлом на диске: ") + name, *res)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        return dlg

    def keep_my_version(self):
        """Оставить версию редактора: следующее сохранение заменит внешнюю версию файла."""
        self.disk.acknowledge()
        self._hide_disk_bar()
        if self.modified and hasattr(self.main, "autosaver"):
            self.main.autosaver.refresh(self)

    def load_disk_version(self):
        if self.path and os.path.exists(self.path):
            self.reload_from_disk()
            return True
        return False

    def confirm_overwrite_external(self):
        """Перед ручным сохранением: файл изменён другой программой — спросить (True — записывать)."""
        state = self.disk.check()
        if state == SAME:
            return True
        name = os.path.basename(self.path or "")
        what = (_t("удалён или перемещён") if state == MISSING else _t("изменён другой программой (например, ИИ-агентом)"))
        r = QMessageBox.question(
            self, APP_NAME,
            _t(f"Файл «{name}» {what} после того, как он был открыт или сохранён здесь.\n\n"
               "Да — сохранить вашу версию поверх него; Нет — показать различия; Отмена — не сохранять."),
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
        if r == QMessageBox.Yes:
            return True
        if r == QMessageBox.No:
            self.show_disk_diff()
        return False

    def _show_disk_bar(self, state, error=""):
        if self.disk_bar is None:
            bar = QWidget()
            bar.setStyleSheet(theme.banner_style())
            row = QHBoxLayout(bar)
            row.setContentsMargins(8, 4, 8, 4)
            self.disk_label = QLabel()
            self.disk_label.setWordWrap(True)
            row.addWidget(self.disk_label, 1)
            self.disk_buttons = []
            for text, slot in ((_t("Сравнить…"), self.show_disk_diff),
                               (_t("Загрузить с диска"), self.load_disk_version),
                               (_t("Оставить мою версию"), self.keep_my_version)):
                b = QPushButton(text)
                b.clicked.connect(lambda _=False, f=slot: f())
                row.addWidget(b)
                self.disk_buttons.append(b)
            self.layout().insertWidget(self.layout().indexOf(self.banner) + 1, bar)
            self.disk_bar = bar
        name = os.path.basename(self.path or "")
        if state == MISSING:
            text = _t(f"Файл «{name}» удалён или перемещён на диске. Текст в редакторе сохранён; "
                      "автосохранение этот файл не создаёт заново.")
        else:
            text = _t(f"Файл «{name}» изменён на диске другой программой, а здесь есть несохранённые правки. "
                      "Автосохранение его не перезапишет: сравните версии и выберите нужную.")
        if error:
            text += " " + _t("Не удалось перечитать файл: ") + error
        self.disk_label.setText(text)
        self.disk_buttons[0].setEnabled(state != MISSING)
        self.disk_buttons[1].setEnabled(state != MISSING)
        self.disk_bar.show()

    def _hide_disk_bar(self):
        if self.disk_bar is not None:
            self.disk_bar.hide()

    # ------------------------------------------------ панели инструментов
    def _act(self, icon, tip, slot, shortcut=None, checkable=False):
        a = QAction(icon if isinstance(icon, QIcon) else QIcon(), "" if isinstance(icon, QIcon) else icon, self)
        a.setToolTip(tip + (f" ({shortcut})" if shortcut else ""))
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        self.toolbar.addAction(a)
        self.addAction(a)  # горячая клавиша работает, даже если кнопка скрыта
        return a

    def _build_rich_toolbar(self):
        tb = self.toolbar
        self.style_combo = QComboBox()
        self.style_combo.addItems(STYLE_NAMES)
        self.style_combo.setToolTip(_t("Стиль абзаца"))
        self.style_combo.activated.connect(self.set_block_style)
        tb.addWidget(self.style_combo)
        self.font_combo = QFontComboBox()
        self.font_combo.setMaximumWidth(190)
        self.font_combo.setToolTip(_t("Шрифт"))
        self.font_combo.textActivated.connect(self._font_family)
        tb.addWidget(self.font_combo)
        self.size_combo = QComboBox()
        self.size_combo.setEditable(True)
        self.size_combo.setFixedWidth(62)
        self.size_combo.setToolTip(_t("Размер шрифта"))
        self.size_combo.addItems([f"{s:g}" for s in FONT_SIZES])
        self.size_combo.textActivated.connect(self._font_size)
        tb.addWidget(self.size_combo)
        self._act(_icon_text("A+"), _t("Увеличить шрифт"), lambda: self._grow_font(1), "Ctrl+]")
        self._act(_icon_text("A−"), _t("Уменьшить шрифт"), lambda: self._grow_font(-1), "Ctrl+[")
        tb.addSeparator()
        self.a_bold = self._act(_icon_text(_t("Ж"), bold=True), _t("Полужирный"), self._bold, "Ctrl+B", True)
        self.a_italic = self._act(_icon_text(_t("К"), italic=True), _t("Курсив"), self._italic, "Ctrl+I", True)
        self.a_under = self._act(_icon_text(_t("Ч"), underline=True), _t("Подчёркнутый"), self._under, "Ctrl+U", True)
        self.a_strike = self._act(_icon_text("abc", strike=True), _t("Зачёркнутый"), self._strike, None, True)
        self.a_sup = self._act(_icon_text("x²"), _t("Надстрочный"), lambda: self._valign(True), None, True)
        self.a_sub = self._act(_icon_text("x₂"), _t("Подстрочный"), lambda: self._valign(False), None, True)
        self.text_color = QColor("#c00000")
        self.hl_color = QColor("#ffff00")
        self.a_color = self._act(_icon_text("A", color=self.text_color), _t("Цвет текста (Shift+щелчок — выбрать)"),
                                 self._apply_color)
        self.a_hl = self._act(_icon_text("ab", color=self.hl_color), _t("Выделение цветом (Shift+щелчок — выбрать)"),
                              self._apply_highlight)
        self._act(_icon_text("⌫"), _t("Очистить формат"), self.clear_format, "Ctrl+Space")
        tb.addSeparator()
        grp = QActionGroup(self)
        self.align_actions = {}
        for kind, tip, key, al in (("left", _t("По левому краю"), "Ctrl+L", Qt.AlignLeft),
                                   ("center", _t("По центру"), "Ctrl+E", Qt.AlignHCenter),
                                   ("right", _t("По правому краю"), "Ctrl+R", Qt.AlignRight),
                                   ("justify", _t("По ширине"), "Ctrl+J", Qt.AlignJustify)):
            a = self._act(_icon_lines(kind), tip, lambda _=False, al=al: self.set_align(al), key, True)
            grp.addAction(a)
            self.align_actions[kind] = a
        tb.addSeparator()
        self.a_bullets = self._act(_icon_list(False), _t("Маркированный список"),
                                   lambda: self.toggle_list(QTextListFormat.ListDisc), "Ctrl+Shift+L", True)
        self.a_numbers = self._act(_icon_list(True), _t("Нумерованный список"),
                                   lambda: self.toggle_list(QTextListFormat.ListDecimal), None, True)
        self._act(_icon_text("⇤"), _t("Уменьшить отступ"), lambda: self.indent(-1), "Ctrl+Shift+M")
        self._act(_icon_text("⇥"), _t("Увеличить отступ"), lambda: self.indent(1), "Ctrl+M")
        tb.addSeparator()
        self._act(_icon_text("🖼"), _t("Вставить рисунок"), self.insert_image_dialog)
        self._act(_icon_text("▦"), _t("Вставить таблицу"), self.insert_table_dialog)
        self._act(_icon_text("🔗"), _t("Вставить ссылку"), self.insert_link, "Ctrl+K")
        self._act(_icon_text("⤓"), _t("Разрыв страницы (в книге — новая глава)"), self.insert_page_break, "Ctrl+Return")
        self.toolbar.addSeparator()
        a = self.toolbar.addAction(_t("📚 Книга…"), self.edit_book_meta)
        a.setToolTip(_t("Название, автор, язык, аннотация и обложка — для сохранения в EPUB/FB2"))
        self._sync_char(self.editor.currentCharFormat())

    def _build_plain_toolbar(self):
        tb = self.toolbar
        a = self._act(_t("Перенос строк"), _t("Переносить длинные строки"), self._wrap, None, True)
        a.setChecked(settings().value("text_wrap", True, type=bool))
        self._wrap(a.isChecked())
        a = self._act(_t("Номера строк"), _t("Показывать номера строк"), self.editor.set_numbers_visible, None, True)
        a.setChecked(True)
        tb.addSeparator()
        tb.addWidget(QLabel(_t(" Кодировка при сохранении: ")))
        self.enc_combo = QComboBox()
        for name, enc in ENCODINGS:
            self.enc_combo.addItem(name, enc)
        self.enc_combo.activated.connect(self._encoding_chosen)
        tb.addWidget(self.enc_combo)
        b = QPushButton(_t("Перечитать в кодировке…"))
        b.clicked.connect(self.reload_encoding)
        tb.addWidget(b)
        tb.addWidget(QLabel(_t("  Конец строки: ")))
        self.nl_combo = QComboBox()
        for name, nl in NEWLINES:
            self.nl_combo.addItem(name, nl)
        self.nl_combo.activated.connect(self._newline_chosen)
        tb.addWidget(self.nl_combo)
        self._sync_plain_combos()

    def _sync_plain_combos(self):
        if hasattr(self, "enc_combo"):
            enc = {"utf-16-le": "utf-16", "utf-16-be": "utf-16"}.get(self.encoding, self.encoding)
            k = self.enc_combo.findData(enc)
            if k < 0:
                self.enc_combo.addItem(enc, enc)
                k = self.enc_combo.count() - 1
            self.enc_combo.setCurrentIndex(k)
            self.nl_combo.setCurrentIndex(max(0, self.nl_combo.findData(self.newline)))

    def _encoding_chosen(self, k):
        enc = self.enc_combo.itemData(k)
        if enc != self.encoding:
            self.encoding = enc
            self.editor.document().setModified(True)
        self.statusChanged.emit()

    def _newline_chosen(self, k):
        nl = self.nl_combo.itemData(k)
        if nl != self.newline:
            self.newline = nl
            self.editor.document().setModified(True)
        self.statusChanged.emit()

    def reload_encoding(self):
        if not self.path or not os.path.exists(self.path):
            return
        names = [n for n, _ in ENCODINGS]
        name, ok = QInputDialog.getItem(self, _t("Перечитать файл"), _t("Кодировка:"), names, 0, False)
        if not ok:
            return
        if self.modified and QMessageBox.question(self, APP_NAME, _t("Несохранённые изменения будут потеряны. "
                                                                  "Продолжить?")) != QMessageBox.Yes:
            return
        enc = dict(ENCODINGS)[name]
        with open(self.path, "rb") as f:
            text = f.read().decode(enc, errors="replace")
        self.editor.setPlainText(text.replace("\r\n", "\n").replace("\r", "\n"))
        self.encoding = enc
        self._sync_plain_combos()
        self.editor.document().setModified(False)

    def _untitled_file_name(self):
        """Имя, которое «Сохранить как» предлагает новому документу (студии переопределяют)."""
        return _t("Документ.docx") if self.rich else _t("Текст.txt")

    def _save_filters(self):
        return RICH_FILTERS if self.rich else PLAIN_FILTERS + ";;" + RICH_FILTERS

    def _wrap(self, on):
        settings().setValue("text_wrap", bool(on))
        self.editor.setLineWrapMode(QPlainTextEdit.WidgetWidth if on else QPlainTextEdit.NoWrap)

    # ------------------------------------------------ форматирование символов
    def _merge(self, fmt: QTextCharFormat):
        c = self.editor.textCursor()
        if not c.hasSelection():
            c.select(QTextCursor.WordUnderCursor)
            if not c.hasSelection():
                self.editor.mergeCurrentCharFormat(fmt)
                return
            # слово под курсором форматируем, только если курсор внутри слова
            pos = self.editor.textCursor().position()
            if pos in (c.selectionStart(), c.selectionEnd()):
                self.editor.mergeCurrentCharFormat(fmt)
                return
        c.mergeCharFormat(fmt)
        self.editor.mergeCurrentCharFormat(fmt)

    def _bold(self):
        f = QTextCharFormat()
        f.setFontWeight(QFont.Bold if self.a_bold.isChecked() else QFont.Normal)
        self._merge(f)

    def _italic(self):
        f = QTextCharFormat()
        f.setFontItalic(self.a_italic.isChecked())
        self._merge(f)

    def _under(self):
        f = QTextCharFormat()
        f.setFontUnderline(self.a_under.isChecked())
        self._merge(f)

    def _strike(self):
        f = QTextCharFormat()
        f.setFontStrikeOut(self.a_strike.isChecked())
        self._merge(f)

    def _valign(self, sup):
        f = QTextCharFormat()
        on = (self.a_sup if sup else self.a_sub).isChecked()
        if on:
            f.setVerticalAlignment(QTextCharFormat.AlignSuperScript if sup else QTextCharFormat.AlignSubScript)
        else:
            f.setVerticalAlignment(QTextCharFormat.AlignNormal)
        self._merge(f)

    def _font_family(self, fam):
        f = QTextCharFormat()
        f.setFontFamilies([fam])
        self._merge(f)
        self.editor.setFocus()

    def _font_size(self, text):
        try:
            size = float(text.replace(",", "."))
        except ValueError:
            return
        if 1 <= size <= 1638:
            f = QTextCharFormat()
            f.setFontPointSize(size)
            self._merge(f)
        self.editor.setFocus()

    def _grow_font(self, d):
        cur = self.editor.currentCharFormat().fontPointSize() or self.editor.document().defaultFont().pointSizeF()
        bigger = [s for s in FONT_SIZES if s > cur]
        smaller = [s for s in FONT_SIZES if s < cur]
        new = (bigger[0] if bigger else cur + 10) if d > 0 else (smaller[-1] if smaller else max(1, cur - 1))
        self._font_size(str(new))

    def _pick(self, attr, title):
        c = QColorDialog.getColor(getattr(self, attr), self, title)
        if c.isValid():
            setattr(self, attr, c)
            return True
        return False

    def _apply_color(self):
        if QApplication.keyboardModifiers() & Qt.ShiftModifier:
            if not self._pick("text_color", _t("Цвет текста")):
                return
            self.a_color.setIcon(_icon_text("A", color=self.text_color))
        f = QTextCharFormat()
        f.setForeground(self.text_color)
        self._merge(f)

    def _apply_highlight(self):
        if QApplication.keyboardModifiers() & Qt.ShiftModifier:
            if not self._pick("hl_color", _t("Цвет выделения")):
                return
            self.a_hl.setIcon(_icon_text("ab", color=self.hl_color))
        f = QTextCharFormat()
        cur = self.editor.currentCharFormat()
        if cur.background().style() != Qt.NoBrush and cur.background().color() == self.hl_color:
            f.setBackground(QBrush(Qt.NoBrush))
        else:
            f.setBackground(self.hl_color)
        self._merge(f)

    def clear_format(self):
        c = self.editor.textCursor()
        if not c.hasSelection():
            c.select(QTextCursor.BlockUnderCursor)
        c.setCharFormat(QTextCharFormat())
        self.editor.setCurrentCharFormat(QTextCharFormat())

    def _sync_char(self, fmt: QTextCharFormat):
        if not self.rich:
            return
        font = fmt.font()
        for a, on in ((self.a_bold, font.bold()), (self.a_italic, font.italic()),
                      (self.a_under, font.underline() and not fmt.isAnchor()), (self.a_strike, font.strikeOut()),
                      (self.a_sup, fmt.verticalAlignment() == QTextCharFormat.AlignSuperScript),
                      (self.a_sub, fmt.verticalAlignment() == QTextCharFormat.AlignSubScript)):
            a.setChecked(bool(on))
        fams = fmt.fontFamilies() if fmt.hasProperty(QTextFormat.FontFamilies) else None
        fam = (fams[0] if fams else None) or self.editor.document().defaultFont().family()
        self.font_combo.blockSignals(True)
        self.font_combo.setCurrentFont(QFont(fam))
        self.font_combo.blockSignals(False)
        size = fmt.fontPointSize() or self.editor.document().defaultFont().pointSizeF()
        self.size_combo.setEditText(f"{size:g}")

    # ------------------------------------------------ абзацы
    def _sync_block(self):
        if not self.rich:
            return
        c = self.editor.textCursor()
        bf = c.blockFormat()
        al = bf.alignment()
        kind = ("center" if al & Qt.AlignHCenter else "justify" if al & Qt.AlignJustify
                else "right" if al & Qt.AlignRight else "left")
        self.align_actions[kind].setChecked(True)
        lst = c.currentList()
        st = lst.format().style() if lst else None
        self.a_bullets.setChecked(st in officeio.BULLET_STYLES)
        self.a_numbers.setChecked(lst is not None and st not in officeio.BULLET_STYLES)
        self.style_combo.setCurrentIndex(min(bf.headingLevel(), len(STYLE_NAMES) - 1))

    def set_align(self, al):
        self.editor.setAlignment(al)

    def set_block_style(self, level):
        c = self.editor.textCursor()
        c.beginEditBlock()
        start, end = c.selectionStart(), c.selectionEnd()
        sel = QTextCursor(self.editor.document())
        sel.setPosition(start)
        sel.movePosition(QTextCursor.StartOfBlock)
        sel.setPosition(end, QTextCursor.KeepAnchor)
        sel.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        bf = QTextBlockFormat()
        bf.setHeadingLevel(level)
        if level:
            bf.setTopMargin(12)
            bf.setBottomMargin(6)
        sel.mergeBlockFormat(bf)
        cf = QTextCharFormat()
        if level:
            cf.setFontWeight(QFont.Bold)
            cf.setFontPointSize(officeio.HEADING_SIZES.get(level, 12))
        else:
            cf.setFontWeight(QFont.Normal)
            cf.setFontPointSize(self.editor.document().defaultFont().pointSizeF())
        sel.mergeCharFormat(cf)
        sel.mergeBlockCharFormat(cf)
        c.endEditBlock()
        self.editor.mergeCurrentCharFormat(cf)
        self.editor.setFocus()

    def _selected_blocks(self):
        c = self.editor.textCursor()
        doc = self.editor.document()
        b = doc.findBlock(c.selectionStart())
        last = doc.findBlock(c.selectionEnd())
        out = []
        while b.isValid():
            out.append(b)
            if b == last:
                break
            b = b.next()
        return out

    def toggle_list(self, style):
        c = self.editor.textCursor()
        c.beginEditBlock()
        lst = c.currentList()
        bullet = style in officeio.BULLET_STYLES
        if lst and (lst.format().style() in officeio.BULLET_STYLES) == bullet:
            for b in self._selected_blocks():
                l2 = b.textList()
                if l2:
                    l2.remove(b)
                    bc = QTextCursor(b)
                    bf = bc.blockFormat()
                    bf.setIndent(0)
                    bc.setBlockFormat(bf)
        elif lst:
            lf = lst.format()
            lf.setStyle(style)
            lst.setFormat(lf)
        else:
            lf = QTextListFormat()
            lf.setStyle(style)
            lf.setIndent(1)
            c.createList(lf)
        c.endEditBlock()
        self._sync_block()

    def indent(self, d):
        c = self.editor.textCursor()
        c.beginEditBlock()
        lst = c.currentList()
        if lst:
            lf = QTextListFormat(lst.format())
            new = max(1, lf.indent() + d)
            if new != lf.indent():
                lf.setIndent(new)
                if lf.style() in officeio.BULLET_STYLES:
                    lf.setStyle([QTextListFormat.ListDisc, QTextListFormat.ListCircle,
                                 QTextListFormat.ListSquare][(new - 1) % 3])
                c.createList(lf)
        else:
            for b in self._selected_blocks():
                bc = QTextCursor(b)
                bf = bc.blockFormat()
                bf.setIndent(max(0, bf.indent() + d))
                bc.setBlockFormat(bf)
        c.endEditBlock()

    def set_indent(self, kind, v):
        """Отступ выделенных абзацев с линейки, v — пиксели от края текста (справа — от правого края).
        kind: first — первая строка; left — выступ (первая строка остаётся на месте);
        both — левый отступ вместе с первой строкой; right — правый отступ."""
        iw = self.editor.document().indentWidth()
        c = self.editor.textCursor()
        c.beginEditBlock()
        for b in self._selected_blocks():
            bc = QTextCursor(b)
            bf = bc.blockFormat()
            lst = b.textList()
            base = (lst.format().indent() if lst else 0) * iw  # отступ списка задаётся самим списком
            left = bf.leftMargin() + bf.indent() * iw + base
            if kind == "first":
                bf.setTextIndent(v - left)
            elif kind in ("left", "both"):
                if kind == "left":
                    bf.setTextIndent(left + bf.textIndent() - v)
                bf.setIndent(0)
                bf.setLeftMargin(max(0.0, v - base))
            elif kind == "right":
                bf.setRightMargin(v)
            bc.setBlockFormat(bf)
        c.endEditBlock()

    def page_setup(self):
        if not isinstance(self.editor, RichEdit):
            return
        d = PageSetupDialog(self.editor.page(), self)
        if d.exec():
            self.editor.set_page(d.values())
            self.editor.setFocus()

    def set_ruler_visible(self, on):
        if self.ruler:
            self.ruler.setVisible(on)

    # ------------------------------------------------ масштаб и режимы просмотра
    def _apply_view_settings(self):
        """Режим просмотра и масштаб — как в прошлый раз (общие для всех документов)."""
        s = settings()
        ed = self.editor
        ed.full_width = s.value("text/full_width", False, type=bool)
        if s.value("text/fit_width", False, type=bool):
            ed.fit_width = True  # сам масштаб подберётся при первом показе
        else:
            try:
                ed.set_zoom(float(s.value("text/zoom", 1.0)))
            except (TypeError, ValueError):
                pass

    def set_zoom(self, z, fit=False):
        self.editor.set_zoom(z, fit)
        settings().setValue("text/zoom", self.editor.zoom)
        settings().setValue("text/fit_width", bool(fit))
        self.statusChanged.emit()

    def fit_width(self):
        """Лист по ширине окна; масштаб подстраивается при изменении размера окна."""
        if not isinstance(self.editor, RichEdit) or self.editor.full_width:
            return
        self.editor.set_fit_width(True)
        settings().setValue("text/zoom", self.editor.zoom)
        settings().setValue("text/fit_width", True)
        self.statusChanged.emit()

    def set_full_width(self, on):
        if isinstance(self.editor, RichEdit):
            self.editor.set_full_width(on)
            self.statusChanged.emit()

    def set_reading_view(self, on):
        """Полноэкранное чтение: без панели форматирования и линейки."""
        self.toolbar.setVisible(not on and REGISTRY.is_bar_visible(self.toolbar_kind()))
        if self.ruler:
            self.ruler.setVisible(not on and settings().value("ui/ruler", True, type=bool))

    # ------------------------------------------------ вставка
    def insert_image_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Вставить рисунок"), "",
                                              _t("Изображения (*.png *.jpg *.jpeg *.gif *.bmp *.webp)"))
        if path:
            with open(path, "rb") as f:
                if not self.editor.insert_image_bytes(f.read()):
                    QMessageBox.warning(self, APP_NAME, _t("Не удалось прочитать изображение."))

    def insert_table_dialog(self):
        d = TableDialog(self)
        if not d.exec():
            return
        tf = QTextTableFormat()
        tf.setBorder(1)
        tf.setBorderBrush(QBrush(QColor("#7f7f7f")))
        tf.setCellPadding(4)
        tf.setCellSpacing(0)
        try:
            tf.setBorderCollapse(True)
        except AttributeError:
            pass
        n = d.cols.value()
        tf.setWidth(QTextLength(QTextLength.PercentageLength, 100))
        tf.setColumnWidthConstraints([QTextLength(QTextLength.PercentageLength, 100 / n)] * n)
        self.editor.textCursor().insertTable(d.rows.value(), n, tf)

    def insert_link(self):
        c = self.editor.textCursor()
        cur = c.charFormat()
        url, ok = QInputDialog.getText(self, _t("Ссылка"), _t("Адрес (URL):"),
                                       text=cur.anchorHref() if cur.isAnchor() else "https://")
        if not ok:
            return
        f = QTextCharFormat()
        if url.strip():
            f.setAnchor(True)
            f.setAnchorHref(url.strip())
            f.setForeground(QColor("#0563c1"))
            f.setFontUnderline(True)
        else:
            f.setAnchor(False)
            f.setAnchorHref("")
            f.setFontUnderline(False)
            f.clearForeground()
        if c.hasSelection():
            c.mergeCharFormat(f)
        elif url.strip():
            c.insertText(url.strip(), f)
            self.editor.setCurrentCharFormat(QTextCharFormat())

    def insert_page_break(self):
        c = self.editor.textCursor()
        c.insertBlock()
        bf = c.blockFormat()
        bf.setPageBreakPolicy(QTextFormat.PageBreak_AlwaysBefore)
        c.setBlockFormat(bf)

    # ------------------------------------------------ таблицы (контекстное меню)
    def _context_menu(self, pos):
        m = self.editor.createStandardContextMenu(pos)
        c = self.editor.textCursor()
        t = c.currentTable()
        if t:
            m.addSeparator()
            tm = m.addMenu(_t("Таблица"))
            cell = t.cellAt(c)
            r, col = cell.row(), cell.column()
            tm.addAction(_t("Вставить строку выше"), lambda: t.insertRows(r, 1))
            tm.addAction(_t("Вставить строку ниже"), lambda: t.insertRows(r + cell.rowSpan(), 1))
            tm.addAction(_t("Вставить столбец слева"), lambda: self._insert_col(t, col))
            tm.addAction(_t("Вставить столбец справа"), lambda: self._insert_col(t, col + cell.columnSpan()))
            tm.addSeparator()
            tm.addAction(_t("Удалить строку"), lambda: t.removeRows(r, 1))
            tm.addAction(_t("Удалить столбец"), lambda: self._remove_col(t, col))
            tm.addSeparator()
            a = tm.addAction(_t("Объединить ячейки"), lambda: t.mergeCells(c))
            a.setEnabled(c.hasComplexSelection())
            a = tm.addAction(_t("Разделить ячейку"), lambda: t.splitCell(r, col, 1, 1))
            a.setEnabled(cell.rowSpan() > 1 or cell.columnSpan() > 1)
            tm.addAction(_t("Цвет заливки ячейки…"), lambda: self._cell_color(t, c))
            tm.addSeparator()
            tm.addAction(_t("Удалить таблицу"), lambda: t.removeRows(0, t.rows()))
        if self.editor.anchorAt(pos):
            href = self.editor.anchorAt(pos)
            m.addSeparator()
            m.addAction(_t("Открыть ссылку"), lambda: QDesktopServices.openUrl(QUrl(href)))
            m.addAction(_t("Изменить ссылку…"), self.insert_link)
        m.exec(self.editor.viewport().mapToGlobal(pos))

    @staticmethod
    def _even_columns(t):
        tf = t.format()
        n = t.columns()
        tf.setColumnWidthConstraints([QTextLength(QTextLength.PercentageLength, 100 / n)] * n)
        t.setFormat(tf)

    def _insert_col(self, t, col):
        t.insertColumns(col, 1)
        self._even_columns(t)

    def _remove_col(self, t, col):
        if t.columns() == 1:
            t.removeRows(0, t.rows())
            return
        t.removeColumns(col, 1)
        self._even_columns(t)

    def _cell_color(self, t, c):
        col = QColorDialog.getColor(QColor("#dbe5f1"), self, _t("Заливка ячейки"))
        if not col.isValid():
            return
        if c.hasComplexSelection():
            r0, nr, c0, nc = c.selectedTableCells()
        else:
            cell = t.cellAt(c)
            r0, nr, c0, nc = cell.row(), 1, cell.column(), 1
        for r in range(r0, r0 + nr):
            for k in range(c0, c0 + nc):
                cell = t.cellAt(r, k)
                f = cell.format()
                f.setBackground(col)
                cell.setFormat(f)

    # ------------------------------------------------ состояние
    @property
    def title(self):
        name = os.path.basename(self.path) if self.path else (_t("Новый документ") if self.rich else _t("Новый текст"))
        return ("*" if self.modified else "") + name

    def set_modified(self, m):
        if m != self.modified:
            self.modified = m
            self.modifiedChanged.emit(m)

    def _text_changed(self):
        if self.search_term is not None:
            self.clear_search()
            self.search_term = None
        self.statusChanged.emit()

    def status_text(self):
        c = self.editor.textCursor()
        doc = self.editor.document()
        parts = [_t(f"Строка {c.blockNumber() + 1}, столбец {c.positionInBlock() + 1}")]
        if self.rich:
            text = doc.toPlainText()
            words = len(re.findall(r"\w+", text))
            parts.append(_t(f"Слов: {words}"))
            parts.append(_t(f"Знаков: {len(text)}"))
            parts.append((officeio.ext_of(self.path)[1:] or "docx").upper() if self.path else "DOCX")
        else:
            parts.append(_t(f"Строк: {doc.blockCount()}"))
            parts.append(dict((e, n) for n, e in ENCODINGS).get(self.encoding, self.encoding))
            parts.append({"\r\n": "CRLF", "\n": "LF", "\r": "CR"}[self.newline])
        if isinstance(self.editor, RichEdit):
            if self.editor.full_width:
                parts.append(_t("Во всю ширину"))
            elif self.editor.fit_width:
                parts.append(_t("Лист по ширине окна"))
            if abs(self.editor.zoom - 1) > 1e-3:
                parts.append(_t(f"Масштаб {round(self.editor.zoom * 100)}%"))
        elif self.zoom_steps:
            parts.append(_t(f"Масштаб {100 + self.zoom_steps * 10}%"))
        return "   |   ".join(parts)

    def zoom(self, d):
        if isinstance(self.editor, RichEdit):
            z = self.editor.zoom
            if d == 0:
                z = 1.0
            elif d > 0:
                z = (math.floor(z * 10 + 1e-6) + 1) / 10
            else:
                z = (math.ceil(z * 10 - 1e-6) - 1) / 10
            self.set_zoom(z)
            return
        if d == 0:
            self.editor.zoomOut(self.zoom_steps)
            self.zoom_steps = 0
        else:
            new = max(-6, min(30, self.zoom_steps + d))
            self.editor.zoomIn(new - self.zoom_steps)
            self.zoom_steps = new
        if not self.rich:
            self.editor.setTabStopDistance(self.editor.fontMetrics().horizontalAdvance(" ") * 4)
            self.editor._update_width()
        self.statusChanged.emit()

    # ------------------------------------------------ поиск и замена
    def _flags(self, case, whole, forward=True):
        f = QTextDocument.FindFlag(0)
        if case:
            f |= QTextDocument.FindCaseSensitively
        if whole:
            f |= QTextDocument.FindWholeWords
        if not forward:
            f |= QTextDocument.FindBackward
        return f

    def find(self, text, case=False, whole=False, forward=True):
        if not text:
            return None
        doc = self.editor.document()
        flags = self._flags(case, whole)
        hits = []
        c = doc.find(text, 0, flags)
        while not c.isNull() and len(hits) < 5000:
            hits.append(c)
            c = doc.find(text, c, flags)
        self._mark(hits)
        if not hits:
            return None
        if not self.editor.find(text, self._flags(case, whole, forward)):
            c = self.editor.textCursor()
            c.movePosition(QTextCursor.Start if forward else QTextCursor.End)
            self.editor.setTextCursor(c)
            self.editor.find(text, self._flags(case, whole, forward))
        pos = self.editor.textCursor().selectionStart()
        idx = next((k + 1 for k, h in enumerate(hits) if h.selectionStart() == pos), 1)
        self.search_term = text
        return idx, len(hits)

    def _mark(self, hits):
        sels = [s for s in self.editor.extraSelections() if s.format.hasProperty(QTextFormat.FullWidthSelection)]
        for h in hits:
            s = QTextEdit.ExtraSelection()
            s.cursor = h
            s.format.setBackground(theme.qcolor("search_hit"))
            sels.append(s)
        self.editor.setExtraSelections(sels)

    def clear_search(self):
        self._mark([])

    def replace_current(self, text, repl, case, whole):
        c = self.editor.textCursor()
        sel = c.selectedText()
        if c.hasSelection() and (sel == text if case else sel.lower() == text.lower()):
            c.insertText(repl)

    def replace_all(self, text, repl, case, whole):
        if not text:
            return 0
        doc = self.editor.document()
        flags = self._flags(case, whole)
        master = QTextCursor(doc)
        master.beginEditBlock()
        n = 0
        c = doc.find(text, 0, flags)
        while not c.isNull():
            c.insertText(repl)
            n += 1
            c = doc.find(text, c, flags)
        master.endEditBlock()
        self.clear_search()
        return n

    def show_replace(self):
        if self._replace_dlg is None:
            self._replace_dlg = ReplaceDialog(self)
        sel = self.editor.textCursor().selectedText()
        if sel and " " not in sel:
            self._replace_dlg.find.setText(sel)
        self._replace_dlg.show()
        self._replace_dlg.raise_()
        self._replace_dlg.find.setFocus()

    # ------------------------------------------------ сохранение / печать
    def save(self):
        if not self.path or self.readonly_format or not officeio.can_write(self.path):
            return self.save_as()
        if not self.confirm_overwrite_external():
            return False
        if getattr(self, "omml_formulas", 0):
            # KL-002: не перезаписывать исходный DOCX с формулами незаметно
            r = QMessageBox.question(
                self, APP_NAME,
                _t(f"Документ содержит формулы Word ({self.omml_formulas}). При сохранении в этот файл "
                   "формулы будут заменены обычным текстом.\n\nДа — перезаписать файл; "
                   "Нет — сохранить в новый файл; Отмена — не сохранять."),
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return False
            if r == QMessageBox.No:
                return self.save_as()
        ok = self._write(self.path)
        if ok:
            self.omml_formulas = 0  # файл сохранён программой: исходных формул в нём больше нет
        return ok

    def _untitled_save_dir(self):
        """Папка, которую «Сохранить как» предлагает документу без имени."""
        return settings().value("last_dir", "")

    def save_as(self):
        if self.path:
            base = os.path.splitext(self.path)[0]
            if self.readonly_format:
                ext0 = ".epub" if self.book_meta is not None else ".docx"
            else:
                ext0 = bookio.book_ext(self.path) if bookio.is_book(self.path) else officeio.ext_of(self.path)
            suggested = base + (".fb2" if ext0 == ".fbz" else ext0)
        else:
            suggested = os.path.join(self._untitled_save_dir(), self._untitled_file_name())
        filters = self._save_filters()
        sel = None
        ext = officeio.ext_of(suggested)
        for flt in filters.split(";;"):
            if f"*{ext}" in flt:
                sel = flt
                break
        path, flt = QFileDialog.getSaveFileName(self, _t("Сохранить как"), suggested, filters, sel or "")
        if not path:
            return False
        if not officeio.ext_of(path):
            m = re.search(r"\*(\.\w+)", flt or "")
            path += m.group(1) if m else (".docx" if self.rich else ".txt")
        if self.rich and not officeio.is_rich(path) and bookio.book_ext(path) not in BOOK_SAVE_EXTS:
            if QMessageBox.question(self, APP_NAME, _t("В простом текстовом файле не сохранится оформление "
                                                    "(шрифты, таблицы, рисунки). Продолжить?")) != QMessageBox.Yes:
                return False
        if not self._write(path):
            return False
        self.path = os.path.abspath(path)
        self.omml_formulas = 0  # новый файл записан программой: формул OMML в нём нет, исходный не тронут
        self.readonly_format = False
        self.banner.hide()
        self.modifiedChanged.emit(self.modified)
        return True

    def _write(self, path, notify=True):
        """Записать документ в ``path``. ``notify=False`` — без окна об ошибке (автосохранение):
        текст ошибки остаётся в ``last_write_error``."""
        self.last_write_error = ""
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            bext = bookio.book_ext(path)
            if self.rich or officeio.is_rich(path) or bext in BOOK_SAVE_EXTS:
                doc = self.editor.document()
                if not self.rich:
                    doc = QTextDocument()
                    doc.setDefaultFont(QFont("Calibri", 11))
                    doc.setPlainText(self.editor.toPlainText())
                if bext == ".epub":
                    bookio.write_epub(doc, path, self.book_meta)
                elif bext in (".fb2", ".fbz"):
                    bookio.write_fb2(doc, path, self.book_meta)
                else:
                    template = self.template if officeio.ext_of(path) == ".docx" else None
                    officeio.save_rich(doc, path, template, self._page_to_save(template))
                if officeio.ext_of(path) == ".docx":
                    self.template = os.path.abspath(path)
                if isinstance(self.editor, RichEdit):
                    self.loaded_page = self.editor.page()
            else:
                officeio.write_text(path, self.editor.toPlainText(), self.encoding, self.newline)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self.last_write_error = str(e)
            if notify:
                QMessageBox.critical(self, APP_NAME, _t(f"Ошибка сохранения:\n{e}"))
            return False
        QApplication.restoreOverrideCursor()
        self.editor.document().setModified(False)
        self.disk.remember(path)
        self._hide_disk_bar()
        return True

    # ------------------------------------------------ восстановление после аварии (S-15)
    def content_revision(self):
        return self.editor.document().revision()

    def recovery_snapshot(self):
        """(метаданные, содержимое) для черновика восстановления; файл пользователя не читается."""
        meta = {"studio": "text", "rich": bool(self.rich), "title": self.title.lstrip("*"), "path": self.path}
        if self.rich:
            return dict(meta, format="html"), self.editor.document().toHtml()
        return dict(meta, format="text", encoding=self.encoding, newline=self.newline), self.editor.toPlainText()

    @classmethod
    def from_recovery(cls, main, meta, content):
        """Новая несохранённая вкладка из черновика. Исходный файл не перезаписывается: сохранить
        можно через «Сохранить как»."""
        tab = cls.new_document(main, bool(meta.get("rich")))
        if meta.get("format") == "html":
            tab.editor.document().setHtml(content)
        else:
            tab.editor.setPlainText(content)
            tab.encoding = meta.get("encoding") or tab.encoding
            tab.newline = meta.get("newline") or tab.newline
        tab.editor.document().setModified(True)
        src = meta.get("path") or meta.get("title") or ""
        tab.show_banner(_t(f"Восстановлено после аварийного завершения: {src}. Документ не сохранён — "
                           "сохраните его («Сохранить как»)."))
        return tab

    def _page_to_save(self, template):
        """Лист для записи в файл; None — оставить как в исходном DOCX (поля не меняли)."""
        if not isinstance(self.editor, RichEdit):
            return None
        page = self.editor.page()
        if template and self.loaded_page and all(abs(page[k] - self.loaded_page[k]) < 0.05 for k in page):
            return None
        return page

    def print_doc(self):
        from PySide6.QtPrintSupport import QPrinter, QPrintDialog
        printer = QPrinter(QPrinter.HighResolution)
        printer.setDocName(os.path.basename(self.path or _t("Документ")))
        rich = isinstance(self.editor, RichEdit)
        if rich:
            officeio.set_printer_page(printer, self.editor.page())
        dlg = QPrintDialog(printer, self)
        if self.editor.textCursor().hasSelection():
            dlg.setOption(QPrintDialog.PrintSelection, True)
        if dlg.exec() != QDialog.Accepted:
            return
        if not rich:
            self.editor.print_(printer)
            return
        officeio.set_printer_page(printer, self.editor.page(), margins_only=True)  # бумагу мог сменить диалог
        doc = self.editor.document()
        c = self.editor.textCursor()
        if printer.printRange() == QPrinter.Selection and c.hasSelection():
            part = QTextDocument()
            part.setDefaultFont(doc.defaultFont())
            QTextCursor(part).insertFragment(c.selection())
            officeio.print_qdoc(part, printer, resources_from=doc)
        else:
            officeio.print_qdoc(doc, printer)

    def export_pdf(self, path):
        doc = self.editor.document()
        if not self.rich:
            doc = doc.clone()
            doc.setDefaultFont(self.editor.font())
        officeio.export_pdf(doc, path, self.editor.page() if isinstance(self.editor, RichEdit) else None)

    def plain_text(self):
        return self.editor.toPlainText()

    def selected_text(self):
        return self.editor.textCursor().selectedText().replace(" ", "\n").replace(" ", "\n")

    def close_document(self):
        if self._replace_dlg:
            self._replace_dlg.close()

    # ------------------------------------------------ общие действия вкладки
    def undo(self):
        self.editor.undo()

    def redo(self):
        self.editor.redo()

    def copy(self):
        self.editor.copy()

    def select_all(self):
        self.editor.selectAll()

    def can_undo(self):
        return self.editor.document().isUndoAvailable()

    def can_redo(self):
        return self.editor.document().isRedoAvailable()

    def edit_book_meta(self):
        meta = bookio.default_meta(self.editor.document(), self.path or _t("Книга"), self.book_meta)
        d = BookMetaDialog(meta, self)
        if d.exec():
            self.book_meta = d.values()
            self.editor.document().setModified(True)


class BookMetaDialog(QDialog):
    def __init__(self, meta, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QPlainTextEdit as _PTE
        self.setWindowTitle(_t("Свойства книги"))
        self.meta = dict(meta)
        lay = QFormLayout(self)
        self.title = QLineEdit(meta.get("title", ""))
        self.authors = QLineEdit(", ".join(meta.get("authors") or []))
        self.authors.setPlaceholderText(_t("Имя Фамилия, Имя Фамилия"))
        self.lang = QComboBox()
        self.lang.setEditable(True)
        self.lang.addItems(["ru", "en", "uk", "be", "de", "fr", "es", "it", "he"])
        self.lang.setCurrentText(meta.get("lang") or "ru")
        self.genre = QLineEdit(meta.get("genre", ""))
        self.genre.setPlaceholderText(_t("например prose_contemporary, sf, detective"))
        self.annotation = _PTE(meta.get("annotation", ""))
        self.annotation.setFixedHeight(90)
        lay.addRow(_t("Название:"), self.title)
        lay.addRow(_t("Авторы:"), self.authors)
        lay.addRow(_t("Язык:"), self.lang)
        lay.addRow(_t("Жанр:"), self.genre)
        lay.addRow(_t("Аннотация:"), self.annotation)
        row = QHBoxLayout()
        self.cover_label = QLabel()
        self.cover_label.setFixedSize(110, 150)
        self.cover_label.setStyleSheet("border:1px solid #aaa; background:#f4f4f4")
        self.cover_label.setAlignment(Qt.AlignCenter)
        col = QVBoxLayout()
        b1 = QPushButton(_t("Выбрать обложку…"))
        b1.clicked.connect(self._pick_cover)
        b2 = QPushButton(_t("Убрать обложку"))
        b2.clicked.connect(lambda: self._set_cover(None))
        col.addWidget(b1)
        col.addWidget(b2)
        col.addStretch()
        row.addWidget(self.cover_label)
        row.addLayout(col)
        lay.addRow(_t("Обложка:"), row)
        self._set_cover(meta.get("cover"))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)
        self.resize(480, 0)

    def _set_cover(self, data):
        self.meta["cover"] = data
        img = QImage.fromData(data) if data else QImage()
        if img.isNull():
            self.cover_label.setPixmap(QPixmap())
            self.cover_label.setText(_t("нет"))
        else:
            self.cover_label.setPixmap(QPixmap.fromImage(img).scaled(108, 148, Qt.KeepAspectRatio,
                                                                     Qt.SmoothTransformation))

    def _pick_cover(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Обложка"), "", _t("Изображения (*.png *.jpg *.jpeg *.gif *.bmp)"))
        if path:
            with open(path, "rb") as f:
                self._set_cover(f.read())

    def values(self):
        m = dict(self.meta)
        m["title"] = self.title.text().strip()
        m["authors"] = [a.strip() for a in self.authors.text().split(",") if a.strip()]
        m["lang"] = self.lang.currentText().strip() or "ru"
        m["genre"] = self.genre.text().strip()
        m["annotation"] = self.annotation.toPlainText().strip()
        return m
