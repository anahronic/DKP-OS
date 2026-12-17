# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Настраиваемые панели инструментов: скрытие отдельных инструментов и целых панелей,
контекстное меню панели и меню «Инструменты» со всеми инструментами (в т.ч. скрытыми)."""
import re
import weakref

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QWidget, QToolBar, QWidgetAction, QToolButton, QPushButton, QCheckBox, QComboBox,
                               QLabel, QLineEdit, QMenu, QAbstractButton)

from .utils import settings
from .i18n import _t

KIND_TITLES = {
    "pdf.main": _t("Основная панель"),
    "pdf.annot": _t("PDF: комментарии и заполнение"),
    "pdf.props": _t("PDF: свойства комментариев"),
    "rich": _t("Документ: форматирование"),
    "plain": _t("Текстовый файл"),
    "code": _t("Код: редактор"),
    "latex": _t("LaTeX: редактор"),
    "latex.preview": _t("LaTeX: просмотр PDF"),
    "book": _t("Читалка книг"),
}


def _clean(text):
    text = re.sub(r"\s*\((Ctrl|Shift|Alt|F\d)[^)]*\)\s*$", "", text or "")
    return text.replace("&", "").strip(" :")


def action_label(a):
    if isinstance(a, QWidgetAction) and a.defaultWidget() is not None:
        w = a.defaultWidget()
        if isinstance(w, QAbstractButton):
            t = _clean(w.text())
            if not re.search(r"\w{2}", t):  # только значок — берём подсказку
                t = _clean(w.toolTip()) or t
            return t
        if isinstance(w, QLineEdit):
            return _clean(w.placeholderText()) or _clean(w.toolTip())
        if isinstance(w, QLabel):
            return _clean(w.text())
        return _clean(w.toolTip())
    return _clean(a.text()) or _clean(a.toolTip())


class _Entry:
    def __init__(self, kind, toolbar, owner):
        self.kind = kind
        self.toolbar = toolbar
        self.owner = weakref.ref(owner) if owner is not None else None
        self.items = []  # [(id | None, label, [actions])]; id None — разделитель
        self.order = []  # все действия в исходном порядке


class ToolbarRegistry:
    def __init__(self):
        self.entries = []
        # панели, видимость которых по виду вкладки решает оболочка (shell/contextual.py, DKP-DEV-001.08)
        self.contextual_kinds = set()
        self._listeners = []

    def add_listener(self, fn):
        """Вызывать ``fn()`` после применения настроек панелей (слабая ссылка на метод-обработчик)."""
        self._listeners.append(weakref.WeakMethod(fn) if hasattr(fn, "__self__") else (lambda: fn))

    def _notify(self):
        alive = []
        for ref in self._listeners:
            fn = ref()
            if fn is None:
                continue
            alive.append(ref)
            try:
                fn()
            except RuntimeError:  # окно с панелями уже уничтожено
                pass
        self._listeners = alive

    # ------------------------------------------------ настройки
    @staticmethod
    def hidden_ids():
        return set(settings().value("tools/hidden", [], type=list) or [])

    @staticmethod
    def hidden_bars():
        return set(settings().value("tools/hidden_bars", [], type=list) or [])

    def is_bar_visible(self, kind):
        return kind not in self.hidden_bars()

    def set_hidden(self, item_id, hidden):
        ids = self.hidden_ids()
        ids.discard(item_id)
        if hidden:
            ids.add(item_id)
        settings().setValue("tools/hidden", sorted(ids))
        self.apply_all()

    def set_bar_visible(self, kind, visible):
        bars = self.hidden_bars()
        bars.discard(kind)
        if not visible:
            bars.add(kind)
        settings().setValue("tools/hidden_bars", sorted(bars))
        self.apply_all()

    def reset(self):
        settings().setValue("tools/hidden", [])
        settings().setValue("tools/hidden_bars", [])
        self.apply_all()

    # ------------------------------------------------ регистрация
    def register(self, kind, toolbar: QToolBar, owner=None):
        e = _Entry(kind, toolbar, owner)
        acts = list(toolbar.actions())
        e.order = acts
        groups, k = [], 0
        while k < len(acts):
            a = acts[k]
            if a.isSeparator() or (isinstance(a, QWidgetAction) and type(a.defaultWidget()) is QWidget):
                groups.append((None, "", [a]))  # разделитель или растяжка — не скрываются
                k += 1
                continue
            grp = a.property("tb_group")
            members = [a]
            if grp:
                while k + 1 < len(acts) and acts[k + 1].property("tb_group") == grp:
                    k += 1
                    members.append(acts[k])
                label = grp
            else:
                w = a.defaultWidget() if isinstance(a, QWidgetAction) else None
                label = action_label(a)
                if isinstance(w, QLabel) and k + 1 < len(acts) and not acts[k + 1].isSeparator():
                    k += 1
                    members.append(acts[k])
                    label = label or action_label(acts[k])
            groups.append(("item", label, members))
            k += 1
        n = 0
        for gid, label, members in groups:
            if gid is None:
                e.items.append((None, "", members))
            else:
                e.items.append((f"{kind}:{n}", label or f"#{n + 1}", members))
                n += 1
        self.entries.append(e)
        cat = [f"{i}|{l}" for i, l, _ in e.items if i]
        settings().setValue(f"tools/catalog/{kind}", cat)
        toolbar.setContextMenuPolicy(Qt.CustomContextMenu)
        toolbar.customContextMenuRequested.connect(lambda pos, tb=toolbar: self._context_menu(tb, pos))
        toolbar.destroyed.connect(lambda *_: self._prune())
        self.apply(e)
        return e

    def _prune(self):
        alive = []
        for e in self.entries:
            try:
                e.toolbar.objectName()
                alive.append(e)
            except RuntimeError:
                pass
        self.entries = alive

    def catalog(self):
        """{kind: [(id, label)]} — все известные панели (в т.ч. не открытые в этом сеансе)."""
        out = {}
        for kind in KIND_TITLES:
            vals = settings().value(f"tools/catalog/{kind}", [], type=list) or []
            items = []
            for v in vals:
                i, _, l = str(v).partition("|")
                items.append((i, l))
            if items:
                out[kind] = items
        for e in self.entries:
            out[e.kind] = [(i, l) for i, l, _ in e.items if i]
        return out

    # ------------------------------------------------ применение
    def apply_all(self):
        self._prune()
        for e in self.entries:
            self.apply(e)
        self._notify()

    def apply(self, e):
        tb = e.toolbar
        hidden = self.hidden_ids()
        want = []
        prev_visible_sep = True
        for gid, _, members in e.items:
            if gid is None:
                if not members[0].isSeparator():
                    want.extend(members)
                elif not prev_visible_sep:
                    want.extend(members)
                    prev_visible_sep = True
                continue
            if gid not in hidden:
                want.extend(members)
                prev_visible_sep = False
        while want and want[-1].isSeparator():
            want.pop()
        current = list(tb.actions())
        if current == want:
            pass
        else:
            for a in current:
                if a not in want:
                    tb.removeAction(a)
            current = list(tb.actions())
            for idx, a in enumerate(want):
                if a in current:
                    continue
                before = next((b for b in want[idx + 1:] if b in current), None)
                if before is not None:
                    tb.insertAction(before, a)
                else:
                    tb.addAction(a)
                current = list(tb.actions())
        if e.kind not in self.contextual_kinds:  # видимость контекстных панелей зависит ещё и от вкладки
            tb.setVisible(self.is_bar_visible(e.kind))

    # ------------------------------------------------ меню
    def _entry_for(self, toolbar):
        return next((e for e in self.entries if e.toolbar is toolbar), None)

    def _context_menu(self, toolbar, pos):
        e = self._entry_for(toolbar)
        if e is None:
            return
        m = QMenu(toolbar)
        m.addSection(KIND_TITLES.get(e.kind, e.kind))
        hidden = self.hidden_ids()
        for gid, label, _ in e.items:
            if gid is None:
                continue
            a = m.addAction(label)
            a.setCheckable(True)
            a.setChecked(gid not in hidden)
            a.toggled.connect(lambda on, gid=gid: self.set_hidden(gid, not on))
        m.addSeparator()
        m.addAction(_t("Показать все"), lambda: [self.set_hidden(g, False) for g, _, _ in e.items if g])
        m.addAction(_t("Скрыть эту панель"), lambda: self.set_bar_visible(e.kind, False))
        m.addAction(_t("Настроить панели…"), self.open_preferences)
        m.exec(toolbar.mapToGlobal(pos))

    open_preferences = lambda self: None  # задаётся главным окном

    def fill_tools_menu(self, menu, entries):
        """Меню «Инструменты»: все инструменты указанных панелей, включая скрытые."""
        for e in entries:
            sub = menu.addMenu(KIND_TITLES.get(e.kind, e.kind))
            for gid, label, members in e.items:
                if gid is None:
                    sub.addSeparator()
                    continue
                self._add_members(sub, label, members)
            if sub.isEmpty():
                menu.removeAction(sub.menuAction())

    def _add_members(self, menu, label, members):
        added = False
        for a in members:
            w = a.defaultWidget() if isinstance(a, QWidgetAction) else None
            if w is None:
                if not a.isSeparator() and (a.text() or a.toolTip()):
                    if not a.text():
                        proxy = menu.addAction(a.icon(), _clean(a.toolTip()))
                        proxy.setCheckable(a.isCheckable())
                        proxy.setChecked(a.isChecked())
                        proxy.setEnabled(a.isEnabled())
                        proxy.triggered.connect(lambda _=False, a=a: a.trigger())
                    else:
                        menu.addAction(a)
                    added = True
            elif isinstance(w, QToolButton) and w.menu() is not None:
                sub = menu.addMenu(_clean(w.text()) or label)
                for x in w.menu().actions():
                    sub.addAction(x)
                added = True
            elif isinstance(w, QCheckBox):
                p = menu.addAction(_clean(w.text()) or label)
                p.setCheckable(True)
                p.setChecked(w.isChecked())
                p.toggled.connect(w.setChecked)
                added = True
            elif isinstance(w, (QToolButton, QPushButton)):
                t = _clean(w.text())
                if not re.search(r"\w{2}", t):
                    t = _clean(w.toolTip()) or t
                p = menu.addAction(t or label, w.click)
                p.setEnabled(w.isEnabled())
                added = True
            elif isinstance(w, QComboBox) and not w.isEditable():
                sub = menu.addMenu(label)
                for i in range(w.count()):
                    x = sub.addAction(w.itemText(i))
                    x.setCheckable(True)
                    x.setChecked(i == w.currentIndex())
                    x.triggered.connect(lambda _=False, w=w, i=i: (w.setCurrentIndex(i), w.activated.emit(i),
                                                                   w.textActivated.emit(w.itemText(i))))
                added = True
        return added


REGISTRY = ToolbarRegistry()
