# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.07). Файлы PDF: открытие (в том числе через конвертацию XPS, изображений и
др.), сохранение, защищённая и уменьшенная копии, свойства, печать.

Методы — часть :class:`PdfStudio`; ``self.win`` — главное окно (оболочка), ``self.cur`` — текущая
PDF-вкладка."""
import os

from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QImage, QPainter, QTransform
from PySide6.QtPrintSupport import QAbstractPrintDialog, QPrintDialog, QPrinter
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QLineEdit, QMessageBox, QProgressDialog

from ... import officeio
from ...canvas import Tool
from ...dialogs import PropertiesDialog, ProtectDialog
from ...doctab import DocumentTab
from ...i18n import _t
from ...pdfengine import fitz
from ...utils import APP_NAME, settings


class PdfFiles:
    def open_view(self, path):
        """PDF и всё, что открывает MuPDF (XPS, изображения, SVG…); нераспознанный текст — в редактор."""
        try:
            doc = fitz.open(path)
        except Exception as e:
            if officeio.looks_like_text(path):
                return self.win.open_text(path)
            QMessageBox.critical(self.win, APP_NAME, _t(f"Не удалось открыть файл:\n{e}"))
            return None
        if not doc.is_pdf:
            # изображения, XPS, EPUB и т.п. — конвертируем в PDF
            try:
                data = doc.convert_to_pdf()
                doc.close()
                doc = fitz.open("pdf", data)
                path_for_tab = None
            except Exception as e:
                QMessageBox.critical(self.win, APP_NAME, _t(f"Формат не поддерживается:\n{e}"))
                return None
        else:
            path_for_tab = path
        password = None
        # needs_pass в PyMuPDF ≥ 1.2x остаётся истинным и после успешного authenticate(),
        # поэтому цикл завершается явно (KL-004, исправлено в Phase 0)
        while doc.needs_pass:
            pw, ok = QInputDialog.getText(self.win, _t("Защищённый документ"),
                                          _t(f"«{os.path.basename(path)}» защищён паролем.\nВведите пароль:"),
                                          QLineEdit.Password)
            if not ok:
                doc.close()
                return None
            if doc.authenticate(pw):
                password = pw
                break
            QMessageBox.warning(self.win, APP_NAME, _t("Неверный пароль."))
        return self.add_tab(doc, path_for_tab, password)

    def add_tab(self, doc, path, password=None):
        tab = DocumentTab(self.win, doc, path, password)
        self.win.init_project(tab)
        tab.pageChanged.connect(lambda _: self.win.update_page_info())
        tab.zoomChanged.connect(self.win._zoom_changed)
        tab.modifiedChanged.connect(lambda _, t=tab: self.win.refresh_tab_title(t))
        tab.canvas.statusMessage.connect(lambda m: self.win.status.showMessage(m, 5000))
        tab.canvas.toolFinished.connect(lambda: self.win.set_tool(Tool.HAND))
        idx = self.win.tabs.addTab(tab, tab.title)
        self.win.tabs.setTabToolTip(idx, path or "")
        self.win.tabs.setCurrentIndex(idx)
        self.win.stack.setCurrentIndex(1)
        tab.canvas.show_fields = self.win.act_fields.isChecked()
        QApplication.processEvents()
        s = settings()
        mode = s.value("default_zoom", "width")
        if mode in ("page", _t("Страница целиком")):
            tab.fit_page()
        elif mode in ("100", "100%"):
            tab.set_zoom(1.0)
        else:
            tab.fit_width()
        if path:
            self.win.add_recent(path)
            s.setValue("last_dir", os.path.dirname(path))
            if s.value("restore_page", True, type=bool):
                last = s.value("last_page/" + path.lower(), 0, type=int)
                if 0 < last < len(doc):
                    QTimer.singleShot(50, lambda: tab.go_to_page(last))
        self.win.update_page_info()
        self.win.update_actions()
        return tab

    def save_tab(self, t):
        if not t:
            return False
        if not t.path:
            return self.save_tab_as(t)
        return self._save_to(t, t.path)

    def save_tab_as(self, t):
        if not t:
            return False
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Сохранить как"), t.path or _t("Документ.pdf"), "PDF (*.pdf)")
        if not path:
            return False
        return self._save_to(t, path)

    def _save_to(self, t, path):
        incremental = (t.doc.name and os.path.normcase(os.path.abspath(t.doc.name)) ==
                       os.path.normcase(os.path.abspath(path)) and t.doc.can_save_incrementally())
        if t.has_signatures() and not incremental:
            if QMessageBox.warning(
                    self.win, APP_NAME, _t("Документ содержит цифровые подписи. Полная перезапись файла "
                    "сделает их недействительными.\nПродолжить?"),
                    QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
                return False
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            t.save_to(path)
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка сохранения:\n{e}"))
            return False
        finally:
            QApplication.restoreOverrideCursor()
        self.win.refresh_tab_title(t)
        self.win.add_recent(path)
        self.win.status.showMessage(_t(f"Сохранено: {path}"), 5000)
        if not getattr(t, "history_dir", None):
            self.win.init_project(t)
        self.win.record_history(t, "save")
        return True

    def save_protected(self):
        t = self.cur
        if not t:
            return
        d = ProtectDialog(self.win)
        if not d.exec():
            return
        base = os.path.splitext(t.path or _t("Документ.pdf"))[0]
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Сохранить защищённую копию"),
                                              base + _t("_защищён.pdf"), "PDF (*.pdf)")
        if not path:
            return
        try:
            # копия пишется из отдельного экземпляра: сохранение открытого документа с новым
            # шифрованием меняло его состояние, и следующее «Сохранить» шифровало оригинал (KL-007)
            copy = t.open_snapshot(t.snapshot())
            try:
                officeio.save_pdf_atomic(copy, path, garbage=3, deflate=True, encryption=fitz.PDF_ENCRYPT_AES_256,
                          user_pw=d.user.text(), owner_pw=d.owner.text() or d.user.text() + "_owner",
                          permissions=d.permissions())
            finally:
                copy.close()
            QMessageBox.information(self.win, APP_NAME, _t(f"Защищённая копия сохранена:\n{path}"))
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка:\n{e}"))

    def save_optimized(self):
        t = self.cur
        if not t:
            return
        base = os.path.splitext(t.path or _t("Документ.pdf"))[0]
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Сохранить уменьшенный PDF"), base + _t("_сжат.pdf"), "PDF (*.pdf)")
        if not path:
            return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            data = t.snapshot()  # не снимает шифрование с открытого документа (KL-006)
            d = t.open_snapshot(data)
            try:
                d.rewrite_images(dpi_threshold=160, dpi_target=150, quality=75)
            except Exception:
                pass
            d.subset_fonts()
            officeio.save_pdf_atomic(d, path, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True,
                                     clean=True,
                   encryption=fitz.PDF_ENCRYPT_KEEP)  # уменьшенная копия защищённого PDF остаётся защищённой
            d.close()
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка:\n{e}"))
            return
        finally:
            QApplication.restoreOverrideCursor()
        before = os.path.getsize(t.path) if t.path and os.path.exists(t.path) else len(data)
        after = os.path.getsize(path)
        QMessageBox.information(self.win, APP_NAME, _t(f"Готово.\nБыло: {before / 1024:.0f} КБ\nСтало: {after / 1024:.0f} КБ"))

    def print_document(self):
        t = self.cur
        if not t:
            return
        n = len(t.doc)
        printer = QPrinter(QPrinter.HighResolution)
        printer.setDocName(os.path.basename(t.path or _t("Документ")))
        dlg = QPrintDialog(printer, self.win)
        dlg.setOption(QAbstractPrintDialog.PrintCurrentPage, True)
        dlg.setOption(QAbstractPrintDialog.PrintPageRange, True)
        dlg.setMinMax(1, n)
        printer.setFromTo(1, n)
        if dlg.exec() != QDialog.Accepted:
            return
        rng = printer.printRange()
        if rng == QPrinter.PageRange:
            pages = list(range(max(printer.fromPage(), 1) - 1, min(printer.toPage(), n)))
        elif rng == QPrinter.CurrentPage:
            pages = [t.current_page]
        else:
            pages = list(range(n))
        painter = QPainter()
        if not painter.begin(printer):
            QMessageBox.critical(self.win, APP_NAME, _t("Не удалось начать печать."))
            return
        dpi = min(printer.resolution(), 300)
        prog = QProgressDialog(_t("Печать…"), _t("Отмена"), 0, len(pages), self.win)
        prog.setWindowModality(Qt.WindowModal)
        try:
            for k, i in enumerate(pages):
                if prog.wasCanceled():
                    printer.abort()
                    break
                prog.setValue(k)
                QApplication.processEvents()
                if k:
                    printer.newPage()
                page = t.doc.load_page(i)
                pix = page.get_pixmap(dpi=dpi, annots=True, alpha=False)
                img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
                area = painter.viewport()
                if (img.width() > img.height()) != (area.width() > area.height()):
                    img = img.transformed(QTransform().rotate(90))
                s = min(area.width() / img.width(), area.height() / img.height())
                w, h = img.width() * s, img.height() * s
                painter.drawImage(QRectF((area.width() - w) / 2, (area.height() - h) / 2, w, h), img)
        finally:
            painter.end()
            prog.setValue(len(pages))
        self.win.status.showMessage(_t("Документ отправлен на печать"), 5000)

    def properties(self):
        t = self.cur
        if not t:
            return
        d = PropertiesDialog(t.doc, t.path, self.win)
        if d.exec():
            md = d.changed_metadata()
            if md:
                t.begin_edit()
                t.doc.set_metadata(md)
                t.end_edit([])
