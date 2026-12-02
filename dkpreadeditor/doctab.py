# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Вкладка одного документа: боковая панель + холст."""
import os

from PySide6.QtCore import Qt, QSize, QTimer, Signal, QPoint
from PySide6.QtGui import QImage, QPixmap, QIcon, QColor
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QTabWidget, QListWidget, QListWidgetItem,
    QTreeWidget, QTreeWidgetItem, QScrollArea, QLabel, QPushButton, QMenu, QMessageBox,
    QFileDialog, QAbstractItemView, QApplication, QFrame)

from .canvas import PageCanvas, MARGIN, GAP, ANNOT_NAMES, SKIP_ANNOTS
from .utils import APP_NAME, settings
from . import theme
from .i18n import _t
from . import officeio
from .core import safefile
from .pdfengine import fitz  # единственная точка импорта PyMuPDF (ADR-0007)

THUMB_W = 110
MAX_UNDO = 25


class _Scroll(QScrollArea):
    resized = Signal()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit()


class DocumentTab(QWidget):
    tab_kind = "pdf"  # core/tabs.py
    pageChanged = Signal(int)
    modifiedChanged = Signal(bool)
    zoomChanged = Signal(float)

    def __init__(self, main, doc, path, password=None):
        super().__init__()
        self.main = main
        self.doc = doc
        self.path = path
        self.password = password
        self.modified = False
        self.undo_stack = []
        self.redo_stack = []
        self.current_page = 0
        self.fit_mode = "width"
        self.search_results = []
        self.search_index = -1
        self.search_term = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.splitter = QSplitter(Qt.Horizontal)
        lay.addWidget(self.splitter)

        # ---------- боковая панель
        self.sidebar = QTabWidget()
        self.sidebar.setTabPosition(QTabWidget.West)
        self.sidebar.setMinimumWidth(170)
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListWidget.IconMode)
        self.thumbs.setFlow(QListWidget.TopToBottom)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListWidget.Static)
        self.thumbs.setResizeMode(QListWidget.Adjust)
        self.thumbs.setIconSize(QSize(THUMB_W, int(THUMB_W * 1.42)))
        self.thumbs.setSpacing(6)
        self.thumbs.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.thumbs.itemClicked.connect(lambda it: self.go_to_page(self.thumbs.row(it)))
        self.thumbs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.thumbs.customContextMenuRequested.connect(self._thumb_menu)
        self.sidebar.addTab(self.thumbs, _t("Страницы"))

        self.toc = QTreeWidget()
        self.toc.setHeaderHidden(True)
        self.toc.itemClicked.connect(self._toc_clicked)
        self.sidebar.addTab(self.toc, _t("Закладки"))

        self.annots = QTreeWidget()
        self.annots.setHeaderHidden(True)
        self.annots.itemClicked.connect(self._annot_clicked)
        self.annots.itemDoubleClicked.connect(self._annot_double)
        self.sidebar.addTab(self.annots, _t("Комментарии"))

        att = QWidget()
        al = QVBoxLayout(att)
        al.setContentsMargins(2, 2, 2, 2)
        self.attachments = QListWidget()
        self.attachments.itemDoubleClicked.connect(self._save_attachment)
        al.addWidget(self.attachments)
        row = QHBoxLayout()
        b_add = QPushButton(_t("Добавить…"))
        b_add.clicked.connect(self._add_attachment)
        b_save = QPushButton(_t("Сохранить…"))
        b_save.clicked.connect(lambda: self._save_attachment(self.attachments.currentItem()))
        row.addWidget(b_add)
        row.addWidget(b_save)
        al.addLayout(row)
        self.sidebar.addTab(att, _t("Вложения"))

        sig = QWidget()
        sl = QVBoxLayout(sig)
        sl.setContentsMargins(2, 2, 2, 2)
        self.sig_list = QListWidget()
        self.sig_list.itemClicked.connect(self._sig_clicked)
        sl.addWidget(self.sig_list)
        vb = QPushButton(_t("Проверить подписи"))
        vb.clicked.connect(lambda: self.main.pdf.verify_signatures())
        sl.addWidget(vb)
        self.sidebar.addTab(sig, _t("Подписи"))

        self.splitter.addWidget(self.sidebar)

        # ---------- область просмотра
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.banner = QLabel()
        self.banner.setStyleSheet(theme.banner_style())
        self.banner.setTextFormat(Qt.RichText)
        self.banner.linkActivated.connect(self._banner_link)
        self.banner.hide()
        rl.addWidget(self.banner)
        self.scroll = _Scroll()
        self.scroll.setWidgetResizable(False)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.scroll.setStyleSheet(f"QScrollArea{{background:{theme.color('pdf_bg')}}}")
        self.canvas = PageCanvas(self)
        self.scroll.setWidget(self.canvas)
        self.scroll.resized.connect(self._on_resize)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.canvas.zoomRequested.connect(self._zoom_at)
        rl.addWidget(self.scroll)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([200, 1000])

        self._thumb_queue = []
        self._thumb_timer = QTimer(self)
        self._thumb_timer.timeout.connect(self._render_thumbs_batch)
        self._annot_timer = QTimer(self)
        self._annot_timer.setSingleShot(True)
        self._annot_timer.timeout.connect(self.refresh_panels)

        self.canvas.reload_pages()
        self.build_thumbnails()
        self.refresh_panels()
        self.build_toc()

    # ------------------------------------------------------------ служебное
    @property
    def title(self):
        name = os.path.basename(self.path) if self.path else _t("Без имени.pdf")
        return ("*" if self.modified else "") + name

    def viewport_width(self):
        return self.scroll.viewport().width() if hasattr(self, "scroll") else 800

    def scroll_values(self):
        return self.scroll.horizontalScrollBar().value(), self.scroll.verticalScrollBar().value()

    def set_scroll_values(self, h, v):
        self.scroll.horizontalScrollBar().setValue(int(h))
        self.scroll.verticalScrollBar().setValue(int(v))

    def set_modified(self, m):
        if self.modified != m:
            self.modified = m
            self.modifiedChanged.emit(m)

    def has_signatures(self):
        try:
            return self.doc.get_sigflags() > 0 and any(
                True for _ in self._signature_fields() if _[2])
        except Exception:
            return False

    def _signature_fields(self):
        out = []
        for i in range(len(self.doc)):
            for w in self.doc.load_page(i).widgets(types=[fitz.PDF_WIDGET_TYPE_SIGNATURE]):
                signed = self.doc.xref_get_key(w.xref, "V")[0] != "null"
                out.append((w.field_name, i, signed, fitz.Rect(w.rect)))
        return out

    # ------------------------------------------------------------ масштаб
    def set_zoom(self, z, anchor=None, keep_fit=False):
        z = max(0.08, min(z, 8.0))
        if not keep_fit:
            self.fit_mode = None
        vp = self.scroll.viewport()
        h, v = self.scroll_values()
        if anchor is None:
            anchor_vp = vp.rect().center()
            anchor = QPoint(h + anchor_vp.x(), v + anchor_vp.y())
        else:
            anchor_vp = QPoint(anchor.x() - h, anchor.y() - v)
        c = self.canvas
        i = c.nearest_page(anchor) if c.rects else -1
        if i >= 0:
            r = c.rects[i]
            rx = (anchor.x() - r.x()) / max(r.width(), 1)
            ry = (anchor.y() - r.y()) / max(r.height(), 1)
        c.zoom = z
        c.invalidate()
        c.relayout()
        if i >= 0:
            r = c.rects[i]
            self.set_scroll_values(r.x() + rx * r.width() - anchor_vp.x(),
                                   r.y() + ry * r.height() - anchor_vp.y())
        self.zoomChanged.emit(z)

    def _zoom_at(self, factor, pos):
        self.set_zoom(self.canvas.zoom * factor, pos)

    def _avail(self):
        vp = self.scroll.viewport()
        sb = self.scroll.verticalScrollBar()
        w = vp.width() - (0 if sb.isVisible() else sb.sizeHint().width())
        return w - 2 * MARGIN - 4, vp.height() - 2 * MARGIN

    def fit_width(self):
        if not self.canvas.sizes:
            return
        aw, _ = self._avail()
        cols = self.canvas.columns
        widest = max(sum(self.canvas.sizes[j][0] for j in range(i, min(i + cols, len(self.canvas.sizes))))
                     + GAP * (cols - 1)
                     for i in range(0, len(self.canvas.sizes), cols))
        self.set_zoom(aw / widest, keep_fit=True)
        self.fit_mode = "width"

    def fit_page(self):
        if not self.canvas.sizes:
            return
        aw, ah = self._avail()
        cols = self.canvas.columns
        start = self.current_page - self.current_page % cols
        pages = range(start, min(start + cols, len(self.canvas.sizes)))
        w = sum(self.canvas.sizes[j][0] for j in pages) + GAP * (len(pages) - 1)
        h = max(self.canvas.sizes[j][1] for j in pages)
        self.set_zoom(min(aw / w, ah / h), keep_fit=True)
        self.fit_mode = "page"
        self.go_to_page(self.current_page)

    def _on_resize(self):
        if self.fit_mode == "width":
            self.fit_width()
        elif self.fit_mode == "page":
            self.fit_page()
        else:
            self.canvas.relayout()

    # ------------------------------------------------------------ навигация
    def _on_scroll(self, v):
        c = self.canvas
        if not c.rects:
            return
        y = v + self.scroll.viewport().height() / 3
        cur = self.current_page
        for i, r in enumerate(c.rects):
            if r.top() - GAP <= y <= r.bottom() + GAP:
                cur = i
                break
        if v <= 0:
            cur = 0
        if cur != self.current_page:
            self.current_page = cur
            self.pageChanged.emit(cur)
            it = self.thumbs.item(cur)
            if it and not it.isSelected():
                self.thumbs.blockSignals(True)
                self.thumbs.setCurrentRow(cur)
                self.thumbs.blockSignals(False)

    def go_to_page(self, i, to=None, keep_offset=False):
        c = self.canvas
        if not c.rects:
            return
        i = max(0, min(i, len(c.rects) - 1))
        r = c.rects[i]
        y = r.top() - 8
        if to is not None:
            try:
                p = fitz.Point(to) * c.rot[i]
                y = r.top() + p.y * c.zoom - 20
            except Exception:
                pass
        self.scroll.verticalScrollBar().setValue(int(y))
        if r.width() > self.scroll.viewport().width():
            self.scroll.horizontalScrollBar().setValue(int(r.x() - 8))
        if self.current_page != i:
            self.current_page = i
            self.pageChanged.emit(i)
        self.thumbs.blockSignals(True)
        self.thumbs.setCurrentRow(i)
        self.thumbs.blockSignals(False)

    def scroll_to_rect(self, i, frect):
        wr = self.canvas.f2w(i, frect)
        vp = self.scroll.viewport()
        h, v = self.scroll_values()
        if not (v < wr.top() and wr.bottom() < v + vp.height()):
            self.scroll.verticalScrollBar().setValue(int(wr.center().y() - vp.height() / 2))
        if not (h < wr.left() and wr.right() < h + vp.width()):
            self.scroll.horizontalScrollBar().setValue(int(wr.center().x() - vp.width() / 2))

    # ------------------------------------------------------------ миниатюры
    def build_thumbnails(self):
        self.thumbs.clear()
        ph = QPixmap(THUMB_W, int(THUMB_W * 1.3))
        ph.fill(QColor("#e8e8e8"))
        icon = QIcon(ph)
        for i in range(len(self.doc)):
            it = QListWidgetItem(icon, str(i + 1))
            it.setTextAlignment(Qt.AlignHCenter)
            self.thumbs.addItem(it)
        self._thumb_queue = list(range(len(self.doc)))
        self._thumb_timer.start(0)

    def _render_thumb(self, i):
        page = self.doc.load_page(i)
        s = THUMB_W / max(page.rect.width, 1)
        if page.rect.height * s > THUMB_W * 1.42:
            s = THUMB_W * 1.42 / page.rect.height
        pix = page.get_pixmap(matrix=fitz.Matrix(s, s), alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        it = self.thumbs.item(i)
        if it:
            it.setIcon(QIcon(QPixmap.fromImage(img)))

    def _render_thumbs_batch(self):
        if self.doc.is_closed:  # вкладку закрыли, пока миниатюры ещё рисовались (KL-005)
            self._thumb_queue = []
            self._thumb_timer.stop()
            return
        for _ in range(4):
            if not self._thumb_queue:
                self._thumb_timer.stop()
                return
            i = self._thumb_queue.pop(0)
            if i < len(self.doc):
                try:
                    self._render_thumb(i)
                except Exception:
                    pass

    def update_thumbs(self, pages):
        for i in pages:
            if i not in self._thumb_queue:
                self._thumb_queue.append(i)
        self._thumb_timer.start(30)

    def selected_pages(self):
        rows = sorted({self.thumbs.row(it) for it in self.thumbs.selectedItems()})
        return rows or [self.current_page]

    def _thumb_menu(self, pos):
        it = self.thumbs.itemAt(pos)
        if it and not it.isSelected():
            self.thumbs.setCurrentItem(it)
        pages = self.selected_pages()
        m = QMenu(self)
        n = len(pages)
        m.addAction(_t(f"Повернуть по часовой ({n})"), lambda: self.rotate_pages(pages, 90))
        m.addAction(_t(f"Повернуть против часовой ({n})"), lambda: self.rotate_pages(pages, -90))
        m.addSeparator()
        m.addAction(_t("Переместить вверх"), lambda: self.move_page(pages[0], -1)).setEnabled(n == 1)
        m.addAction(_t("Переместить вниз"), lambda: self.move_page(pages[0], 1)).setEnabled(n == 1)
        m.addSeparator()
        m.addAction(_t("Вставить пустую страницу после"), lambda: self.insert_blank(pages[-1]))
        m.addAction(_t("Вставить страницы из файла…"), lambda: self.main.pdf.insert_from_file(pages[-1]))
        m.addAction(_t(f"Извлечь страницы ({n})…"), lambda: self.main.pdf.extract_pages(pages))
        m.addSeparator()
        m.addAction(_t(f"Удалить страницы ({n})"), lambda: self.delete_pages(pages))
        m.exec(self.thumbs.mapToGlobal(pos))

    # ------------------------------------------------------------ панели
    def build_toc(self):
        self.toc.clear()
        try:
            toc = self.doc.get_toc(simple=False)
        except Exception:
            toc = []
        parents = {0: self.toc.invisibleRootItem()}
        for entry in toc:
            lvl, title, page = entry[0], entry[1], entry[2]
            dest = entry[3] if len(entry) > 3 else {}
            it = QTreeWidgetItem([title])
            it.setData(0, Qt.UserRole, (page - 1, dest.get("to") if isinstance(dest, dict) else None))
            parent = parents.get(lvl - 1, self.toc.invisibleRootItem())
            parent.addChild(it)
            parents[lvl] = it
        if not toc:
            it = QTreeWidgetItem([_t("(нет закладок)")])
            it.setFlags(Qt.NoItemFlags)
            self.toc.addTopLevelItem(it)
        elif len(toc) < 60:
            self.toc.expandAll()

    def _toc_clicked(self, it):
        data = it.data(0, Qt.UserRole)
        if data and data[0] >= 0:
            to = data[1]
            self.go_to_page(data[0], to)

    def refresh_panels(self):
        if self.doc.is_closed:
            return
        # комментарии
        self.annots.clear()
        total = 0
        for i in range(len(self.doc)):
            page = self.doc.load_page(i)
            items = []
            for a in page.annots():
                if a.type[0] in SKIP_ANNOTS:
                    continue
                info = a.info
                name = ANNOT_NAMES.get(a.type[0], a.type[1])
                text = (info.get("content") or "").replace("\n", " ")
                if a.type[0] == fitz.PDF_ANNOT_FREE_TEXT and not text:
                    try:
                        text = page.get_textbox(a.rect).replace("\n", " ")
                    except Exception:
                        pass
                label = f"{name} — {info.get('title') or '?'}"
                if text:
                    label += f": {text[:60]}"
                ch = QTreeWidgetItem([label])
                ch.setToolTip(0, text)
                ch.setData(0, Qt.UserRole, (i, a.xref))
                items.append(ch)
            if items:
                top = QTreeWidgetItem([_t(f"Страница {i + 1} ({len(items)})")])
                top.addChildren(items)
                self.annots.addTopLevelItem(top)
                top.setExpanded(True)
                total += len(items)
        self.sidebar.setTabText(2, _t(f"Комментарии ({total})") if total else _t("Комментарии"))
        # вложения
        self.attachments.clear()
        try:
            for name in self.doc.embfile_names():
                self.attachments.addItem(name)
        except Exception:
            pass
        # подписи
        self.sig_list.clear()
        fields = []
        try:
            fields = self._signature_fields()
        except Exception:
            pass
        signed = 0
        for name, i, is_signed, rect in fields:
            signed += is_signed
            it = QListWidgetItem(("✅ " if is_signed else "⬜ ") + _t(f"{name} (стр. {i + 1})")
                                 + ("" if is_signed else _t(" — не подписано")))
            it.setData(Qt.UserRole, (i, rect))
            self.sig_list.addItem(it)
        # баннер
        msgs = []
        if signed:
            msgs.append(_t(f"🖊 Документ подписан ({signed}). <a href='verify'>Проверить подписи</a>"))
        elif fields:
            msgs.append(_t("✍ В документе есть поля для подписи — щёлкните по полю, чтобы подписать."))
        if self.doc.is_form_pdf and len(fields) < (self.doc.is_form_pdf or 0):
            msgs.append(_t("📝 Документ содержит заполняемые поля. <a href='fields'>Подсветка полей</a>"))
        if self.doc.metadata and self.doc.metadata.get("encryption"):
            msgs.append(_t("🔒 Документ защищён"))
        self.banner.setText("&nbsp;&nbsp;&nbsp;".join(msgs))
        self.banner.setVisible(bool(msgs))

    def schedule_panels(self):
        self._annot_timer.start(300)

    def save(self):
        return self.main.pdf.save_tab(self)

    def save_as(self):
        return self.main.pdf.save_tab_as(self)

    def close_document(self):
        """Остановить отложенные задачи и закрыть PDF.

        Раньше окно закрывало только self.doc, а таймеры миниатюр и панелей срабатывали
        уже по закрытому документу (ValueError в цикле событий, KL-005).
        """
        self._thumb_timer.stop()
        self._annot_timer.stop()
        self._thumb_queue = []
        try:
            self.doc.close()
        except Exception:
            pass

    def _banner_link(self, link):
        if link == "verify":
            self.main.pdf.verify_signatures()
        elif link == "fields":
            self.main.act_fields.toggle()

    def _annot_clicked(self, it):
        data = it.data(0, Qt.UserRole)
        if not data:
            return
        i, xref = data
        r = self.canvas.annot_at_xref(i, xref)
        if r is None:
            return
        self.scroll_to_rect(i, r)
        page = self.doc.load_page(i)
        a = page.load_annot(xref)
        self.canvas.sel_annot = (i, xref, self.canvas.f2w(i, r), a.type[0] if a else 0)
        self.canvas.update()

    def _annot_double(self, it):
        data = it.data(0, Qt.UserRole)
        if data:
            self.main.pdf.annotation_properties(self, data[0], data[1])

    def _sig_clicked(self, it):
        data = it.data(Qt.UserRole)
        if data:
            self.scroll_to_rect(data[0], data[1])

    def _save_attachment(self, it):
        if not it:
            return
        name = it.text()
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить вложение"), name)
        if path:
            officeio._atomic_bytes(path, self.doc.embfile_get(name))

    def _add_attachment(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Вложить файл"))
        if not path:
            return
        self.begin_edit()
        with open(path, "rb") as f:
            self.doc.embfile_add(os.path.basename(path), f.read(), filename=os.path.basename(path))
        self.end_edit([])

    # ------------------------------------------------------------ правки / отмена
    def begin_edit(self):
        if not getattr(self, "_signed_warned", False) and self.has_signatures():
            self._signed_warned = True
            QMessageBox.information(
                self, APP_NAME, _t("Документ подписан цифровой подписью. Изменения будут сохранены "
                "отдельной ревизией: подписанная версия останется неизменной, но при проверке "
                "будет видно, что после подписания документ изменялся."))
        self.undo_stack.append(self.snapshot())
        if len(self.undo_stack) > MAX_UNDO:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.main.update_actions()

    def snapshot(self) -> bytes:
        """Байты текущего состояния PDF.

        tobytes() по умолчанию пишет без шифрования и при этом СНИМАЕТ шифрование с открытого
        документа (MuPDF), из-за чего следующее сохранение молча удаляло пароль (KL-006).
        """
        return self.doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP)

    def open_snapshot(self, data: bytes):
        """Отдельный экземпляр документа из snapshot(); зашифрованный — с тем же паролем."""
        doc = fitz.open("pdf", data)
        if doc.needs_pass and self.password:
            doc.authenticate(self.password)
        return doc

    def end_edit(self, pages):
        self.canvas.invalidate(pages)
        self.update_thumbs(pages)
        self.schedule_panels()
        self.set_modified(True)
        self.main.update_actions()

    def _restore(self, data):
        old = self.doc
        self.doc = self.open_snapshot(data)
        try:
            old.close()
        except Exception:
            pass
        self.canvas.sel_annot = None
        self.canvas.clear_selection()
        self.structure_changed(snapshot_taken=True)

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self.snapshot())
            self._restore(self.undo_stack.pop())

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self.snapshot())
            self._restore(self.redo_stack.pop())

    def structure_changed(self, snapshot_taken=True):
        cur = self.current_page
        self.canvas.reload_pages()
        if self.fit_mode:
            self._on_resize()
        self.build_thumbnails()
        self.build_toc()
        self.refresh_panels()
        self.set_modified(True)
        self.go_to_page(min(cur, len(self.doc) - 1))
        self.main.update_page_info()
        self.main.update_actions()

    # ------------------------------------------------------------ страницы
    def rotate_pages(self, pages, deg):
        self.begin_edit()
        for i in pages:
            p = self.doc.load_page(i)
            p.set_rotation((p.rotation + deg) % 360)
        self.structure_changed()

    def delete_pages(self, pages):
        if len(pages) >= len(self.doc):
            QMessageBox.warning(self, APP_NAME, _t("Нельзя удалить все страницы документа."))
            return
        if QMessageBox.question(self, APP_NAME, _t(f"Удалить страниц: {len(pages)}?")) != QMessageBox.Yes:
            return
        self.begin_edit()
        self.doc.delete_pages(sorted(pages))
        self.structure_changed()

    def insert_blank(self, after):
        self.begin_edit()
        r = self.doc.load_page(after).rect
        self.doc.new_page(after + 1, width=r.width, height=r.height)
        self.structure_changed()
        self.go_to_page(after + 1)

    def insert_pdf(self, after, src):
        self.begin_edit()
        self.doc.insert_pdf(src, start_at=after + 1)
        self.structure_changed()
        self.go_to_page(after + 1)

    def move_page(self, i, delta):
        n = len(self.doc)
        j = i + delta
        if j < 0 or j >= n:
            return
        self.begin_edit()
        if delta < 0:
            self.doc.move_page(i, j)
        else:
            self.doc.move_page(i, j + 1 if j + 1 < n else -1)
        self.structure_changed()
        self.go_to_page(j)
        self.thumbs.setCurrentRow(j)

    # ------------------------------------------------------------ поиск
    def search(self, term, case=False, whole=False):
        self.search_term = term
        self.search_results = []
        hits = {}
        if term:
            for i in range(len(self.doc)):
                page = self.doc.load_page(i)
                rects = page.search_for(term)
                if case or whole:
                    words = page.get_text("words")
                    keep = []
                    for r in rects:
                        txt = page.get_textbox(r + (-1, -1, 1, 1)).strip()
                        if case and term not in txt:
                            continue
                        if whole:
                            ok = any(w[4].strip(".,;:!?()«»\"'") == term or
                                     (not case and w[4].strip(".,;:!?()«»\"'").lower() == term.lower())
                                     for w in words if fitz.Rect(w[:4]).intersects(r))
                            if not ok:
                                continue
                        keep.append(r)
                    rects = keep
                if rects:
                    hits[i] = rects
                    self.search_results.extend((i, r) for r in rects)
                if i % 20 == 0:
                    QApplication.processEvents()
        self.canvas.search_hits = hits
        self.search_index = -1
        self.canvas.current_hit = None
        self.canvas.update()
        return len(self.search_results)

    def search_step(self, forward=True):
        if not self.search_results:
            return None
        n = len(self.search_results)
        if self.search_index < 0:
            # начинаем с текущей страницы
            idx = next((k for k, (i, _) in enumerate(self.search_results) if i >= self.current_page), 0)
            self.search_index = idx if forward else (idx - 1) % n
        else:
            self.search_index = (self.search_index + (1 if forward else -1)) % n
        i, r = self.search_results[self.search_index]
        self.canvas.current_hit = (i, r)
        self.scroll_to_rect(i, r)
        self.canvas.update()
        return self.search_index + 1, n

    def clear_search(self):
        self.search_results = []
        self.canvas.search_hits = {}
        self.canvas.current_hit = None
        self.canvas.update()

    # ------------------------------------------------------------ сохранение
    def refresh_theme(self):
        self.banner.setStyleSheet(theme.banner_style())
        self.scroll.setStyleSheet(f"QScrollArea{{background:{theme.color('pdf_bg')}}}")
        self.canvas.update()

    def save_to(self, target):
        target = os.path.abspath(target)
        same = bool(self.doc.name) and os.path.exists(target) and \
            os.path.normcase(os.path.abspath(self.doc.name)) == os.path.normcase(target)
        if same and self.doc.can_save_incrementally():
            safefile.check_target(target)  # не писать по символической ссылке (QA-001-001)
            self.doc.save(target, incremental=True, encryption=fitz.PDF_ENCRYPT_KEEP)
        else:
            # безопасная атомарная запись (core.safefile, QA-001-001): сбой записи не трогает оригинал,
            # временный файл — в собственном каталоге со случайным именем; документ закрывается только
            # перед заменой (Windows не заменяет открытые файлы)
            closed = []
            try:
                safefile.write_atomic(
                    target, lambda tmp: self.doc.save(tmp, garbage=3, deflate=True,
                                                      encryption=fitz.PDF_ENCRYPT_KEEP),
                    before_replace=lambda: (self.doc.close(), closed.append(True)))
            except Exception:
                if closed and self.path:
                    self.reopen(self.path)  # замена не удалась после закрытия — вернуть прежний файл
                raise
            self.reopen(target)
        self.path = target
        self.set_modified(False)

    def reopen(self, path):
        doc = fitz.open(path)
        if doc.needs_pass and self.password:
            doc.authenticate(self.password)
        self.doc = doc
        self.canvas.sel_annot = None
        self.canvas.reload_pages()
        self.refresh_panels()
        self.update_thumbs(range(len(doc)))
