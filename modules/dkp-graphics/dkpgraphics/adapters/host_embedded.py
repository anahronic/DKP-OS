# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Graphics Studio в DKP OS: активация встроенной подсистемы через HostServices (S-30 C4, GS-02, GS-08).

* Вкладки, меню «Графика», обработчики форматов — через порт ``ui`` (1.1); всё снимается при отключении,
  несохранённые изображения перед этим записываются копиями восстановления.
* Данные подсистемы (копии восстановления, выгрузка тайлов, временные копии файлов для разбора) — только в
  каталоге данных подсистемы (``HostServices.storage``); ничего в домашнем каталоге.
* Разбор недоверенных файлов — в песочнице DKP OS уровня ``isolated`` (порт ``sandbox``); без права
  ``sandbox.run:isolated`` или без изоляции открываются только проекты ``.dkpg`` v4 (строгий разборщик).
* Форматы редактирования (``.dkpg``, PSD, ORA) открываются Graphics Studio; обычные изображения по умолчанию
  по-прежнему открывает просмотрщик (приоритет ниже), редактирование — явной командой.
* Команды ``graphics.*`` в общем реестре: новое изображение, открыть, редактировать текущее изображение,
  экспорт, восстановление копий, состояние.
"""
from __future__ import annotations

import os
import uuid

EDIT_FORMATS = ("dkpg", "psd", "ora")
VIEW_IMAGE_FORMATS = ("png", "jpeg", "gif", "bmp", "tiff", "webp", "svg")
OPEN_FILTER = ("Изображения (*.dkpg *.psd *.ora *.png *.jpg *.jpeg *.gif *.bmp *.tif *.tiff *.webp *.svg *.tga)")


class GraphicsContext:
    """Общее для вкладок подсистемы: открытие, копии восстановления, строка состояния, родитель диалогов."""

    def __init__(self, services):
        from ..core import tiles
        from ..io.native import RecoveryManager
        from .opener import IsolatedOpener
        self.services = services
        self.ui = services.ui
        data = services.storage.data_dir()
        self.data_dir = data
        self.recovery = RecoveryManager(os.path.join(data, "recovery"))
        self.spill_dir = os.path.join(data, "cache", f"tiles-{uuid.uuid4().hex[:8]}")
        tiles.CACHE.configure(spill_dir=self.spill_dir)
        self.opener = IsolatedOpener(getattr(services, "sandbox", None), work_root=data)
        self.tabs: list = []

    def parent(self):
        return self.ui.dialog_parent()

    def status(self, text: str) -> None:
        self.ui.status(text)

    def forget(self, tab) -> None:
        if tab in self.tabs:
            self.tabs.remove(tab)

    # ------------------------------------------------------------ вкладки
    def _add(self, doc, engine=None, source_path=None, warnings=()):
        from .dkpos_tab import GraphicsTab
        tab = GraphicsTab(self, doc=doc, engine=engine, source_path=source_path, warnings=warnings)
        self.tabs.append(tab)
        self.ui.add_tab(tab)
        if warnings:
            self.status("; ".join(str(w) for w in list(warnings)[:3]))
        return tab

    def new_image(self, width: int = 1920, height: int = 1080, name: str = "", background=(1, 1, 1, 1)):
        from ..core.document import Document
        from .i18n import tr
        doc = Document(int(width), int(height), name=name or tr("Без имени"))
        doc.new_raster(tr("Фон"), fill=tuple(background))
        doc.dirty = False
        return self._add(doc)

    def open_path(self, path: str):
        """Открыть файл в Graphics Studio (через изолированный разбор); ошибка — сообщение, None."""
        from PySide6 import QtWidgets
        from ..io.limits import UnsafeInput
        from ..io.native import ProjectCorruptionError
        from .i18n import tr
        from .opener import OpenFailed, OpenUnavailable
        for t in self.tabs:
            if t.path and os.path.normcase(t.path) == os.path.normcase(os.path.abspath(path)):
                self.ui.window.tabs.setCurrentWidget(t)
                return t
        try:
            doc, warnings = self.opener.open(path)
        except (OpenUnavailable, OpenFailed, UnsafeInput, ProjectCorruptionError, OSError) as e:
            QtWidgets.QMessageBox.warning(self.parent(), "DKP Graphics Studio",
                                          tr("Файл не открыт:") + f"\n{path}\n\n{e}")
            return None
        except Exception as e:                          # noqa: BLE001 — недоверенный файл не роняет оболочку
            import logging
            logging.getLogger("dkpgraphics").exception("непредвиденная ошибка разбора %s", path)
            QtWidgets.QMessageBox.warning(self.parent(), "DKP Graphics Studio",
                                          tr("Файл не открыт:") + f"\n{path}\n\n{type(e).__name__}: {e}")
            return None
        project = path.lower().endswith(".dkpg") and doc.format_version == 4
        if project:
            doc.saved_path = os.path.abspath(path)
        return self._add(doc, source_path=None if project else path, warnings=warnings)

    def open_dialog(self):
        from PySide6 import QtWidgets
        from .i18n import tr
        path, _f = QtWidgets.QFileDialog.getOpenFileName(self.parent(), tr("Открыть изображение"), "",
                                                         tr(OPEN_FILTER))
        return self.open_path(path) if path else None

    def edit_current(self):
        """Редактировать изображение текущей вкладки просмотра (явное действие пользователя)."""
        from .i18n import tr
        path = self.ui.current_host_tab_path()
        if not path or os.path.splitext(path)[1].lower() not in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif",
                                                                  ".tiff", ".webp", ".svg", ".psd", ".ora", ".dkpg"):
            self.status(tr("Текущая вкладка — не изображение"))
            return None
        return self.open_path(path)

    def recover(self, item=None):
        """Открыть копию восстановления (последнюю или выбранную); копия удаляется после сохранения."""
        found = self.recovery.find_recovery()
        if item is None:
            item = found[0] if found else None
        if item is None:
            return None
        doc, engine, warnings = self.recovery.load_recovery(item["file"])
        return self._add(doc, engine=engine, warnings=warnings)

    def recover_dialog(self):
        from PySide6 import QtWidgets
        from .i18n import tr
        found = self.recovery.find_recovery()
        if not found:
            QtWidgets.QMessageBox.information(self.parent(), "DKP Graphics Studio", tr("Копий восстановления нет."))
            return []
        names = "\n".join(f"• {f['title']}" for f in found[:15])
        r = QtWidgets.QMessageBox.question(self.parent(), "DKP Graphics Studio",
                                           tr("Найдены несохранённые изображения:") + f"\n{names}\n\n" +
                                           tr("Открыть их?"))
        if r != QtWidgets.QMessageBox.StandardButton.Yes:
            return []
        return [self.recover(f) for f in found]

    def current(self):
        return self.ui.current_tab()

    def close(self):
        from ..core import tiles
        import shutil
        tiles.CACHE.spill_dir = None          # выгрузка — только пока подсистема работает
        shutil.rmtree(self.spill_dir, ignore_errors=True)


class Handle:
    def __init__(self, ctx, commands):
        self.ctx, self.commands = ctx, commands

    def deactivate(self):
        for cid in self.commands:
            try:
                self.ctx.services.commands.unregister(cid)
            except Exception:
                pass
        self.ctx.close()


def activate(services):
    """Точка входа dkp-plugin.json. Нужны порты ui (1.1) и storage; без них подсистема не активируется."""
    from .i18n import tr
    for port in ("ui", "storage"):
        if getattr(services, port, None) is None:
            raise RuntimeError(f"Graphics Studio: нет службы хоста {port!r}")
    services.require("ui", "1.1")
    ctx = GraphicsContext(services)
    ui = ctx.ui
    ui.register_handler("edit", tr("DKP Graphics Studio"), EDIT_FORMATS, ctx.open_path, priority=10)
    ui.register_handler("edit_image", tr("DKP Graphics Studio (редактирование)"), VIEW_IMAGE_FORMATS,
                        ctx.open_path, priority=-10)
    menu = ui.add_menu("menu", tr("&Графика"))
    for title, fn, shortcut in ((tr("Новое изображение…"), lambda: ctx.new_image(), None),
                                (tr("Открыть изображение…"), ctx.open_dialog, None),
                                (tr("Редактировать текущее изображение"), ctx.edit_current, None),
                                (None, None, None),
                                (tr("Экспорт…"), lambda: ctx.current() and ctx.current().export(), None),
                                (tr("Восстановить несохранённые изображения…"), ctx.recover_dialog, None)):
        if title is None:
            menu.addSeparator()
            continue
        act = menu.addAction(title)
        act.triggered.connect(lambda _c=False, f=fn: f())
    commands = _register_commands(services, ctx)
    if ctx.recovery.find_recovery():
        ctx.status(tr("Graphics Studio: есть несохранённые изображения — «Графика → Восстановить…»"))
    return Handle(ctx, commands)


def _register_commands(services, ctx) -> list:
    from dkpreadeditor.core.commands import Command
    from dkpreadeditor.core.schema import object_schema
    cmds = services.commands
    if cmds is None:
        return []
    size = {"type": "integer", "minimum": 1, "maximum": 100000}

    def status(_ctx, _p):
        from ..core import tiles
        return {"documents": [{"title": t.title, "path": t.path, "width": t.doc.width, "height": t.doc.height,
                               "layers": len(t.doc.layers), "modified": t.modified} for t in ctx.tabs],
                "tiles": tiles.CACHE.stats(), "recovery": len(ctx.recovery.find_recovery()),
                "isolated_open": ctx.opener.sandbox is not None}

    def export(_c, p):
        tab = ctx.current()
        if tab is None:
            raise ValueError("нет открытого изображения Graphics Studio")
        return {"ok": bool(tab.export(p.get("path")))}

    specs = [
        Command("graphics.new", "Новое изображение", lambda _c, p: bool(ctx.new_image(
            p.get("width", 1920), p.get("height", 1080), p.get("name", ""))),
            params=object_schema({"width": size, "height": size, "name": {"type": "string", "maxLength": 200}}),
            permissions={"ui"}, category="Графика"),
        Command("graphics.open", "Открыть изображение", lambda _c, p: bool(ctx.open_dialog()),
                permissions={"ui", "read"}, category="Графика"),
        Command("graphics.edit_current", "Редактировать текущее изображение",
                lambda _c, p: bool(ctx.edit_current()), permissions={"ui", "read"}, category="Графика"),
        Command("graphics.export", "Экспорт изображения", export,
                params=object_schema({"path": {"type": "string", "maxLength": 4096}}),
                permissions={"ui", "write"}, category="Графика"),
        Command("graphics.recover", "Восстановить несохранённые изображения", lambda _c, p: len(ctx.recover_dialog()),
                permissions={"ui"}, category="Графика"),
        Command("graphics.status", "Состояние Graphics Studio", status, permissions={"read"}, category="Графика"),
    ]
    out = []
    for c in specs:
        cmds.register(c)
        out.append(c.id)
    return out
