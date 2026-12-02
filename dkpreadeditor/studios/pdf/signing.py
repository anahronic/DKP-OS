# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.07). Цифровая подпись PDF (pyHanko) и проверка подписей.

Методы — часть :class:`PdfStudio`; ``self.win`` — главное окно (оболочка), ``self.cur`` — текущая
PDF-вкладка."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from ... import digsig
from ...canvas import Tool
from ...dialogs import DigitalSignDialog, VerifyDialog, trusted_certs
from ...i18n import _t
from ...pdfengine import fitz
from ...utils import APP_NAME


class PdfSigning:
    def _ensure_saved(self, tab):
        if tab.modified or not tab.path:
            r = QMessageBox.question(self.win, APP_NAME, _t("Перед подписанием документ нужно сохранить. Сохранить сейчас?"))
            if r != QMessageBox.Yes:
                return False
            if not self.win.save():
                return False
        return True

    def sign_field(self, tab, i, name, rect):
        signed = False
        for fname, _, is_signed, _ in tab._signature_fields():
            if fname == name:
                signed = is_signed
        if signed:
            self.verify_signatures()
        else:
            self.digital_sign(tab, i, rect, field_name=name)

    def sign_invisible(self):
        if self.cur:
            self.digital_sign(self.cur, 0, None)

    def digital_sign(self, tab, i, rect, field_name=None):
        self.win.set_tool(Tool.HAND)
        if not self._ensure_saved(tab):
            return
        d = DigitalSignDialog(self.win, visible=rect is not None, field_name=field_name)
        if not d.exec():
            return
        vals = d.values()
        base = os.path.splitext(tab.path)[0]
        out, _ = QFileDialog.getSaveFileName(self.win, _t("Сохранить подписанный документ"),
                                             base + _t("_подписан.pdf"), "PDF (*.pdf)")
        if not out:
            return
        box = None
        if rect is not None:
            page = tab.doc.load_page(i)
            pr = fitz.Rect(rect) * ~page.transformation_matrix
            pr.normalize()
            box = (pr.x0, pr.y0, pr.x1, pr.y1)
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            with open(tab.path, "rb") as f:
                data = f.read()
            # подпись пишется безопасно и атомарно (core.safefile, QA-001-001); открытый документ
            # закрывается только перед заменой файла
            digsig.sign_pdf(data, out, page_index=i, box=box, field_name=field_name,
                            before_replace=tab.doc.close, **vals)
            tab.path = os.path.abspath(out)
            tab.reopen(tab.path)
            tab.undo_stack.clear()
            tab.redo_stack.clear()
            tab.set_modified(False)
            self.win.refresh_tab_title(tab)
            self.win.add_recent(tab.path)
        except Exception as e:
            if tab.doc.is_closed:
                tab.reopen(tab.path)
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self.win, APP_NAME, _t(f"Не удалось подписать документ:\n{e}"))
            return
        QApplication.restoreOverrideCursor()
        self.win.update_actions()
        QMessageBox.information(self.win, APP_NAME, _t(f"Документ подписан и сохранён:\n{out}"))

    def verify_signatures(self):
        t = self.cur
        if not t:
            return
        if t.modified:
            QMessageBox.information(self.win, APP_NAME, _t("Проверяется последняя сохранённая версия файла "
                                                    "(несохранённые изменения не учитываются)."))
        if not t.path:
            QMessageBox.information(self.win, APP_NAME, _t("Документ не сохранён — подписей нет."))
            return
        while True:
            try:
                QApplication.setOverrideCursor(Qt.WaitCursor)
                with open(t.path, "rb") as f:
                    results = digsig.verify_pdf(f.read(), trusted_certs())
            except Exception as e:
                QMessageBox.critical(self.win, APP_NAME, _t(f"Ошибка проверки:\n{e}"))
                return
            finally:
                QApplication.restoreOverrideCursor()
            d = VerifyDialog(results, self.win)
            if d.exec() != 2:  # 2 — изменился список доверенных, перепроверяем
                break
