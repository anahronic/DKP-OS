# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.adapters.dkpos_tab — вкладка Graphics Studio в DKP OS (порт ui 1.1, протокол вкладки).

* ``tab_kind="graphics"``, ``path``, ``modified``, ``title``; ``save``/``save_as``/``undo``/``redo``/``zoom``/
  ``export_pdf``; ``close_document``; ``content_revision`` — для общего автосохранения DKP OS (S-15: счётчик после
  2 мин, сохранение через 5 мин; неизменённый документ не перезаписывается).
* **Сохранить** — проект ``.dkpg`` (без потерь: слои, маски, текст, вектор, история в копии восстановления).
  Документ, открытый из PNG/JPEG/PSD/…, при первом сохранении предлагает «Сохранить как»; исходный файл байтами
  проекта не перезаписывается.
* **Сохранить как** — ``.dkpg``, ``.psd`` (послойно), ``.ora`` (послойно): для PSD/ORA до записи показывается
  перечень утрачиваемых свойств. **Экспорт** — плоские форматы (PNG, JPEG, TIFF, WebP, BMP, SVG, PDF) с
  подтверждением потерь; путь документа и признак изменений не меняются.
* Автосохранение: проект ``.dkpg`` сохраняется в свой файл; остальное — копия восстановления (черновик).
* Отключение подсистемы или аварийное закрытие: несохранённые изменения — в копии восстановления.
"""
from __future__ import annotations

import os
from typing import Optional

from PySide6 import QtCore, QtWidgets

from ..io.native import ProjectSaveError, save_document
from ..studio.app import GraphicsWorkspace
from .i18n import tr

LAYERED = {".dkpg": "Проект DKP Graphics Studio", ".psd": "Photoshop (послойно)", ".ora": "OpenRaster (послойно)"}
FLAT = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF", ".webp": "WebP",
        ".bmp": "BMP", ".svg": "SVG (растр и фигуры)", ".pdf": "PDF для печати"}


class GraphicsTab(QtWidgets.QWidget):
    modifiedChanged = QtCore.Signal(bool, object)
    statusChanged = QtCore.Signal(object)
    tab_kind = "graphics"

    def __init__(self, ctx, doc=None, engine=None, source_path: Optional[str] = None, warnings=()):
        super().__init__()
        self.ctx = ctx
        self._closing_discard = False
        self.workspace = GraphicsWorkspace(host=self, on_modified=self._modified_changed)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.workspace)
        self.source_path = os.path.abspath(source_path) if source_path else None
        if doc is not None:
            was_dirty = bool(doc.dirty)        # восстановленная копия остаётся несохранённой
            self.workspace.bind_document(doc)
            if engine is not None:
                self.workspace.set_engine(engine)
            doc.dirty = was_dirty
            self.workspace._emit_modified()
        self.warnings = list(warnings)

    # ------------------------------------------------------------ протокол вкладки
    @property
    def doc(self):
        return self.workspace.doc

    @property
    def engine(self):
        return self.workspace.engine

    @property
    def path(self) -> Optional[str]:
        return self.doc.saved_path or self.source_path

    @property
    def is_project(self) -> bool:
        return bool(self.doc.saved_path) and self.doc.saved_path.lower().endswith(".dkpg")

    @property
    def modified(self) -> bool:
        return bool(self.doc.dirty)

    @property
    def title(self) -> str:
        p = self.path
        name = os.path.basename(p) if p else (self.doc.name or tr("Без имени"))
        return ("*" if self.modified else "") + name

    def content_revision(self):
        return self.doc.edit_serial

    def _modified_changed(self, dirty: bool) -> None:
        self.modifiedChanged.emit(bool(dirty), self)
        self.statusChanged.emit(self)

    def status(self, msg: str) -> None:
        self.ctx.status(msg)

    def can_undo(self) -> bool:
        return self.engine.can_undo

    def can_redo(self) -> bool:
        return self.engine.can_redo

    def undo(self) -> None:
        self.workspace.undo()
        self._modified_changed(self.doc.dirty)

    def redo(self) -> None:
        self.workspace.redo()
        self._modified_changed(self.doc.dirty)

    def zoom(self, d=None) -> None:
        c = self.workspace.canvas
        c.zoom = 1.0 if not d else max(0.02, min(64.0, c.zoom * (1.25 if d > 0 else 0.8)))
        c.apply_view()

    @property
    def current_page(self) -> int:
        return self.workspace.current_frame

    # ------------------------------------------------------------ сохранение
    def save(self) -> bool:
        if not self.is_project:
            return self.save_as()
        return self._save_project(self.doc.saved_path)

    def _save_project(self, path: str) -> bool:
        try:
            with _busy():
                save_document(self.doc, path, engine=self.engine)
        except (ProjectSaveError, OSError) as e:
            self._error(tr("Не удалось сохранить проект. Предыдущая версия файла не изменена.") + f"\n\n{e}")
            return False
        self.ctx.recovery.clear_for(self.doc)
        self._modified_changed(self.doc.dirty)
        self.status(tr("Сохранено: ") + path)
        return True

    def save_as(self, path: Optional[str] = None) -> bool:
        if path is None:
            base = os.path.splitext(self.path or (self.doc.name or tr("Без имени")))[0]
            filters = ";;".join(f"{tr(title)} (*{ext})" for ext, title in LAYERED.items())
            path, _flt = QtWidgets.QFileDialog.getSaveFileName(self.ctx.parent(), tr("Сохранить как"),
                                                               base + ".dkpg", filters)
            if not path:
                return False
        ext = os.path.splitext(path)[1].lower()
        if ext not in LAYERED:
            path, ext = path + ".dkpg", ".dkpg"
        if ext == ".dkpg":
            return self._save_project(path)
        from ..io import exchange
        report = exchange.loss_report(self.doc, ext.lstrip("."))
        if report["losses"] and not self._confirm_losses(ext, report["losses"]):
            return False
        try:
            with _busy():
                result = exchange.export_layered(self.doc, path)
        except (OSError, ValueError) as e:
            self._error(tr("Не удалось записать файл. Предыдущая версия не изменена.") + f"\n\n{e}")
            return False
        self.status(tr("Сохранено послойно: ") + f"{path} ({result.get('layers', 0)})")
        return True

    def export(self, path: Optional[str] = None, confirm: bool = True) -> bool:
        """Экспорт в плоский формат: путь и признак изменений документа не меняются."""
        if path is None:
            base = os.path.splitext(self.path or (self.doc.name or "export"))[0]
            filters = ";;".join(f"{tr(t)} (*{e})" for e, t in FLAT.items() if e not in (".jpeg", ".tif"))
            path, _flt = QtWidgets.QFileDialog.getSaveFileName(self.ctx.parent(), tr("Экспорт"), base + ".png",
                                                               filters)
            if not path:
                return False
        ext = os.path.splitext(path)[1].lower()
        if ext not in FLAT:
            self._error(tr("Неподдерживаемый формат экспорта: ") + (ext or "—"))
            return False
        from ..io import exchange
        report = exchange.loss_report(self.doc, ext.lstrip("."))
        if confirm and report["losses"] and not self._confirm_losses(ext, report["losses"]):
            return False
        try:
            with _busy():
                exchange.export_flat(self.doc, path, frame=self.workspace.current_frame
                                     if self.doc.animation.get("frame_count", 1) > 1 else None)
        except (OSError, ValueError) as e:
            self._error(tr("Экспорт не выполнен. Предыдущая версия файла не изменена.") + f"\n\n{e}")
            return False
        self.status(tr("Экспортировано: ") + path)
        return True

    def export_pdf(self, path: Optional[str] = None) -> bool:
        if path is None:
            path, _f = QtWidgets.QFileDialog.getSaveFileName(self.ctx.parent(), tr("Экспорт печатного PDF"),
                                                             (self.doc.name or "print") + ".pdf", "PDF (*.pdf)")
            if not path:
                return False
        return self.export(path if path.lower().endswith(".pdf") else path + ".pdf", confirm=False)

    def _confirm_losses(self, ext, losses) -> bool:
        text = tr("При записи в этот формат будут утрачены:") + "\n  • " + "\n  • ".join(tr(x) for x in losses) + \
            "\n\n" + tr("Продолжить?")
        r = QtWidgets.QMessageBox.question(self.ctx.parent(), "DKP Graphics Studio", text)
        return r == QtWidgets.QMessageBox.StandardButton.Yes

    def _error(self, text: str) -> None:
        QtWidgets.QMessageBox.critical(self.ctx.parent(), "DKP Graphics Studio", text)

    # ------------------------------------------------------------ автосохранение и восстановление
    def autosave_now(self):
        """Для общего автосохранения DKP OS: ``("saved"|"drafted"|"failed", причина)``."""
        if not self.modified:
            return "skipped", tr("нет несохранённых изменений")
        if self.is_project and os.path.isfile(self.doc.saved_path):
            try:
                save_document(self.doc, self.doc.saved_path, engine=self.engine)
                self.ctx.recovery.clear_for(self.doc)
                self._modified_changed(self.doc.dirty)
                return "saved", ""
            except (ProjectSaveError, OSError) as e:
                return "failed", str(e)
        try:
            self.ctx.recovery.write_snapshot(self.doc, self.engine)
        except (ProjectSaveError, OSError) as e:
            return "failed", str(e)
        return "drafted", tr("документ ещё не сохранён как проект .dkpg — записана копия восстановления")

    def emergency_snapshot(self) -> Optional[str]:
        try:
            return self.ctx.recovery.write_snapshot(self.doc, self.engine)
        except Exception:       # noqa: BLE001 — копия не должна мешать закрытию
            return None

    def discard_changes(self) -> None:
        """Пользователь отказался от изменений при закрытии: копия восстановления не нужна."""
        self._closing_discard = True

    def close_document(self) -> None:
        if self._closing_discard or not self.doc.dirty:
            self.ctx.recovery.clear_for(self.doc)
        elif self.doc.dirty:
            self.emergency_snapshot()
        self.ctx.forget(self)


class _busy:
    def __enter__(self):
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)

    def __exit__(self, *exc):
        QtWidgets.QApplication.restoreOverrideCursor()
        return False
