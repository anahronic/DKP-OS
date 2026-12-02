# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контекстные панели инструментов, которые объявляют студии (DKP-DEV-001.08).

Студия объявляет панель (или группу действий на общей панели) и виды вкладок, для которых она нужна
(``core.tabs.TAB_KINDS``: ``pdf``, ``rich``, ``plain``, ``latex``, ``book``…). Оболочка при смене
вкладки вызывает :meth:`ContextualToolbars.sync`: панели активного вида показываются, остальные
скрываются. Главное окно о конкретных панелях студий не знает — новая студия добавляет свою панель
без правки оболочки.

Видимость панели учитывает и настройку пользователя: панель, скрытую в «Настройки → Панели», менеджер
не показывает (``toolbars.REGISTRY.is_bar_visible``). При смене этой настройки панели пересчитываются
сразу. Состояние публикуется в шину событий: ``shell.toolbars_changed`` {kind, visible}.
"""
from dataclasses import dataclass, field

from ..core.events import BUS
from .. import toolbars as toolbar_registry


@dataclass
class Declaration:
    bar_id: str
    kinds: frozenset
    toolbar: object = None          # QToolBar студии или None
    actions: tuple = ()             # действия студии на общей панели
    studio: str = ""
    title: str = ""
    shown: bool = field(default=False, compare=False)


class ContextualToolbars:
    def __init__(self):
        self._decls: list[Declaration] = []
        self.kind = None
        self.bars_allowed = True
        toolbar_registry.REGISTRY.add_listener(self.resync)

    # ------------------------------------------------ объявление
    def declare(self, bar_id, *, kinds, toolbar=None, actions=(), studio="", title=""):
        """Объявить контекстную панель. ``kinds`` — виды вкладок, для которых она показывается."""
        if any(d.bar_id == bar_id for d in self._decls):
            raise ValueError(f"панель {bar_id!r} уже объявлена")
        if toolbar is None and not actions:
            raise ValueError("нужна панель или действия")
        d = Declaration(bar_id, frozenset(kinds), toolbar, tuple(actions), studio, title)
        self._decls.append(d)
        if toolbar is not None:
            toolbar_registry.REGISTRY.contextual_kinds.add(bar_id)
            if title:
                toolbar_registry.KIND_TITLES.setdefault(bar_id, title)
        self._apply(d)
        return d

    def declarations(self):
        return list(self._decls)

    def toolbars(self):
        return [d.toolbar for d in self._decls if d.toolbar is not None]

    # ------------------------------------------------ переключение
    def wanted(self, d):
        if self.kind not in d.kinds:
            return False
        if d.toolbar is not None:
            return self.bars_allowed and toolbar_registry.REGISTRY.is_bar_visible(d.bar_id)
        return True

    def _apply(self, d):
        d.shown = self.wanted(d)
        if d.toolbar is not None:
            d.toolbar.setVisible(d.shown)
        for a in d.actions:
            a.setVisible(d.shown)

    def sync(self, kind, *, bars_allowed=True):
        """Показать панели вида вкладки ``kind`` (None — нет вкладки). ``bars_allowed=False`` — панели
        скрыты целиком (полноэкранный режим); действия на общей панели всё равно переключаются."""
        self.kind = kind
        self.bars_allowed = bars_allowed
        for d in self._decls:
            self._apply(d)
        BUS.publish("shell.toolbars_changed", {"kind": kind, "visible": self.visible()}, source="shell")
        return self.visible()

    def resync(self):
        self.sync(self.kind, bars_allowed=self.bars_allowed)

    def visible(self):
        return [d.bar_id for d in self._decls if d.shown]
