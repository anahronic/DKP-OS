# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.07). Комментарии PDF: свойства аннотации, сглаживание, удаление всех
комментариев.

Методы — часть :class:`PdfStudio`; ``self.win`` — главное окно (оболочка), ``self.cur`` — текущая
PDF-вкладка."""
from PySide6.QtWidgets import QMessageBox

from ...canvas import SKIP_ANNOTS
from ...dialogs import AnnotPropertiesDialog
from ...i18n import _t
from ...utils import APP_NAME


class PdfAnnotations:
    def annotation_properties(self, tab, i, xref):
        page = tab.doc.load_page(i)
        a = page.load_annot(xref)
        if not a:
            return
        d = AnnotPropertiesDialog(a, self.win)
        if not d.exec():
            return
        tab.begin_edit()
        page = tab.doc.load_page(i)
        a = page.load_annot(xref)
        try:
            d.apply(a)
        except Exception as e:
            QMessageBox.warning(self.win, APP_NAME, _t(f"Не все свойства применены:\n{e}"))
        tab.end_edit([i])

    def flatten(self):
        t = self.cur
        if not t:
            return
        if QMessageBox.question(self.win, APP_NAME,
                                _t("Все комментарии, подписи-изображения и поля форм станут частью страниц "
                                "и больше не смогут редактироваться. Продолжить?")) != QMessageBox.Yes:
            return
        t.begin_edit()
        t.doc.bake(annots=True, widgets=True)
        t.structure_changed()

    def delete_all_annots(self):
        t = self.cur
        if not t or QMessageBox.question(self.win, APP_NAME, _t("Удалить все комментарии документа?")) != QMessageBox.Yes:
            return
        t.begin_edit()
        for i in range(len(t.doc)):
            page = t.doc.load_page(i)
            xrefs = [a.xref for a in page.annots() if a.type[0] not in SKIP_ANNOTS]
            for x in xrefs:
                page.delete_annot(page.load_annot(x))
        t.structure_changed()
