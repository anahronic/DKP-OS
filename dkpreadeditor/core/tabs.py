# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Единая модель вкладки (DKP-DEV-001.05).

Каждая вкладка (студия) выполняет протокол ``TabProtocol``:

* ``tab_kind``: строка из ``TAB_KINDS`` — ``pdf``, ``rich``, ``plain``, ``latex``, ``book``;
* ``path``: путь к файлу или ``None``;
* ``modified``: есть несохранённые изменения;
* ``title``: заголовок (``*`` в начале — изменено);
* ``close_document()``: освободить ресурсы перед закрытием.

Возможности (``capabilities(tab)``) определяются по фактическим методам вкладки, а не по её
классу. Оболочка и команды спрашивают «умеет ли вкладка печатать», а не «это TextDocTab?». Так
новая студия получает общие действия (Сохранить, Печать, Отмена, Поиск…) без правки главного окна.

Модуль не импортирует Qt.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

TAB_KINDS = {
    "pdf": "PDF и документы MuPDF",
    "rich": "форматированный документ (DOCX, ODT, RTF, HTML, редактирование книг)",
    "plain": "простой текст",
    "code": "исходный код (Code Studio)",
    "latex": "проект LaTeX",
    "book": "читалка электронных книг",
    "graphics": "растровая и векторная графика (DKP Graphics Studio)",
}

# общее действие -> метод вкладки, который его реализует
CAPABILITY_METHODS = {
    "save": "save",
    "save_as": "save_as",
    "print": "print_doc",
    "export_pdf": "export_pdf",
    "undo": "undo",
    "redo": "redo",
    "copy": "copy",
    "select_all": "select_all",
    "find": "find",
    "replace": "show_replace",
    "zoom": "zoom",
    "plain_text": "plain_text",
    "selected_text": "selected_text",
}


@runtime_checkable
class TabProtocol(Protocol):
    tab_kind: str
    path: str | None
    modified: bool

    @property
    def title(self) -> str: ...

    def close_document(self) -> None: ...


def capabilities(tab) -> frozenset:
    if tab is None:
        return frozenset()
    return frozenset(cap for cap, meth in CAPABILITY_METHODS.items() if callable(getattr(tab, meth, None)))


def tab_info(tab) -> dict | None:
    """Описание вкладки без содержимого документа — для событий, журнала и контекста команд."""
    if tab is None:
        return None
    return {"kind": getattr(tab, "tab_kind", None), "path": getattr(tab, "path", None),
            "title": getattr(tab, "title", ""), "modified": bool(getattr(tab, "modified", False)),
            "capabilities": sorted(capabilities(tab))}


def conforms(tab) -> list[str]:
    """Список нарушений протокола (пустой — вкладка соответствует)."""
    problems = []
    if getattr(tab, "tab_kind", None) not in TAB_KINDS:
        problems.append(f"tab_kind={getattr(tab, 'tab_kind', None)!r} не из {sorted(TAB_KINDS)}")
    for attr in ("path", "modified", "title"):
        if not hasattr(tab, attr):
            problems.append(f"нет атрибута {attr}")
    if not callable(getattr(tab, "close_document", None)):
        problems.append("нет close_document()")
    return problems
