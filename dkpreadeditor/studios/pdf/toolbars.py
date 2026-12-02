# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Студия PDF (DKP-DEV-001.08): контекстные панели инструментов.

Студия строит свои панели (комментарии и заполнение, свойства комментариев) и объявляет их оболочке
вместе с PDF-частью общей панели (страницы, масштаб, инструменты, подпись). Оболочка показывает их,
когда активна вкладка вида ``pdf`` (``shell/contextual.py``). Виджеты свойств (цвет, толщина…)
остаются атрибутами окна: их читает ``MainWindow.apply_props`` для инструментов холста.
"""
from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QLabel, QMenu, QSpinBox, QToolBar, QToolButton

from ...canvas import Tool
from ...dialogs import ColorButton
from ...i18n import _t
from ...toolbars import REGISTRY

PDF_KINDS = {"pdf"}
STAMP_NAMES = [_t("Утверждено (Approved)"), _t("Как есть (As Is)"), _t("Конфиденциально"),
               _t("Ведомственный"), _t("Экспериментальный"), _t("Истёк срок"), _t("Окончательный"),
               _t("Для комментариев"), _t("Для публикации"), _t("Не утверждено"),
               _t("Не для публикации"), _t("Продано"), _t("Совершенно секретно"), _t("Черновик")]


class PdfToolbars:
    def contribute_toolbars(self, bars, shared_actions=()):
        """Построить панели студии и объявить их в ``bars`` (ContextualToolbars).
        ``shared_actions`` — PDF-часть общей панели окна. Возвращает созданные панели."""
        tb2 = self._build_annotation_toolbar()
        tb3 = self._build_properties_toolbar()
        bars.declare("pdf.annot", kinds=PDF_KINDS, toolbar=tb2, studio="pdf",
                     title=_t("PDF: комментарии и заполнение"))
        bars.declare("pdf.props", kinds=PDF_KINDS, toolbar=tb3, studio="pdf",
                     title=_t("PDF: свойства комментариев"))
        if shared_actions:
            bars.declare("pdf.main.tools", kinds=PDF_KINDS, actions=shared_actions, studio="pdf")
        REGISTRY.register("pdf.annot", tb2, self.win)
        REGISTRY.register("pdf.props", tb3, self.win)
        return [tb2, tb3]

    def _build_annotation_toolbar(self):
        w = self.win
        w.addToolBarBreak()
        tb2 = QToolBar(_t("Комментарии"))
        tb2.setObjectName("annot_tb")
        tb2.setMovable(False)
        w.addToolBar(tb2)
        for t in (Tool.HIGHLIGHT, Tool.UNDERLINE, Tool.STRIKE, Tool.NOTE, Tool.FREETEXT,
                  Tool.INK, Tool.RECT, Tool.ELLIPSE, Tool.LINE, Tool.ARROW):
            tb2.addAction(w.tool_actions[t])
        st = QToolButton()
        st.setText(_t("🔖 Штамп"))
        st.setPopupMode(QToolButton.InstantPopup)
        smenu = QMenu(st)
        for k, name in enumerate(STAMP_NAMES):
            smenu.addAction(name, lambda k=k: w.use_stamp(k))
        st.setMenu(smenu)
        tb2.addWidget(st)
        tb2.addAction(w.tool_actions[Tool.ERASER])
        tb2.addSeparator()
        for t in (Tool.TEXT, Tool.CHECK, Tool.CROSS, Tool.DOT, Tool.DATE):
            tb2.addAction(w.tool_actions[t])
        return tb2

    def _build_properties_toolbar(self):
        w = self.win
        w.addToolBarBreak()
        tb3 = QToolBar(_t("Свойства"))
        tb3.setObjectName("props_tb")
        tb3.setMovable(False)
        w.addToolBar(tb3)
        tb3.addWidget(QLabel(_t(" Цвет: ")))
        w.color_btn = ColorButton("#e53935")
        w.color_btn.clicked.connect(w.apply_props)
        tb3.addWidget(w.color_btn)
        tb3.addWidget(QLabel(_t("  Маркер: ")))
        w.hl_btn = ColorButton("#ffeb3b")
        w.hl_btn.clicked.connect(w.apply_props)
        tb3.addWidget(w.hl_btn)
        w.fill_cb = QCheckBox(_t(" Заливка:"))
        w.fill_cb.toggled.connect(w.apply_props)
        tb3.addWidget(QLabel("  "))
        tb3.addWidget(w.fill_cb)
        w.fill_btn = ColorButton("#bbdefb")
        w.fill_btn.clicked.connect(w.apply_props)
        tb3.addWidget(w.fill_btn)
        tb3.addWidget(QLabel(_t("  Толщина: ")))
        w.width_spin = QDoubleSpinBox()
        w.width_spin.setRange(0.5, 20)
        w.width_spin.setSingleStep(0.5)
        w.width_spin.setValue(2)
        w.width_spin.valueChanged.connect(w.apply_props)
        tb3.addWidget(w.width_spin)
        tb3.addWidget(QLabel(_t("  Размер шрифта: ")))
        w.font_spin = QSpinBox()
        w.font_spin.setRange(4, 96)
        w.font_spin.setValue(12)
        w.font_spin.valueChanged.connect(w.apply_props)
        tb3.addWidget(w.font_spin)
        tb3.addWidget(QLabel(_t("  Непрозрачность: ")))
        w.opacity_spin = QSpinBox()
        w.opacity_spin.setRange(10, 100)
        w.opacity_spin.setSuffix("%")
        w.opacity_spin.setValue(100)
        w.opacity_spin.valueChanged.connect(w.apply_props)
        tb3.addWidget(w.opacity_spin)
        return tb3
