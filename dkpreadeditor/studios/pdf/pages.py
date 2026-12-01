# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.07). Страницы PDF: поворот, удаление, вставка из файла, извлечение,
разделение, объединение, PDF из изображений.

Методы — часть :class:`PdfStudio`; ``self.win`` — главное окно (оболочка), ``self.cur`` — текущая
PDF-вкладка."""
import os

from PySide6.QtWidgets import QFileDialog, QInputDialog, QLineEdit, QMessageBox

from ... import officeio
from ...i18n import _t
from ...pdfengine import fitz
from ...utils import APP_NAME, parse_page_ranges


class PdfPages:
    def pages_op(self, op, arg):
        t = self.cur
        if t and op == "rot":
            t.rotate_pages(t.selected_pages() if t.thumbs.hasFocus() else [t.current_page], arg)

    def rotate_all(self):
        t = self.cur
        if not t:
            return
        items = [_t("На 90° по часовой"), _t("На 90° против часовой"), _t("На 180°")]
        s, ok = QInputDialog.getItem(self.win, _t("Повернуть все страницы"), _t("Поворот:"), items, 0, False)
        if ok:
            t.rotate_pages(range(len(t.doc)), {0: 90, 1: -90, 2: 180}[items.index(s)])

    def delete_pages_dialog(self):
        t = self.cur
        if not t:
            return
        s, ok = QInputDialog.getText(self.win, _t("Удалить страницы"), _t(f"Страницы (напр. 2, 5-7), всего {len(t.doc)}:"),
                                     text=str(t.current_page + 1))
        if ok:
            try:
                t.delete_pages(parse_page_ranges(s, len(t.doc)))
            except ValueError as e:
                QMessageBox.warning(self.win, APP_NAME, str(e))

    def insert_from_file(self, after):
        t = self.cur
        if not t:
            return
        path, _ = QFileDialog.getOpenFileName(self.win, _t("Вставить страницы из файла"), "",
                                              _t("PDF и изображения (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp)"))
        if not path:
            return
        try:
            src = fitz.open(path)
            if not src.is_pdf:
                src = fitz.open("pdf", src.convert_to_pdf())
            if src.needs_pass:
                pw, ok = QInputDialog.getText(self.win, _t("Пароль"), _t("Пароль вставляемого файла:"), QLineEdit.Password)
                if not ok or not src.authenticate(pw):
                    return
            t.insert_pdf(after, src)
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка:\n{e}"))

    def extract_pages(self, pages):
        t = self.cur
        if not t:
            return
        if pages is None:
            s, ok = QInputDialog.getText(self.win, _t("Извлечь страницы"),
                                         _t(f"Страницы (напр. 1-3, 5), всего {len(t.doc)}:"),
                                         text=str(t.current_page + 1))
            if not ok:
                return
            try:
                pages = parse_page_ranges(s, len(t.doc))
            except ValueError as e:
                QMessageBox.warning(self.win, APP_NAME, str(e))
                return
        base = os.path.splitext(t.path or _t("Документ.pdf"))[0]
        path, _ = QFileDialog.getSaveFileName(self.win, _t("Сохранить извлечённые страницы"),
                                              base + _t("_страницы.pdf"), "PDF (*.pdf)")
        if not path:
            return
        new = fitz.open()
        for i in pages:
            new.insert_pdf(t.doc, from_page=i, to_page=i)
        officeio.save_pdf_atomic(new, path, garbage=3, deflate=True)
        new.close()
        if QMessageBox.question(self.win, APP_NAME, _t(f"Сохранено: {path}\nОткрыть?")) == QMessageBox.Yes:
            self.win.open_path(path)

    def split_document(self):
        t = self.cur
        if not t:
            return
        n, ok = QInputDialog.getInt(self.win, _t("Разделить документ"), _t("Страниц в каждой части:"), 1, 1, len(t.doc))
        if not ok:
            return
        folder = QFileDialog.getExistingDirectory(self.win, _t("Папка для частей"),
                                                  os.path.dirname(t.path) if t.path else "")
        if not folder:
            return
        base = os.path.splitext(os.path.basename(t.path or _t("Документ.pdf")))[0]
        count = 0
        for start in range(0, len(t.doc), n):
            new = fitz.open()
            new.insert_pdf(t.doc, from_page=start, to_page=min(start + n, len(t.doc)) - 1)
            count += 1
            new.save(os.path.join(folder, _t(f"{base}_часть{count:03d}.pdf")), garbage=3, deflate=True)
            new.close()
        QMessageBox.information(self.win, APP_NAME, _t(f"Создано файлов: {count}\nПапка: {folder}"))

    def merge_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self.win, _t("Выберите файлы для объединения (в нужном порядке)"), "",
                                                _t("PDF и изображения (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp)"))
        if len(paths) < 1:
            return
        items = [os.path.basename(p) for p in paths]
        msg = _t("Порядок объединения:\n") + "\n".join(f"{k + 1}. {n}" for k, n in enumerate(items))
        if QMessageBox.question(self.win, APP_NAME, msg + _t("\n\nПродолжить?")) != QMessageBox.Yes:
            return
        new = fitz.open()
        try:
            for p in paths:
                src = fitz.open(p)
                if not src.is_pdf:
                    src = fitz.open("pdf", src.convert_to_pdf())
                if src.needs_pass:
                    pw, ok = QInputDialog.getText(self.win, _t("Пароль"), _t(f"Пароль для {os.path.basename(p)}:"),
                                                  QLineEdit.Password)
                    if not ok or not src.authenticate(pw):
                        continue
                new.insert_pdf(src)
                src.close()
        except Exception as e:
            QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка:\n{e}"))
            return
        tab = self.add_tab(new, None)
        tab.set_modified(True)
        self.win.refresh_tab_title(tab)

    def pdf_from_images(self):
        paths, _ = QFileDialog.getOpenFileNames(self.win, _t("Изображения"), "",
                                                _t("Изображения (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.gif)"))
        if not paths:
            return
        new = fitz.open()
        for p in paths:
            img = fitz.open(p)
            new.insert_pdf(fitz.open("pdf", img.convert_to_pdf()))
            img.close()
        tab = self.add_tab(new, None)
        tab.set_modified(True)
        self.win.refresh_tab_title(tab)
