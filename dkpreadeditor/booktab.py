"""Вкладка чтения электронных книг (EPUB, FB2, MOBI, CBZ…): перекомпоновка текста под окно,
размер и вид шрифта, темы, оглавление, закладки, поиск, запоминание позиции."""
import os

import pymupdf as fitz
from PySide6.QtCore import Qt, Signal, QTimer, QRectF, QPointF
from PySide6.QtGui import QImage, QPixmap, QPainter, QColor, QKeySequence, QAction, QTransform
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QToolBar, QTreeWidget, QTreeWidgetItem,
    QTabWidget, QListWidget, QListWidgetItem, QSlider, QLabel, QToolButton, QComboBox, QMenu,
    QMessageBox, QFileDialog, QApplication, QInputDialog, QDialog, QProgressDialog)

from . import bookio
from .utils import APP_NAME, settings
from . import theme
from .toolbars import REGISTRY
from .i18n import _t

PX = 96 / 72
THEMES = {  # название: (цвет бумаги, тонирование (чёрный, белый) или None)
    _t("Светлая"): ("#ffffff", None),
    _t("Сепия"): ("#f4ecd8", (0x3b2a1a, 0xf4ecd8)),
    _t("Серая"): ("#e0e0e0", (0x202020, 0xe0e0e0)),
    _t("Ночная"): ("#1e1e1e", (0xc8c8c8, 0x1e1e1e)),
}
FONTS = {_t("Как в книге"): None, _t("С засечками"): "serif", _t("Без засечек"): "sans-serif", _t("Моноширинный"): "monospace"}
SPACING = {_t("Как в книге"): None, "1.0": 1.0, "1.2": 1.2, "1.4": 1.4, "1.6": 1.6, "2.0": 2.0}
MARGINS = {_t("Узкие"): 16, _t("Обычные"): 48, _t("Широкие"): 110}


def open_book_document(path):
    """fitz.Document для книги (FB2 в zip MuPDF сам не распознаёт)."""
    ext = bookio.book_ext(path)
    if ext == ".fbz":
        return fitz.open(stream=bookio._fb2_bytes(path), filetype="fb2")
    if ext in (".azw", ".azw3", ".prc", ".pdb"):
        with open(path, "rb") as f:
            return fitz.open(stream=f.read(), filetype="mobi")
    return fitz.open(path)


class BookView(QWidget):
    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.pixmaps = []  # [(QPixmap, QRectF)]
        self.highlights = []  # [(индекс в pixmaps, QRectF в пикселях)]
        self.paper = QColor("#ffffff")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self._wheel = 0

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), self.paper)
        for pm, r in self.pixmaps:
            p.drawPixmap(r.topLeft(), pm)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 200, 0, 90))
        for k, r in self.highlights:
            if k < len(self.pixmaps):
                p.drawRect(r.translated(self.pixmaps[k][1].topLeft()))
        if self.tab.spread and len(self.pixmaps) == 2:
            x = (self.pixmaps[0][1].right() + self.pixmaps[1][1].left()) / 2
            p.setPen(QColor(128, 128, 128, 60))
            p.drawLine(QPointF(x, 20), QPointF(x, self.height() - 20))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.tab.schedule_layout()

    def mousePressEvent(self, e):
        self.setFocus()
        if e.button() != Qt.LeftButton:
            return
        x = e.position().x()
        if x < self.width() / 3:
            self.tab.prev_page()
        elif x > self.width() * 2 / 3:
            self.tab.next_page()

    def mouseMoveEvent(self, e):
        x = e.position().x()
        self.setCursor(Qt.PointingHandCursor if x < self.width() / 3 or x > self.width() * 2 / 3
                       else Qt.ArrowCursor)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.tab.change_font(1 if e.angleDelta().y() > 0 else -1)
            return
        self._wheel += e.angleDelta().y()
        while self._wheel <= -120:
            self._wheel += 120
            self.tab.next_page()
        while self._wheel >= 120:
            self._wheel -= 120
            self.tab.prev_page()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Right, Qt.Key_PageDown, Qt.Key_Space, Qt.Key_Down):
            self.tab.next_page()
        elif k in (Qt.Key_Left, Qt.Key_PageUp, Qt.Key_Backspace, Qt.Key_Up):
            self.tab.prev_page()
        elif k == Qt.Key_Home:
            self.tab.go_to(0)
        elif k == Qt.Key_End:
            self.tab.go_to(self.tab.page_count() - 1)
        else:
            super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        m = QMenu(self)
        m.addAction(_t("Копировать текст страницы"), self.tab.copy)
        m.addAction(_t("🔖 Добавить закладку"), self.tab.add_bookmark)
        m.addSeparator()
        m.addAction(_t("Оглавление"), lambda: self.tab.sidebar.setVisible(not self.tab.sidebar.isVisible()))
        m.exec(e.globalPos())


class BookTab(QWidget):
    modifiedChanged = Signal(bool)
    statusChanged = Signal()

    def __init__(self, main, path):
        super().__init__()
        self.main = main
        self.path = os.path.abspath(path)
        self.modified = False
        self.search_term = None
        self.hits = []
        self.hit_index = -1
        self.page = 0
        self.doc = None
        s = settings()
        self.font_size = s.value("book/font_size", 12, type=float)
        self.theme = s.value("book/theme", _t("Светлая"))
        self.font = s.value("book/font", _t("Как в книге"))
        self.spacing = s.value("book/spacing", _t("Как в книге"))
        self.margins = s.value("book/margins", _t("Обычные"))
        self.spread = s.value("book/spread", False, type=bool)
        self._layout_key = None
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self.relayout)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.toolbar = QToolBar()
        lay.addWidget(self.toolbar)
        self.splitter = QSplitter(Qt.Horizontal)
        lay.addWidget(self.splitter, 1)
        self.sidebar = QTabWidget()
        self.toc = QTreeWidget()
        self.toc.setHeaderHidden(True)
        self.toc.itemClicked.connect(self._toc_clicked)
        self.sidebar.addTab(self.toc, _t("Оглавление"))
        self.marks = QListWidget()
        self.marks.itemClicked.connect(self._mark_clicked)
        self.marks.setContextMenuPolicy(Qt.CustomContextMenu)
        self.marks.customContextMenuRequested.connect(self._mark_menu)
        self.sidebar.addTab(self.marks, _t("Закладки"))
        self.sidebar.setMinimumWidth(180)
        self.splitter.addWidget(self.sidebar)
        self.view = BookView(self)
        self.splitter.addWidget(self.view)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([230, 1000])
        self.sidebar.setVisible(s.value("book/sidebar", True, type=bool))

        bottom = QHBoxLayout()
        bottom.setContentsMargins(6, 2, 6, 2)
        b_prev = QToolButton()
        b_prev.setText("◀")
        b_prev.clicked.connect(self.prev_page)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setMinimum(0)
        self.slider.sliderReleased.connect(lambda: self.go_to(self.slider.value()))
        self.slider.valueChanged.connect(self._slider_moved)
        b_next = QToolButton()
        b_next.setText("▶")
        b_next.clicked.connect(self.next_page)
        self.pos_label = QLabel()
        self.chapter_label = QLabel()
        self.chapter_label.setStyleSheet(f"color:{theme.color('muted')}")
        bottom.addWidget(b_prev)
        bottom.addWidget(self.slider, 1)
        bottom.addWidget(b_next)
        bottom.addWidget(self.pos_label)
        lay.addLayout(bottom)
        lay.addWidget(self.chapter_label)
        self.chapter_label.setContentsMargins(10, 0, 10, 4)
        self._build_toolbar()
        REGISTRY.register("book", self.toolbar, self)
        self._open()
        self._load_marks()

    # ------------------------------------------------ интерфейс
    def _build_toolbar(self):
        tb = self.toolbar
        a = QAction(_t("☰ Оглавление"), self)
        a.setCheckable(True)
        a.setChecked(self.sidebar.isVisible())
        a.toggled.connect(self._toggle_sidebar)
        tb.addAction(a)
        tb.addSeparator()
        tb.addAction("A−", lambda: self.change_font(-1)).setToolTip(_t("Уменьшить шрифт (Ctrl+колесо)"))
        self.size_label = QLabel()
        tb.addWidget(self.size_label)
        tb.addAction("A+", lambda: self.change_font(1)).setToolTip(_t("Увеличить шрифт (Ctrl+колесо)"))
        for label, attr, options in ((_t("  Шрифт: "), "font", FONTS), (_t("  Интервал: "), "spacing", SPACING),
                                     (_t("  Поля: "), "margins", MARGINS), (_t("  Тема: "), "theme", THEMES)):
            tb.addWidget(QLabel(label))
            cb = QComboBox()
            cb.addItems(list(options))
            cb.setCurrentText(getattr(self, attr))
            cb.textActivated.connect(lambda v, attr=attr: self._set_option(attr, v))
            tb.addWidget(cb)
        a = QAction(_t("📖 Разворот"), self)
        a.setCheckable(True)
        a.setChecked(self.spread)
        a.toggled.connect(lambda on: self._set_option("spread", on))
        tb.addAction(a)
        tb.addSeparator()
        tb.addAction(_t("🔖 Закладка"), self.add_bookmark)
        tb.addSeparator()
        ed = tb.addAction(_t("✎ Редактировать книгу"), self.edit_book)
        ed.setToolTip(_t("Открыть книгу в редакторе (сохраняется в EPUB или FB2)"))
        tb.addAction(_t("Сохранить как PDF…"), self.save_as)

    def _toggle_sidebar(self, on):
        self.sidebar.setVisible(on)
        settings().setValue("book/sidebar", on)

    def _set_option(self, attr, value):
        loc = self._location()
        setattr(self, attr, value)
        settings().setValue(f"book/{attr}", value)
        if attr in ("font", "spacing"):
            self._open(keep=loc)
        else:
            self._layout_key = None
            self.relayout(keep=loc)

    # ------------------------------------------------ документ и раскладка
    def _css(self):
        rules = []
        fam = FONTS.get(self.font)
        if fam:
            rules.append(f"font-family: {fam} !important;")
        sp = SPACING.get(self.spacing)
        if sp:
            rules.append(f"line-height: {sp} !important;")
        return ("body, p, div, span, li, td, blockquote { " + " ".join(rules) + " }") if rules else ""

    def _open(self, keep=None):
        try:
            fitz.mupdf.fz_set_user_css(self._css())
        except Exception:
            pass
        old = self.doc
        try:
            self.doc = open_book_document(self.path)
        finally:
            try:
                fitz.mupdf.fz_set_user_css("")
            except Exception:
                pass
        if old is not None:
            old.close()
        if keep is None:
            keep = self._saved_location()
        self._layout_key = None
        self.relayout(keep=keep)

    @property
    def title(self):
        return os.path.basename(self.path)

    def page_count(self):
        return len(self.doc) if self.doc else 0

    def schedule_layout(self):
        self._layout_timer.start(120)

    def _page_area(self):
        m = MARGINS.get(self.margins, 48)
        w = max(200, self.view.width())
        h = max(200, self.view.height())
        cols = 2 if self.spread else 1
        pw = (w - m * (cols + 1)) / cols
        return pw, h - 2 * min(m, 40), m

    def relayout(self, keep=None):
        if self.doc is None:
            return
        if keep is None:
            keep = self._location()
        pw, ph, _ = self._page_area()
        key = (round(pw), round(ph), self.font_size)
        if self.doc.is_reflowable and key != self._layout_key:
            self.doc.layout(width=pw / PX, height=ph / PX, fontsize=self.font_size)
            self._layout_key = key
            self._build_toc()
            self.hits = []
            self.search_term = None
        self.slider.setMaximum(max(0, len(self.doc) - 1))
        self.size_label.setText(_t(f" {self.font_size:g} пт "))
        self.page = self._page_from_location(keep)
        self.render()

    def _location(self):
        """Позиция, не зависящая от раскладки: (глава, доля страниц главы)."""
        if self.doc is None or not len(self.doc):
            return (0, 0.0)
        if not self.doc.is_reflowable:
            return (0, self.page / max(1, len(self.doc)))
        ch, pno = self.doc.location_from_page_number(min(self.page, len(self.doc) - 1))
        return (ch, pno / max(1, self.doc.chapter_page_count(ch)))

    def _page_from_location(self, loc):
        ch, frac = loc
        n = len(self.doc)
        if not n:
            return 0
        if not self.doc.is_reflowable:
            return max(0, min(n - 1, round(frac * n)))
        ch = max(0, min(int(ch), self.doc.chapter_count - 1))
        cnt = self.doc.chapter_page_count(ch)
        pno = max(0, min(cnt - 1, int(round(frac * cnt))))
        return self.doc.page_number_from_location((ch, pno))

    def _saved_location(self):
        v = settings().value("book_pos/" + self.path.lower(), "")
        try:
            ch, frac = str(v).split(",")
            return (int(ch), float(frac))
        except ValueError:
            return (0, 0.0)

    def save_position(self):
        ch, frac = self._location()
        settings().setValue("book_pos/" + self.path.lower(), f"{ch},{frac:.5f}")

    def _render_page(self, i, box_w, box_h):
        page = self.doc[i]
        dpr = self.devicePixelRatioF()
        if self.doc.is_reflowable:
            scale = PX
        else:
            scale = min(box_w / page.rect.width, box_h / page.rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale * dpr, scale * dpr), alpha=False)
        tint = THEMES.get(self.theme, THEMES[_t("Светлая")])[1]
        if tint and self.doc.is_reflowable:
            pix.tint_with(*tint)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(dpr)
        return pm, scale

    def render(self):
        if self.doc is None or not len(self.doc):
            self.view.pixmaps = []
            self.view.update()
            return
        n = len(self.doc)
        self.page = max(0, min(self.page, n - 1))
        if self.spread and self.page % 2:
            self.page -= 1
        self.view.paper = QColor(THEMES.get(self.theme, THEMES[_t("Светлая")])[0])
        pw, ph, m = self._page_area()
        pages = [self.page] + ([self.page + 1] if self.spread and self.page + 1 < n else [])
        self.view.pixmaps = []
        self._scales = []
        for k, i in enumerate(pages):
            pm, scale = self._render_page(i, pw, ph)
            w, h = pm.width() / pm.devicePixelRatio(), pm.height() / pm.devicePixelRatio()
            x = m + k * (pw + m) + (pw - w) / 2
            y = (self.view.height() - h) / 2
            self.view.pixmaps.append((pm, QRectF(x, y, w, h)))
            self._scales.append(scale)
        self._update_highlights()
        self.view.update()
        self.slider.blockSignals(True)
        self.slider.setValue(self.page)
        self.slider.blockSignals(False)
        last = pages[-1] + 1
        self.pos_label.setText(_t(f"  Стр. {self.page + 1}{'–' + str(last) if last > self.page + 1 else ''} из {n}"
                               f"  ·  {round(100 * last / n)}%"))
        self.chapter_label.setText(self._chapter_title(self.page))
        self._sync_toc()
        self.save_position()
        self.statusChanged.emit()

    def _update_highlights(self):
        self.view.highlights = []
        shown = [self.page, self.page + 1] if self.spread else [self.page]
        for k, (pg, rect) in enumerate(self.hits):
            if pg in shown:
                idx = shown.index(pg)
                if idx < len(self._scales):
                    s = self._scales[idx]
                    self.view.highlights.append((idx, QRectF(rect.x0 * s, rect.y0 * s, rect.width * s, rect.height * s)))

    def _slider_moved(self, v):
        if self.slider.isSliderDown():
            self.pos_label.setText(_t(f"  → стр. {v + 1} из {self.page_count()}  "))

    def go_to(self, i):
        self.page = max(0, min(i, self.page_count() - 1))
        self.render()

    def next_page(self):
        step = 2 if self.spread else 1
        if self.page + step < self.page_count():
            self.go_to(self.page + step)

    def prev_page(self):
        self.go_to(self.page - (2 if self.spread else 1))

    def change_font(self, d):
        new = max(6.0, min(40.0, self.font_size + d))
        if new != self.font_size and self.doc.is_reflowable:
            loc = self._location()
            self.font_size = new
            settings().setValue("book/font_size", new)
            self.relayout(keep=loc)

    def zoom(self, d):
        if d == 0:
            loc = self._location()
            self.font_size = 12.0
            settings().setValue("book/font_size", 12.0)
            self.relayout(keep=loc)
        else:
            self.change_font(d)

    # ------------------------------------------------ оглавление и закладки
    def _build_toc(self):
        self.toc.clear()
        self._toc_items = []
        parents = {0: self.toc.invisibleRootItem()}
        for lvl, title, pno, *_ in self.doc.get_toc():
            parent = parents.get(lvl - 1, self.toc.invisibleRootItem())
            it = QTreeWidgetItem(parent, [title.strip() or "—"])
            it.setData(0, Qt.UserRole, max(0, pno - 1))
            parents[lvl] = it
            self._toc_items.append((max(0, pno - 1), it))
        self.toc.expandToDepth(0)

    def _chapter_title(self, page):
        best = ""
        for pno, it in getattr(self, "_toc_items", []):
            if pno <= page:
                best = it.text(0)
        return best

    def _sync_toc(self):
        cur = None
        for pno, it in getattr(self, "_toc_items", []):
            if pno <= self.page:
                cur = it
        if cur is not None:
            self.toc.setCurrentItem(cur)

    def _toc_clicked(self, it):
        self.go_to(it.data(0, Qt.UserRole))
        self.view.setFocus()

    def _marks_key(self):
        return "book_marks/" + self.path.lower()

    def _load_marks(self):
        self.marks.clear()
        for m in settings().value(self._marks_key(), [], type=list) or []:
            try:
                ch, frac, label = m.split("|", 2)
            except ValueError:
                continue
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, (int(ch), float(frac)))
            self.marks.addItem(it)

    def _save_marks(self):
        vals = []
        for k in range(self.marks.count()):
            it = self.marks.item(k)
            ch, frac = it.data(Qt.UserRole)
            vals.append(f"{ch}|{frac:.5f}|{it.text()}")
        settings().setValue(self._marks_key(), vals)

    def add_bookmark(self):
        text = " ".join(self.doc[self.page].get_text().split())[:50]
        label = _t(f"{self._chapter_title(self.page) or 'Стр. ' + str(self.page + 1)} — {text}…")
        label, ok = QInputDialog.getText(self, _t("Закладка"), _t("Название закладки:"), text=label)
        if not ok:
            return
        it = QListWidgetItem(label)
        it.setData(Qt.UserRole, self._location())
        self.marks.addItem(it)
        self._save_marks()
        self.sidebar.setVisible(True)
        self.sidebar.setCurrentWidget(self.marks)

    def _mark_clicked(self, it):
        self.page = self._page_from_location(it.data(Qt.UserRole))
        self.render()
        self.view.setFocus()

    def _mark_menu(self, pos):
        it = self.marks.itemAt(pos)
        if not it:
            return
        m = QMenu(self)
        m.addAction(_t("Переименовать"), lambda: self._rename_mark(it))
        m.addAction(_t("Удалить"), lambda: (self.marks.takeItem(self.marks.row(it)), self._save_marks()))
        m.exec(self.marks.mapToGlobal(pos))

    def _rename_mark(self, it):
        t, ok = QInputDialog.getText(self, _t("Закладка"), _t("Название:"), text=it.text())
        if ok and t:
            it.setText(t)
            self._save_marks()

    # ------------------------------------------------ поиск
    def find(self, text, case=False, whole=False, forward=True):
        if not text:
            return None
        if self.search_term != text:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                self.hits = []
                for i in range(len(self.doc)):
                    for r in self.doc[i].search_for(text):
                        self.hits.append((i, r))
            finally:
                QApplication.restoreOverrideCursor()
            self.search_term = text
            self.hit_index = -1
            if self.hits:  # начинаем с текущей страницы
                after = [k for k, (p, _) in enumerate(self.hits) if p >= self.page]
                self.hit_index = (after[0] - 1) if after and forward else (after[0] if after else len(self.hits))
        if not self.hits:
            self.render()
            return None
        self.hit_index = (self.hit_index + (1 if forward else -1)) % len(self.hits)
        pg = self.hits[self.hit_index][0]
        self.page = pg - (pg % 2 if self.spread else 0)
        self.render()
        return self.hit_index + 1, len(self.hits)

    def clear_search(self):
        self.hits = []
        self.view.highlights = []
        self.view.update()

    # ------------------------------------------------ общие действия вкладки
    def status_text(self):
        md = self.doc.metadata or {}
        info = " — ".join(x for x in (md.get("author"), md.get("title")) if x)
        return "   |   ".join(x for x in (info, _t(f"Шрифт {self.font_size:g} пт"), bookio.book_ext(self.path)[1:].upper()) if x)

    def plain_text(self):
        pages = [self.page] + ([self.page + 1] if self.spread and self.page + 1 < len(self.doc) else [])
        return "\n".join(self.doc[i].get_text() for i in pages)

    def selected_text(self):
        return ""

    def copy(self):
        QApplication.clipboard().setText(self.plain_text())
        self.main.status.showMessage(_t("Текст страницы скопирован"), 3000)

    def undo(self):
        pass

    redo = undo
    select_all = undo

    def can_undo(self):
        return False

    can_redo = can_undo

    def save(self):
        return True

    def save_as(self):
        base = os.path.splitext(self.path)[0]
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить книгу как PDF"), base + ".pdf", "PDF (*.pdf)")
        if not path:
            return False
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            self.export_pdf(path)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, APP_NAME, _t(f"Ошибка:\n{e}"))
            return False
        QApplication.restoreOverrideCursor()
        if QMessageBox.question(self, APP_NAME, _t(f"PDF сохранён:\n{path}\n\nОткрыть его?")) == QMessageBox.Yes:
            self.main.open_path(path)
        return False  # сама книга не изменилась

    def export_pdf(self, path):
        d = open_book_document(self.path)
        if d.is_reflowable:
            d.layout(width=595 - 72, height=842 - 72, fontsize=self.font_size)
        pdf = fitz.open("pdf", d.convert_to_pdf())
        pdf.set_metadata({k: v for k, v in (d.metadata or {}).items() if k in ("title", "author", "subject") and v})
        toc = d.get_toc()
        if toc:
            try:
                pdf.set_toc([t[:3] for t in toc])
            except Exception:
                pass
        pdf.save(path, garbage=3, deflate=True)
        pdf.close()
        d.close()

    def print_doc(self):
        from PySide6.QtPrintSupport import QPrinter, QPrintDialog
        printer = QPrinter(QPrinter.HighResolution)
        printer.setDocName(self.title)
        dlg = QPrintDialog(printer, self)
        n = len(self.doc)
        dlg.setMinMax(1, n)
        if dlg.exec() != QDialog.Accepted:
            return
        if printer.printRange() == QPrinter.PageRange:
            pages = list(range(max(printer.fromPage(), 1) - 1, min(printer.toPage(), n)))
        else:
            pages = list(range(n))
        painter = QPainter()
        if not painter.begin(printer):
            return
        prog = QProgressDialog(_t("Печать…"), _t("Отмена"), 0, len(pages), self)
        prog.setWindowModality(Qt.WindowModal)
        try:
            for k, i in enumerate(pages):
                if prog.wasCanceled():
                    printer.abort()
                    break
                prog.setValue(k)
                if k:
                    printer.newPage()
                pix = self.doc[i].get_pixmap(dpi=200, alpha=False)
                img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
                area = painter.viewport()
                s = min(area.width() / img.width(), area.height() / img.height())
                w, h = img.width() * s, img.height() * s
                painter.drawImage(QRectF((area.width() - w) / 2, (area.height() - h) / 2, w, h), img)
        finally:
            painter.end()
            prog.setValue(len(pages))

    def refresh_theme(self):
        self.chapter_label.setStyleSheet(f"color:{theme.color('muted')}")

    def edit_book(self):
        self.main.edit_book(self.path)

    def close_document(self):
        self.save_position()
        if self.doc is not None:
            self.doc.close()
            self.doc = None
