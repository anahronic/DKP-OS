# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.07). Экспорт PDF: изображения страниц, текст, растровая копия, Word, перенос
в редактор документов.

Методы — часть :class:`PdfStudio`; ``self.win`` — главное окно (оболочка), ``self.cur`` — текущая
PDF-вкладка."""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox, QProgressDialog

from ... import officeio
from ...dialogs import ExportImagesDialog
from ...i18n import _t
from ...pdfengine import fitz
from ...texttab import TextDocTab
from ...utils import APP_NAME, parse_page_ranges


class PdfExport:
    def export_images(self):
        t = self.cur
        if not t:
            return
        d = ExportImagesDialog(len(t.doc), t.current_page, self.win)
        if not d.exec():
            return
        try:
            pages = parse_page_ranges(d.range.text(), len(t.doc))
        except ValueError as e:
            QMessageBox.warning(self.win, APP_NAME, str(e))
            return
        folder = QFileDialog.getExistingDirectory(self.win, _t("Папка для изображений"),
                                                  os.path.dirname(t.path) if t.path else "")
        if not folder:
            return
        base = os.path.splitext(os.path.basename(t.path or _t("Документ.pdf")))[0]
        prog = QProgressDialog(_t("Экспорт…"), _t("Отмена"), 0, len(pages), self.win)
        prog.setWindowModality(Qt.WindowModal)
        for k, i in enumerate(pages):
            if prog.wasCanceled():
                break
            prog.setValue(k)
            pix = t.doc.load_page(i).get_pixmap(dpi=d.dpi.value(), alpha=False)
            pix.save(os.path.join(folder, _t(f"{base}_стр{i + 1:03d}.{d.fmt.currentText()}")))
        prog.setValue(len(pages))
        QMessageBox.information(self.win, APP_NAME, _t(f"Экспортировано в папку:\n{folder}"))

    def export_text(self):
        t = self.cur
        if not t:
            return
        base = os.path.splitext(t.path or _t("Документ.pdf"))[0]
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Экспорт текста"), base + ".txt", _t("Текст (*.txt)"))
        if not path:
            return
        # как в 1.4: текст каждой страницы, затем перевод строки и разрыв страницы (\f); запись атомарная
        officeio.write_text_native(path, "".join(t.doc.load_page(i).get_text() + "\n\f" for i in range(len(t.doc))))
        QMessageBox.information(self.win, APP_NAME, _t(f"Текст сохранён:\n{path}"))

    def export_rasterized(self):
        t = self.cur
        if not t:
            return
        dpi, ok = QInputDialog.getInt(self.win, _t("Растровая копия"), _t("Разрешение (DPI):"), 150, 50, 600)
        if not ok:
            return
        base = os.path.splitext(t.path or _t("Документ.pdf"))[0]
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Сохранить"), base + _t("_растр.pdf"), "PDF (*.pdf)")
        if not path:
            return
        new = fitz.open()
        for i in range(len(t.doc)):
            page = t.doc.load_page(i)
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            np_ = new.new_page(width=page.rect.width, height=page.rect.height)
            np_.insert_image(np_.rect, pixmap=pix)
        officeio.save_pdf_atomic(new, path, garbage=3, deflate=True)
        new.close()
        QMessageBox.information(self.win, APP_NAME, _t(f"Сохранено:\n{path}"))

    def as_text_document(self, t):
        qd = QTextDocument()
        officeio.build(qd, officeio.items_from_pdf(t.doc), {"font": ("Calibri", 11)})
        return qd

    def export_docx(self):
        t = self.cur
        if not t:
            return
        base = os.path.splitext(t.path or _t("Документ.pdf"))[0]
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Экспорт в Word"), base + ".docx", _t("Документ Word (*.docx)"))
        if not path:
            return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            officeio.write_docx(self.as_text_document(t), path)
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка:\n{e}"))
            return
        finally:
            QApplication.restoreOverrideCursor()
        if QMessageBox.question(self.win, APP_NAME, _t(f"Документ сохранён:\n{path}\n\n"
                                "Текст, шрифты и рисунки перенесены; сложная вёрстка может отличаться.\n"
                                "Открыть документ в редакторе?")) == QMessageBox.Yes:
            self.win.open_path(path)

    def pdf_to_editor(self):
        t = self.cur
        if not t:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            tab = TextDocTab.new_document(self.win, True)
            officeio.build(tab.editor.document(), officeio.items_from_pdf(t.doc), {"font": ("Calibri", 11)})
            r = t.doc[0].rect if len(t.doc) else None  # лист — по размеру страниц PDF
            ok = r is not None and min(r.width, r.height) > 200
            tab.editor.set_page(dict(officeio.DEFAULT_PAGE, w=r.width, h=r.height) if ok else officeio.DEFAULT_PAGE)
        finally:
            QApplication.restoreOverrideCursor()
        self.win.add_text_tab(tab)
        tab.editor.document().setModified(True)
