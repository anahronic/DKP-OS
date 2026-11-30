"""Холст с непрерывной прокруткой страниц, выделением текста и инструментами."""
import datetime as dt
from collections import OrderedDict

import pymupdf as fitz
from PySide6.QtCore import Qt, QRect, QRectF, QPoint, QPointF, QUrl, Signal
from PySide6.QtGui import (QPainter, QImage, QPixmap, QColor, QPen, QBrush,
                           QPainterPath, QGuiApplication, QDesktopServices, QPolygonF)
from PySide6.QtWidgets import QWidget, QMenu, QInputDialog, QMessageBox

from .utils import author_name, rgb
from .i18n import _t
from . import theme

GAP = 12
MARGIN = 16
BG = QColor("#525659")
MAX_FULL_PIXELS = 24_000_000


class Tool:
    HAND = "hand"
    SELECT = "select"
    HIGHLIGHT = "highlight"
    UNDERLINE = "underline"
    STRIKE = "strikeout"
    NOTE = "note"
    TEXT = "text"            # «Заполнить и подписать»: текст без рамки
    FREETEXT = "freetext"    # текстовое поле-комментарий с рамкой
    INK = "ink"
    RECT = "rect"
    ELLIPSE = "ellipse"
    LINE = "line"
    ARROW = "arrow"
    ERASER = "eraser"
    STAMP = "stamp"
    SIGNATURE = "signature"
    DIGSIG = "digsig"
    CHECK = "check"
    CROSS = "cross"
    DOT = "dot"
    DATE = "date"


MARKUP = {Tool.HIGHLIGHT, Tool.UNDERLINE, Tool.STRIKE}
DRAG_TOOLS = {Tool.RECT, Tool.ELLIPSE, Tool.LINE, Tool.ARROW, Tool.DIGSIG,
              Tool.SIGNATURE, Tool.FREETEXT}
CLICK_TOOLS = {Tool.NOTE, Tool.TEXT, Tool.STAMP, Tool.ERASER, Tool.CHECK,
               Tool.CROSS, Tool.DOT, Tool.DATE}

ANNOT_NAMES = {
    fitz.PDF_ANNOT_TEXT: _t("Заметка"), fitz.PDF_ANNOT_FREE_TEXT: _t("Текст"),
    fitz.PDF_ANNOT_HIGHLIGHT: _t("Выделение"), fitz.PDF_ANNOT_UNDERLINE: _t("Подчёркивание"),
    fitz.PDF_ANNOT_STRIKE_OUT: _t("Зачёркивание"), fitz.PDF_ANNOT_SQUIGGLY: _t("Волнистая линия"),
    fitz.PDF_ANNOT_INK: _t("Рисунок"), fitz.PDF_ANNOT_SQUARE: _t("Прямоугольник"),
    fitz.PDF_ANNOT_CIRCLE: _t("Эллипс"), fitz.PDF_ANNOT_LINE: _t("Линия"),
    fitz.PDF_ANNOT_STAMP: _t("Штамп"), fitz.PDF_ANNOT_POLYGON: _t("Многоугольник"),
    fitz.PDF_ANNOT_POLY_LINE: _t("Ломаная"), fitz.PDF_ANNOT_FILE_ATTACHMENT: _t("Вложение"),
    fitz.PDF_ANNOT_CARET: _t("Вставка"), fitz.PDF_ANNOT_REDACT: _t("Скрытие"),
}
SKIP_ANNOTS = {fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_WIDGET, fitz.PDF_ANNOT_POPUP}
STAMPS = ["Approved", "AsIs", "Confidential", "Departmental", "Experimental",
          "Expired", "Final", "ForComment", "ForPublicRelease", "NotApproved",
          "NotForPublicRelease", "Sold", "TopSecret", "Draft"]


class PageCanvas(QWidget):
    zoomRequested = Signal(float, QPoint)
    statusMessage = Signal(str)
    toolFinished = Signal()

    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.zoom = 1.0
        self.columns = 1
        self.night = False
        self.show_fields = True
        self.tool = Tool.HAND
        self.color = QColor("#e53935")
        self.hl_color = QColor("#ffeb3b")
        self.fill_color = None
        self.width_pt = 2.0
        self.font_size = 12
        self.opacity = 1.0
        self.stamp_id = 0
        self.sig_png = None
        self.sig_aspect = 3.0
        self.sig_pixmap = None

        self.rects = []
        self.sizes = []
        self.rot = []
        self.derot = []
        self._cache = OrderedDict()
        self._clip_cache = {}
        self._words = {}
        self._fields = {}
        self.search_hits = {}
        self.current_hit = None
        self.sel_page = -1
        self.sel_words = []
        self.sel_annot = None
        self._drag = None
        self._ink = []
        self._pan = None
        self._moving = None
        self._click_target = False
        self._hover = None

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)

    # ------------------------------------------------------------ геометрия
    @property
    def doc(self):
        return self.tab.doc

    def reload_pages(self):
        self.sizes, self.rot, self.derot = [], [], []
        for i in range(len(self.doc)):
            p = self.doc.load_page(i)
            self.sizes.append((p.rect.width, p.rect.height))
            self.rot.append(p.rotation_matrix)
            self.derot.append(p.derotation_matrix)
        self._words.clear()
        self._fields.clear()
        self.invalidate()
        self.relayout()

    def relayout(self):
        n = len(self.sizes)
        z = self.zoom
        cols = max(1, self.columns)
        rows = [list(range(i, min(i + cols, n))) for i in range(0, n, cols)]
        row_w = [sum(self.sizes[i][0] * z for i in r) + GAP * (len(r) - 1) for r in rows]
        W = max(max(row_w, default=0) + 2 * MARGIN, self.tab.viewport_width())
        y = MARGIN
        rects = [None] * n
        for r, rw in zip(rows, row_w):
            x = (W - rw) / 2
            h = max(self.sizes[i][1] * z for i in r)
            for i in r:
                w_, h_ = self.sizes[i][0] * z, self.sizes[i][1] * z
                rects[i] = QRect(int(x), int(y + (h - h_) / 2), int(round(w_)), int(round(h_)))
                x += w_ + GAP
            y += h + GAP
        self.rects = rects
        self.resize(int(W), int(y - GAP + MARGIN))
        self.update()

    def invalidate(self, pages=None):
        if pages is None:
            self._cache.clear()
            self._clip_cache.clear()
            self._words.clear()
            self._fields.clear()
        else:
            for i in pages:
                self._cache.pop(i, None)
                self._clip_cache.pop(i, None)
                self._words.pop(i, None)
                self._fields.pop(i, None)
        self.update()

    def page_at(self, pos):
        for i, r in enumerate(self.rects):
            if r.contains(pos):
                return i
        return -1

    def nearest_page(self, pos):
        i = self.page_at(pos)
        if i >= 0:
            return i
        best, bd = -1, 1e18
        for k, r in enumerate(self.rects):
            d = abs(r.center().y() - pos.y()) + abs(r.center().x() - pos.x())
            if d < bd:
                best, bd = k, d
        return best

    def w2f(self, i, pos):
        r = self.rects[i]
        return fitz.Point((pos.x() - r.x()) / self.zoom, (pos.y() - r.y()) / self.zoom) * self.derot[i]

    def f2w(self, i, frect):
        fr = fitz.Rect(frect) * self.rot[i]
        r = self.rects[i]
        z = self.zoom
        return QRectF(r.x() + fr.x0 * z, r.y() + fr.y0 * z, fr.width * z, fr.height * z)

    def fpoint2w(self, i, pt):
        p = fitz.Point(pt) * self.rot[i]
        r = self.rects[i]
        return QPointF(r.x() + p.x * self.zoom, r.y() + p.y * self.zoom)

    def rect_from_display(self, i, qr):
        a = self.w2f(i, qr.topLeft())
        b = self.w2f(i, qr.bottomRight())
        return fitz.Rect(a, b).normalize()

    # ------------------------------------------------------------ рендер
    def _render(self, i, clip=None):
        dpr = self.devicePixelRatioF()
        page = self.doc.load_page(i)
        m = fitz.Matrix(self.zoom * dpr, self.zoom * dpr)
        pix = page.get_pixmap(matrix=m, annots=True, alpha=False, clip=clip)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                     QImage.Format_RGB888).copy()
        if self.night:
            img.invertPixels()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(dpr)
        return pm

    def _page_pixmap(self, i, visible):
        r = self.rects[i]
        dpr = self.devicePixelRatioF()
        if r.width() * r.height() * dpr * dpr <= MAX_FULL_PIXELS:
            pm = self._cache.get(i)
            if pm is None:
                pm = self._render(i)
                self._cache[i] = pm
                while len(self._cache) > 30:
                    self._cache.popitem(last=False)
            else:
                self._cache.move_to_end(i)
            return pm, QRectF(r)
        # очень крупный масштаб — рисуем только видимую часть
        vis = visible.intersected(r)
        cached = self._clip_cache.get(i)
        if cached and cached[0].contains(vis):
            return cached[1], QRectF(cached[0])
        area = vis.adjusted(-300, -300, 300, 300).intersected(r)
        z = self.zoom
        clip = fitz.Rect((area.x() - r.x()) / z, (area.y() - r.y()) / z,
                         (area.x() + area.width() - r.x()) / z,
                         (area.y() + area.height() - r.y()) / z)
        pm = self._render(i, clip)
        self._clip_cache[i] = (area, pm)
        return pm, QRectF(area)

    def field_rects(self, i):
        if i not in self._fields:
            out = []
            try:
                for w in self.doc.load_page(i).widgets():
                    signed = False
                    if w.field_type == fitz.PDF_WIDGET_TYPE_SIGNATURE:
                        signed = self.doc.xref_get_key(w.xref, "V")[0] != "null"
                    out.append((fitz.Rect(w.rect), w.field_type, signed))
            except Exception:
                pass
            self._fields[i] = out
        return self._fields[i]

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(e.rect(), theme.qcolor("pdf_bg"))
        visible = self.visibleRegion().boundingRect()
        for i, r in enumerate(self.rects):
            if not r.intersects(e.rect()):
                continue
            p.fillRect(r.translated(3, 3), QColor(0, 0, 0, 90))
            p.fillRect(r, Qt.white)
            try:
                pm, target = self._page_pixmap(i, visible)
                p.drawPixmap(target, pm, QRectF(pm.rect()))
            except Exception as ex:
                p.drawText(r, Qt.AlignCenter, _t(f"Ошибка отрисовки: {ex}"))
            self._paint_overlays(p, i)
        self._paint_ghost(p)
        p.end()

    def _paint_overlays(self, p, i):
        p.setPen(Qt.NoPen)
        if self.show_fields:
            for fr, ftype, signed in self.field_rects(i):
                wr = self.f2w(i, fr)
                if ftype == fitz.PDF_WIDGET_TYPE_SIGNATURE:
                    if not signed:
                        p.setBrush(QColor(255, 170, 0, 50))
                        p.setPen(QPen(QColor(230, 120, 0), 1, Qt.DashLine))
                        p.drawRect(wr)
                        p.setPen(QColor(200, 90, 0))
                        p.drawText(wr, Qt.AlignCenter, _t("✍ Подписать"))
                        p.setPen(Qt.NoPen)
                else:
                    p.setBrush(QColor(70, 130, 255, 40))
                    p.drawRect(wr)
        for fr in self.search_hits.get(i, ()):
            cur = self.current_hit is not None and self.current_hit[0] == i and self.current_hit[1] == fr
            p.setBrush(QColor(255, 120, 0, 130) if cur else QColor(255, 230, 0, 100))
            p.drawRect(self.f2w(i, fr))
        if self.sel_page == i and self.sel_words:
            p.setBrush(QColor(0, 120, 215, 80))
            for fr in self.selection_line_rects():
                p.drawRect(self.f2w(i, fr))
        if self.sel_annot and self.sel_annot[0] == i:
            wr = self.sel_annot[2]
            if self._moving and self._moving["moved"]:
                wr = wr.translated(self._moving["offset"])
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 120, 215), 1.5, Qt.DashLine))
            p.drawRect(wr.adjusted(-3, -3, 3, 3))
        d = self._drag
        if d and d["page"] == i:
            pen = QPen(self.color, max(1.0, self.width_pt * self.zoom))
            p.setBrush(Qt.NoBrush)
            if self.tool == Tool.INK and len(self._ink) > 1:
                p.setPen(pen)
                p.drawPolyline(QPolygonF([QPointF(q) for q in self._ink]))
            elif self.tool in DRAG_TOOLS and "end" in d:
                qr = QRect(d["start"], d["end"]).normalized()
                if self.tool in (Tool.LINE, Tool.ARROW):
                    p.setPen(pen)
                    p.drawLine(d["start"], d["end"])
                elif self.tool == Tool.ELLIPSE:
                    p.setPen(pen)
                    p.drawEllipse(qr)
                elif self.tool == Tool.RECT:
                    p.setPen(pen)
                    p.drawRect(qr)
                elif self.tool == Tool.SIGNATURE and self.sig_pixmap:
                    p.setOpacity(0.7)
                    p.drawPixmap(self._fit_aspect(qr), self.sig_pixmap)
                    p.setOpacity(1)
                else:
                    p.setPen(QPen(QColor(0, 120, 215), 1, Qt.DashLine))
                    p.setBrush(QColor(0, 120, 215, 30))
                    p.drawRect(qr)
            elif d.get("markup_rect"):
                p.setPen(QPen(QColor(0, 120, 215), 1, Qt.DotLine))
                p.drawRect(QRect(d["start"], d["end"]).normalized())

    def _fit_aspect(self, qr):
        w, h = qr.width(), qr.height()
        if w / max(h, 1) > self.sig_aspect:
            w = int(h * self.sig_aspect)
        else:
            h = int(w / self.sig_aspect)
        return QRect(qr.x(), qr.y(), max(w, 1), max(h, 1))

    def _default_sig_rect(self, pos):
        w = 160 * self.zoom
        h = w / self.sig_aspect
        return QRect(int(pos.x() - w / 2), int(pos.y() - h / 2), int(w), int(h))

    def _paint_ghost(self, p):
        if (self.tool == Tool.SIGNATURE and self.sig_pixmap and self._hover is not None
                and self._drag is None and self.page_at(self._hover) >= 0):
            p.setOpacity(0.55)
            p.drawPixmap(self._default_sig_rect(self._hover), self.sig_pixmap)
            p.setOpacity(1)

    # ------------------------------------------------------------ текст
    def words(self, i):
        if i not in self._words:
            self._words[i] = self.doc.load_page(i).get_text("words")
        return self._words[i]

    @staticmethod
    def _nearest_word(ws, pt):
        best, bd = 0, 1e18
        for k, w in enumerate(ws):
            x0, y0, x1, y1 = w[:4]
            if x0 <= pt.x <= x1 and y0 <= pt.y <= y1:
                return k
            dx = max(x0 - pt.x, 0, pt.x - x1)
            dy = max(y0 - pt.y, 0, pt.y - y1)
            dist = dx * dx + (dy * 3) ** 2
            if dist < bd:
                best, bd = k, dist
        return best

    def _update_text_selection(self):
        d = self._drag
        i = d["page"]
        self.sel_page = i
        self.sel_words = []
        s, e = d["start"], d["end"]
        if (s - e).manhattanLength() < 4:
            return
        ws = self.words(i)
        if not ws:
            d["markup_rect"] = True
            return
        a = self._nearest_word(ws, self.w2f(i, s))
        b = self._nearest_word(ws, self.w2f(i, e))
        if a > b:
            a, b = b, a
        self.sel_words = list(range(a, b + 1))

    def selection_line_rects(self):
        ws = self.words(self.sel_page)
        lines = OrderedDict()
        for k in self.sel_words:
            w = ws[k]
            key = (w[5], w[6])
            r = fitz.Rect(w[:4])
            lines[key] = lines[key] | r if key in lines else r
        return list(lines.values())

    def selected_text(self):
        if self.sel_page < 0 or not self.sel_words:
            return ""
        ws = self.words(self.sel_page)
        out, prev = [], None
        for k in self.sel_words:
            w = ws[k]
            key = (w[5], w[6])
            if prev is not None:
                out.append("\n" if key != prev else " ")
            out.append(w[4])
            prev = key
        return "".join(out)

    def select_all_on_page(self, i):
        ws = self.words(i)
        self.sel_page = i
        self.sel_words = list(range(len(ws)))
        self.update()

    def clear_selection(self):
        self.sel_page = -1
        self.sel_words = []
        self.update()

    def copy_selection(self):
        t = self.selected_text()
        if t:
            QGuiApplication.clipboard().setText(t)
            self.statusMessage.emit(_t(f"Скопировано символов: {len(t)}"))

    # ------------------------------------------------------------ поиск объектов
    def annot_at(self, i, pt):
        found = None
        page = self.doc.load_page(i)
        for a in page.annots():
            if a.type[0] in SKIP_ANNOTS:
                continue
            r = fitz.Rect(a.rect)
            if (r + (-3, -3, 3, 3)).contains(pt):
                found = (a.xref, r, a.type[0])
        return found

    def link_at(self, i, pt):
        for ln in self.doc.load_page(i).get_links():
            if fitz.Rect(ln["from"]).contains(pt):
                return ln
        return None

    def widget_at(self, i, pt):
        for fr, ftype, _ in self.field_rects(i):
            if fr.contains(pt):
                return ftype
        return None

    # ------------------------------------------------------------ мышь
    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position().toPoint()
        if e.button() == Qt.MiddleButton:
            self._pan = (e.globalPosition().toPoint(), self.tab.scroll_values())
            self.setCursor(Qt.ClosedHandCursor)
            return
        if e.button() != Qt.LeftButton:
            return
        i = self.page_at(pos)
        t = self.tool
        if t == Tool.HAND:
            if i >= 0:
                pt = self.w2f(i, pos)
                a = self.annot_at(i, pt)
                if a is not None:
                    self.sel_annot = (i, a[0], self.f2w(i, a[1]), a[2])
                    self._moving = {"page": i, "xref": a[0], "start": pos,
                                    "offset": QPoint(0, 0), "moved": False}
                    self.update()
                    return
                self.sel_annot = None
                if self.widget_at(i, pt) is not None or self.link_at(i, pt) is not None:
                    self._click_target = True
                    return
            self.sel_annot = None
            self.clear_selection()
            self._pan = (e.globalPosition().toPoint(), self.tab.scroll_values())
            self.setCursor(Qt.ClosedHandCursor)
        elif t == Tool.SELECT or t in MARKUP:
            self.clear_selection()
            if i >= 0:
                self._drag = {"page": i, "start": pos, "end": pos}
        elif t == Tool.INK:
            if i >= 0:
                self._ink = [pos]
                self._drag = {"page": i}
        elif t in DRAG_TOOLS:
            if i >= 0:
                self._drag = {"page": i, "start": pos, "end": pos}
        elif t in CLICK_TOOLS and i >= 0:
            self._drag = None
        self.update()

    def _clamp(self, i, pos):
        r = self.rects[i]
        return QPoint(min(max(pos.x(), r.left()), r.right()),
                      min(max(pos.y(), r.top()), r.bottom()))

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        self._hover = pos
        if self._pan:
            start, (hv, vv) = self._pan
            delta = e.globalPosition().toPoint() - start
            self.tab.set_scroll_values(hv - delta.x(), vv - delta.y())
            return
        if self._moving:
            off = pos - self._moving["start"]
            self._moving["offset"] = off
            if off.manhattanLength() > 3:
                self._moving["moved"] = True
            self.update()
            return
        if self._drag:
            i = self._drag["page"]
            cp = self._clamp(i, pos)
            if self.tool == Tool.INK:
                self._ink.append(cp)
            else:
                self._drag["end"] = cp
                if self.tool == Tool.SELECT or self.tool in MARKUP:
                    self._update_text_selection()
            self.update()
            return
        self._update_cursor(pos)
        if self.tool == Tool.SIGNATURE:
            self.update()

    def _update_cursor(self, pos):
        i = self.page_at(pos)
        cur = Qt.ArrowCursor
        if self.tool == Tool.HAND:
            cur = Qt.OpenHandCursor
            if i >= 0:
                pt = self.w2f(i, pos)
                if self.widget_at(i, pt) is not None or self.link_at(i, pt) is not None:
                    cur = Qt.PointingHandCursor
                elif self.annot_at(i, pt) is not None:
                    cur = Qt.SizeAllCursor
        elif self.tool == Tool.SELECT or self.tool in MARKUP:
            cur = Qt.IBeamCursor if i >= 0 else Qt.ArrowCursor
        elif self.tool == Tool.ERASER:
            cur = Qt.PointingHandCursor
        elif i >= 0:
            cur = Qt.CrossCursor
        self.setCursor(cur)

    def mouseReleaseEvent(self, e):
        pos = e.position().toPoint()
        if self._pan:
            self._pan = None
            self._update_cursor(pos)
            return
        if self._moving:
            m = self._moving
            self._moving = None
            if m["moved"]:
                self.move_annot(m["page"], m["xref"], m["start"], pos)
            self.update()
            return
        if self._click_target:
            self._click_target = False
            self.handle_click(pos)
            return
        t = self.tool
        if self._drag:
            d = self._drag
            self._drag = None
            i = d["page"]
            if t == Tool.INK:
                pts = [self.w2f(i, q) for q in self._ink]
                self._ink = []
                if len(pts) > 1:
                    self.add_ink(i, [pts])
            elif t in MARKUP:
                self.apply_markup(t, d)
            elif t in DRAG_TOOLS:
                qr = QRect(d["start"], d["end"]).normalized()
                small = qr.width() < 6 and qr.height() < 6
                self.finish_drag_tool(t, i, d, qr, small)
            self.update()
            return
        if t in CLICK_TOOLS:
            i = self.page_at(pos)
            if i >= 0:
                self.click_tool(t, i, pos)

    def mouseDoubleClickEvent(self, e):
        pos = e.position().toPoint()
        i = self.page_at(pos)
        if i < 0:
            return
        pt = self.w2f(i, pos)
        if self.tool in (Tool.HAND, Tool.ERASER):
            a = self.annot_at(i, pt)
            if a:
                self.tab.main.annotation_properties(self.tab, i, a[0])
                return
        if self.tool == Tool.SELECT:
            ws = self.words(i)
            if ws:
                k = self._nearest_word(ws, pt)
                self.sel_page, self.sel_words = i, [k]
                self.update()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            factor = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
            self.zoomRequested.emit(factor, e.position().toPoint())
            e.accept()
        else:
            e.ignore()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete and self.sel_annot:
            self.delete_annot(self.sel_annot[0], self.sel_annot[1])
        elif e.key() == Qt.Key_Escape:
            self.clear_selection()
            self.sel_annot = None
            self._drag = None
            self.toolFinished.emit()
            self.update()
        else:
            super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        pos = e.pos()
        i = self.page_at(pos)
        menu = QMenu(self)
        main = self.tab.main
        if self.sel_words:
            menu.addAction(_t("Копировать"), self.copy_selection)
            menu.addSeparator()
            for kind, label in ((Tool.HIGHLIGHT, _t("Выделить маркером")),
                                (Tool.UNDERLINE, _t("Подчеркнуть")),
                                (Tool.STRIKE, _t("Зачеркнуть"))):
                menu.addAction(label, lambda k=kind: self.markup_selection(k))
            menu.addSeparator()
        if i >= 0:
            a = self.annot_at(i, self.w2f(i, pos))
            if a:
                menu.addAction(_t("Свойства комментария…"),
                               lambda: main.annotation_properties(self.tab, i, a[0]))
                menu.addAction(_t("Удалить комментарий"), lambda: self.delete_annot(i, a[0]))
                menu.addSeparator()
            menu.addAction(_t("Выделить весь текст страницы"), lambda: self.select_all_on_page(i))
            menu.addAction(_t("Повернуть страницу по часовой"), lambda: self.tab.rotate_pages([i], 90))
            menu.addAction(_t("Повернуть страницу против часовой"), lambda: self.tab.rotate_pages([i], -90))
            menu.addAction(_t("Удалить страницу"), lambda: self.tab.delete_pages([i]))
        menu.exec(e.globalPos())

    # ------------------------------------------------------------ правки
    def _begin(self):
        self.tab.begin_edit()

    def _end(self, pages):
        self.tab.end_edit(pages)

    def _style(self, a, color=None, fill=None, width=None):
        c = rgb(color or self.color)
        try:
            a.set_colors(stroke=c, fill=rgb(fill) if fill else None)
        except Exception:
            pass
        if width is not None:
            a.set_border(width=width)
        if self.opacity < 1:
            a.set_opacity(self.opacity)
        a.set_info(title=author_name())
        a.update()

    def handle_click(self, pos):
        i = self.page_at(pos)
        if i < 0:
            return
        pt = self.w2f(i, pos)
        if self.edit_field(i, pt):
            return
        ln = self.link_at(i, pt)
        if not ln:
            return
        kind = ln.get("kind")
        if kind in (fitz.LINK_GOTO, fitz.LINK_NAMED) and ln.get("page", -1) >= 0:
            self.tab.go_to_page(ln["page"], ln.get("to"))
        elif kind == fitz.LINK_URI:
            uri = ln.get("uri", "")
            if QMessageBox.question(self, _t("Открыть ссылку"),
                                    _t(f"Открыть ссылку в браузере?\n{uri}")) == QMessageBox.Yes:
                QDesktopServices.openUrl(QUrl(uri))
        elif kind in (fitz.LINK_LAUNCH, fitz.LINK_GOTOR):
            self.statusMessage.emit(_t("Ссылка на внешний файл: ") + str(ln.get("file", "")))

    def edit_field(self, i, pt):
        page = self.doc.load_page(i)
        for w in page.widgets():
            if not fitz.Rect(w.rect).contains(pt):
                continue
            ft = w.field_type
            if ft == fitz.PDF_WIDGET_TYPE_SIGNATURE:
                self.tab.main.sign_field(self.tab, i, w.field_name, fitz.Rect(w.rect))
                return True
            if ft == fitz.PDF_WIDGET_TYPE_BUTTON:
                return True
            if w.field_flags & fitz.PDF_FIELD_IS_READ_ONLY:
                self.statusMessage.emit(_t("Поле доступно только для чтения"))
                return True
            label = w.field_label or w.field_name or _t("Поле")
            if ft == fitz.PDF_WIDGET_TYPE_TEXT:
                cur = w.field_value or ""
                if w.field_flags & fitz.PDF_TX_FIELD_IS_MULTILINE:
                    text, ok = QInputDialog.getMultiLineText(self, _t("Заполнить поле"), label, cur)
                else:
                    text, ok = QInputDialog.getText(self, _t("Заполнить поле"), label, text=cur)
                if not ok:
                    return True
                self._begin()
                w.field_value = text
                w.update()
            elif ft == fitz.PDF_WIDGET_TYPE_CHECKBOX:
                self._begin()
                on = w.field_value not in (False, "Off", "", None)
                w.field_value = "Off" if on else w.on_state()
                w.update()
            elif ft == fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                self._begin()
                name, xref = w.field_name, w.xref
                w.field_value = w.on_state()
                w.update()
                for other in page.widgets():
                    if other.field_name == name and other.xref != xref:
                        other.field_value = "Off"
                        other.update()
            elif ft in (fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX):
                items = [c[1] if isinstance(c, (list, tuple)) else c
                         for c in (w.choice_values or [])]
                cur = w.field_value if isinstance(w.field_value, str) else ""
                idx = items.index(cur) if cur in items else 0
                editable = bool(w.field_flags & fitz.PDF_CH_FIELD_IS_EDIT)
                val, ok = QInputDialog.getItem(self, _t("Выбор"), label, items, idx, editable)
                if not ok:
                    return True
                self._begin()
                w.field_value = val
                w.update()
            else:
                return True
            self._end([i])
            return True
        return False

    def apply_markup(self, kind, d):
        i = d["page"]
        if self.sel_page == i and self.sel_words:
            rects = self.selection_line_rects()
        else:
            if (d["start"] - d["end"]).manhattanLength() < 6:
                return
            rects = [self.rect_from_display(i, QRect(d["start"], d["end"]).normalized())]
        self.add_markup(i, kind, rects)
        self.clear_selection()

    def markup_selection(self, kind):
        if self.sel_page >= 0 and self.sel_words:
            self.add_markup(self.sel_page, kind, self.selection_line_rects())
            self.clear_selection()

    def add_markup(self, i, kind, rects):
        self._begin()
        page = self.doc.load_page(i)
        quads = [r.quad for r in rects]
        if kind == Tool.HIGHLIGHT:
            a = page.add_highlight_annot(quads=quads)
            color = self.hl_color
        elif kind == Tool.UNDERLINE:
            a = page.add_underline_annot(quads=quads)
            color = self.color
        else:
            a = page.add_strikeout_annot(quads=quads)
            color = self.color
        self._style(a, color=color)
        self._end([i])

    def add_ink(self, i, strokes, color=None, width=None):
        self._begin()
        page = self.doc.load_page(i)
        a = page.add_ink_annot([[(p.x, p.y) for p in s] for s in strokes])
        self._style(a, color=color, width=width if width is not None else self.width_pt)
        self._end([i])

    def finish_drag_tool(self, t, i, d, qr, small):
        page_rect = QRectF(self.rects[i])
        if t in (Tool.RECT, Tool.ELLIPSE):
            if small:
                return
            self._begin()
            page = self.doc.load_page(i)
            r = self.rect_from_display(i, qr)
            a = page.add_rect_annot(r) if t == Tool.RECT else page.add_circle_annot(r)
            self._style(a, fill=self.fill_color, width=self.width_pt)
            self._end([i])
        elif t in (Tool.LINE, Tool.ARROW):
            if small:
                return
            self._begin()
            page = self.doc.load_page(i)
            a = page.add_line_annot(self.w2f(i, d["start"]), self.w2f(i, d["end"]))
            if t == Tool.ARROW:
                a.set_line_ends(fitz.PDF_ANNOT_LE_NONE, fitz.PDF_ANNOT_LE_OPEN_ARROW)
            self._style(a, width=self.width_pt)
            self._end([i])
        elif t == Tool.FREETEXT:
            text, ok = QInputDialog.getMultiLineText(self, _t("Текстовый комментарий"), _t("Текст:"))
            if not ok or not text.strip():
                return
            if small:
                qr = self._text_box(d["start"], text, self.font_size)
            self.add_freetext(i, self.rect_from_display(i, qr), text, border=True)
        elif t == Tool.SIGNATURE:
            if not self.sig_png:
                return
            qr = self._default_sig_rect(d["start"]) if small else self._fit_aspect(qr)
            qr = qr.intersected(page_rect.toRect())
            self._begin()
            page = self.doc.load_page(i)
            a = page.add_stamp_annot(self.rect_from_display(i, qr), stamp=self.sig_png)
            a.set_info(title=author_name(), subject=_t("Подпись"))
            a.update()
            self._end([i])
            self.toolFinished.emit()
        elif t == Tool.DIGSIG:
            if small:
                qr = QRect(int(d["start"].x()), int(d["start"].y()),
                           int(200 * self.zoom), int(60 * self.zoom))
            self.toolFinished.emit()
            self.tab.main.digital_sign(self.tab, i, self.rect_from_display(i, qr))

    def _text_box(self, pos, text, fs):
        font = fitz.Font("helv")
        lines = text.split("\n")
        w = max(font.text_length(line, fontsize=fs) for line in lines) * 1.1 + 8
        h = len(lines) * fs * 1.25 + 6
        return QRect(pos.x(), pos.y() - int(fs * 0.7 * self.zoom),
                     int(w * self.zoom), int(h * self.zoom))

    def add_freetext(self, i, rect, text, border=False, fs=None, color=None):
        fs = fs or self.font_size
        self._begin()
        page = self.doc.load_page(i)
        a = page.add_freetext_annot(
            rect, text, fontsize=fs, fontname="Helv",
            text_color=rgb(color or self.color),
            fill_color=(1, 1, 0.85) if border else None,
            border_width=1 if border else 0,
            rotate=page.rotation)
        a.set_info(title=author_name())
        if self.opacity < 1:
            a.set_opacity(self.opacity)
        a.update()
        self._end([i])

    def click_tool(self, t, i, pos):
        pt = self.w2f(i, pos)
        if t == Tool.ERASER:
            a = self.annot_at(i, pt)
            if a:
                self.delete_annot(i, a[0])
            return
        if t == Tool.NOTE:
            text, ok = QInputDialog.getMultiLineText(self, _t("Заметка"), _t("Текст заметки:"))
            if not ok:
                return
            self._begin()
            page = self.doc.load_page(i)
            a = page.add_text_annot(pt, text, icon="Comment")
            a.set_info(content=text)
            self._style(a, color=self.hl_color)
            self._end([i])
        elif t in (Tool.TEXT, Tool.DATE):
            if t == Tool.DATE:
                text = dt.date.today().strftime("%d.%m.%Y")
            else:
                text, ok = QInputDialog.getMultiLineText(self, _t("Добавить текст"), _t("Текст:"))
                if not ok or not text.strip():
                    return
            qr = self._text_box(pos, text, self.font_size)
            self.add_freetext(i, self.rect_from_display(i, qr), text,
                              color=self.color if self.color != QColor("#e53935") else QColor("black"))
        elif t == Tool.STAMP:
            w, h = 190 * self.zoom, 50 * self.zoom
            qr = QRect(int(pos.x() - w / 2), int(pos.y() - h / 2), int(w), int(h))
            self._begin()
            page = self.doc.load_page(i)
            a = page.add_stamp_annot(self.rect_from_display(i, qr), stamp=self.stamp_id)
            a.set_info(title=author_name())
            a.update()
            self._end([i])
        elif t in (Tool.CHECK, Tool.CROSS, Tool.DOT):
            s = max(self.font_size, 8) * self.zoom
            x, y = pos.x(), pos.y()
            if t == Tool.CHECK:
                strokes = [[QPointF(x - s / 2, y), QPointF(x - s / 8, y + s / 2.5),
                            QPointF(x + s / 2, y - s / 2)]]
            elif t == Tool.CROSS:
                strokes = [[QPointF(x - s / 2, y - s / 2), QPointF(x + s / 2, y + s / 2)],
                           [QPointF(x - s / 2, y + s / 2), QPointF(x + s / 2, y - s / 2)]]
            else:
                r = s / 5
                strokes = [[QPointF(x - r, y), QPointF(x + r, y)]]
            fstrokes = [[self.w2f(i, q) for q in st] for st in strokes]
            width = max(self.font_size, 8) / (1.6 if t == Tool.DOT else 7)
            color = self.color if self.color != QColor("#e53935") else QColor("black")
            self.add_ink(i, fstrokes, color=color, width=width)

    def delete_annot(self, i, xref):
        self._begin()
        page = self.doc.load_page(i)
        a = page.load_annot(xref)
        if a:
            page.delete_annot(a)
        self.sel_annot = None
        self._end([i])

    def move_annot(self, i, xref, start, end):
        p0, p1 = self.w2f(i, start), self.w2f(i, end)
        dx, dy = p1.x - p0.x, p1.y - p0.y
        page = self.doc.load_page(i)
        a = page.load_annot(xref)
        if a is None:
            return
        t = a.type[0]
        if t in (fitz.PDF_ANNOT_HIGHLIGHT, fitz.PDF_ANNOT_UNDERLINE,
                 fitz.PDF_ANNOT_STRIKE_OUT, fitz.PDF_ANNOT_SQUIGGLY):
            self.statusMessage.emit(_t("Разметку текста переместить нельзя"))
            return
        self._begin()
        page = self.doc.load_page(i)
        a = page.load_annot(xref)
        if t in (fitz.PDF_ANNOT_INK, fitz.PDF_ANNOT_LINE, fitz.PDF_ANNOT_POLYGON,
                 fitz.PDF_ANNOT_POLY_LINE):
            colors, border, opacity, info = a.colors, a.border, a.opacity, a.info
            verts = a.vertices
            if t == fitz.PDF_ANNOT_INK:
                new = page.add_ink_annot([[(x + dx, y + dy) for x, y in s] for s in verts])
            elif t == fitz.PDF_ANNOT_LINE:
                ends = a.line_ends
                new = page.add_line_annot(fitz.Point(verts[0]) + (dx, dy),
                                          fitz.Point(verts[1]) + (dx, dy))
                if ends:
                    new.set_line_ends(*ends)
            elif t == fitz.PDF_ANNOT_POLYGON:
                new = page.add_polygon_annot([(x + dx, y + dy) for x, y in verts])
            else:
                new = page.add_polyline_annot([(x + dx, y + dy) for x, y in verts])
            new.set_colors(stroke=colors.get("stroke"), fill=colors.get("fill"))
            if border.get("width") is not None:
                new.set_border(width=border["width"])
            if opacity is not None and 0 <= opacity < 1:
                new.set_opacity(opacity)
            new.set_info(info)
            new.update()
            page.delete_annot(a)
            new_xref = new.xref
        else:
            r = fitz.Rect(a.rect) + (dx, dy, dx, dy)
            a.set_rect(r)
            if t != fitz.PDF_ANNOT_STAMP:
                a.update()
            new_xref = xref
        self._end([i])
        na = self.annot_at_xref(i, new_xref)
        self.sel_annot = (i, new_xref, self.f2w(i, na), t) if na is not None else None

    def annot_at_xref(self, i, xref):
        page = self.doc.load_page(i)
        a = page.load_annot(xref)
        return fitz.Rect(a.rect) if a else None
