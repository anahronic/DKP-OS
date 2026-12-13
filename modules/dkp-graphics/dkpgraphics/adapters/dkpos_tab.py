"""dkpgraphics.adapters.dkpos_tab — вкладка редактора для DKP-OS (R1.2).

GraphicsTab — дочернее представление документа в штатной вкладке
оболочки DKPReadEditor (протокол TabProtocol из core/tabs.py):

* tab_kind="graphics"; path; modified; title (со «*» при изменениях);
* save()/save_as() — через штатное Ctrl+S (возврат bool — оболочка
  решает, можно ли закрывать вкладку);
* undo()/redo()/zoom() — общие действия оболочки по фактическим методам;
* close_document() — освобождение ресурсов; отказ от правок очищает
  аварийную копию (R1.3);
* modifiedChanged/statusChanged — сигналы обновления вкладки.

Автосохранение: QTimer (интервал из DKPG_AUTOSAVE_S, по умолчанию 120 с)
пишет аварийную копию через RecoveryManager — покрывает и безымянные
документы (A4/A2).  Использована та же рабочая область, что и в
автономном окне (GraphicsWorkspace).
"""
from __future__ import annotations

import os
from typing import Optional

from PySide6 import QtCore, QtWidgets

from ..io.native import RecoveryManager, load_document, save_document
from ..studio.app import GraphicsWorkspace


class GraphicsTab(QtWidgets.QWidget):
    modifiedChanged = QtCore.Signal(bool, object)   # (modified, tab)
    statusChanged = QtCore.Signal(object)          # (tab)
    tab_kind = "graphics"

    def __init__(self, host=None, path: Optional[str] = None):
        super().__init__()
        self.host = host   # главное окно DKP-OS (или None)
        self.recovery = RecoveryManager()
        self._status_msg = ""
        self.workspace = GraphicsWorkspace(
            host=None, on_modified=self._modified_changed)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.workspace)
        self.workspace.status = self.status
        # автосейв (A4/A2): копия пишется в фоне; состояние документа
        # (saved_path/dirty) не меняется (R1.3)
        interval = float(os.environ.get("DKPG_AUTOSAVE_S", "120"))
        self._autosave = QtCore.QTimer(self)
        self._autosave.setInterval(int(interval * 1000))
        self._autosave.timeout.connect(self._autosave_now)
        self._autosave.start()
        self._closing = False
        if path:
            self._load_path(path)
        else:
            self._path = None

    # ------------------------------------------------------------ протокол
    @property
    def doc(self):
        return self.workspace.doc

    @property
    def engine(self):
        return self.workspace.engine

    @property
    def path(self) -> Optional[str]:
        return self._path

    @property
    def modified(self) -> bool:
        return bool(self.doc.dirty)

    @property
    def title(self) -> str:
        name = os.path.basename(self._path) if self._path else \
            (self.doc.name or "Без имени")
        return ("*" if self.modified else "") + name

    def _modified_changed(self, dirty: bool) -> None:
        self.modifiedChanged.emit(dirty, self)
        self.statusChanged.emit(self)

    def status(self, msg: str) -> None:
        self._status_msg = msg
        if self.host is not None and hasattr(self.host, "status"):
            try:
                self.host.status(msg)
                return
            except Exception:
                pass
        self.statusChanged.emit(self)

    # ------------------------------------------------------------ загрузка
    def _load_path(self, path: str) -> None:
        from ..io import exchange
        ext = os.path.splitext(path)[1].lower()
        if ext == ".dkpg":
            doc = load_document(path)
        elif ext in (".psd", ".psb"):
            doc, _rep = exchange.import_psd(path)
        elif ext == ".ora":
            doc = exchange.import_ora(path)
        elif ext == ".svg":
            doc = exchange.import_svg(path)
        else:
            from ..io.raster import open_image
            px = open_image(path)
            doc = __import__(
                "dkpgraphics.core.document", fromlist=["Document"
                ]).Document(px.shape[1], px.shape[0],
                            name=os.path.basename(path))
            layer = doc.new_raster(os.path.basename(path))
            layer.pixels = px
        self.workspace.bind_document(doc)
        self._path = os.path.abspath(path)

    # ------------------------------------------------------------ действия
    def save(self) -> bool:
        """Сохранить проект (.dkpg).  Ошибки записи: пользователь видит
        диагностику, прежний файл цел, повтор возможен (A5).

        Если вкладка открыта из НЕ-проектного файла (PNG/PSD/ORA…),
        запись «в путь» перезаписала бы исходник байтами проекта —
        поэтому такие вкладки сохраняются как новый .dkpg (save_as).
        """
        target = self._path
        if not target or not target.lower().endswith(".dkpg"):
            return self.save_as()
        try:
            save_document(self.doc, target, engine=self.engine)
            self._path = self.doc.saved_path
            self.recovery.clear_for(self.doc)   # копия больше не нужна
            self.workspace.refresh_all()
            self.status(f"Сохранено: {target}")
            return True
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "DKP Graphics",
                f"Не удалось сохранить файл:\n{target}\n\n{type(e).__name__}"
                f": {e}\n\nПредыдущая сохранённая версия не изменена.")
            return False

    def save_as(self) -> bool:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Сохранить проект", f"{self.doc.name or 'Без имени'}.dkpg",
            "Проект DKP Graphics (*.dkpg)")
        if not path:
            return False
        try:
            save_document(self.doc, path, engine=self.engine)
            self._path = self.doc.saved_path
            self.recovery.clear_for(self.doc)
            self.workspace.refresh_all()
            self.status(f"Сохранено: {path}")
            return True
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "DKP Graphics",
                f"Не удалось сохранить файл:\n{path}\n\n{type(e).__name__}: "
                f"{e}")
            return False

    def undo(self) -> None:
        self.workspace.undo()

    def redo(self) -> None:
        self.workspace.redo()

    def zoom(self, factor: Optional[float] = None) -> None:
        if factor:
            self.workspace.canvas.zoom = max(
                0.02, min(64.0, self.workspace.canvas.zoom * factor))
        self.workspace.canvas.apply_view()

    def export_png_dialog(self) -> None:
        from ..io.raster import save_image
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Экспорт PNG", f"{self.doc.name or 'export'}.png",
            "PNG (*.png)")
        if path:
            save_image(self.workspace.render_visible(), path)
            self.status(f"Экспортировано: {path}")

    def export_lossy(self, fmt: str, path: str) -> dict:
        """Экспорт с потерями: ДО записи пользователь видит перечень
        утрачиваемых свойств (R1.4) — get_lossy_report()."""
        report = get_lossy_report(fmt, self.doc)
        if not report["accepted_hint"]:
            # явное подтверждение рисков (возврат False отменит запись)
            answer = QtWidgets.QMessageBox.question(
                self, "Экспорт с потерями",
                "Экспорт \"" + fmt + "\" утрачивает:\n  - " +
                "\n  - ".join(report["losses"]) +
                "\n\nПродолжить?",
                QtWidgets.QMessageBox.StandardButton.Yes |
                QtWidgets.QMessageBox.StandardButton.No)
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                report["cancelled"] = True
                return report
        from ..io.raster import save_image
        save_image(self.workspace.render_visible(), path)
        report["cancelled"] = False
        report["path"] = path
        return report

    # ------------------------------------------------------------ закрытие
    def discard_changes(self) -> None:
        """Отказ от правок (закрытие вкладки): аварийная копия удаляется
        (момент очистки R1.3)."""
        self.recovery.clear_for(self.doc)
        self._closing = True

    def close_document(self) -> None:
        """Протокол TabProtocol: освободить ресурсы.  Вызывается
        оболочкой ПОСЛЕ решения о сохранении (save/discard/cancel);
        при отмене закрытия не вызывается вовсе."""
        self._autosave.stop()
        if not self._closing:
            # штатное закрытие с сохранением или чистый документ — копия
            # не нужна; изменившийся несохранённый документ оставляет
            # последнюю копию для восстановления (A4)
            if not self.doc.dirty:
                self.recovery.clear_for(self.doc)
        self.workspace = None

    @property
    def current_page(self) -> int:
        """Контракт оболочки: «страница» вкладки = кадр анимации."""
        return self.workspace.current_frame

    def can_undo(self) -> bool:
        return self.engine.can_undo

    def can_redo(self) -> bool:
        return self.engine.can_redo

    def set_zoom(self, z: float) -> None:
        """Контракт оболочки: задать масштаб (проценты)."""
        self.workspace.canvas.zoom = max(0.02, min(64.0, float(z) / 100.0))
        self.workspace.canvas.apply_view()

    def export_pdf(self) -> None:
        """Контракт оболочки (Export PDF): печатный PDF с вылетами."""
        from PySide6 import QtWidgets
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Экспорт печатного PDF",
            f"{self.doc.name or 'print'}.pdf", "PDF (*.pdf)")
        if path:
            from ..io.pdfx import export_print_pdf
            export_print_pdf(self.doc, path, dpi=300)
            self.status(f"PDF сохранён: {path}")

    def status_text(self) -> str:
        """Строка состояния вкладки (контракт оболочки: как у TextDocTab)."""
        frames = self.doc.animation.get("frame_count", 1)
        kind = {"raster": "растровых", "vector": "векторных",
                "text": "текстовых", "group": "групп"}.get(
            self.workspace.active_layer_kind if hasattr(
                self.workspace, "active_layer_kind") else "raster", "")
        kinds = {}
        for l in self.doc.layers:
            if l.kind != "group_end":
                kinds[l.kind] = kinds.get(l.kind, 0) + 1
        parts = [f"{self.doc.width}×{self.doc.height}",
                 f"слоёв {len(kinds)}"]
        if frames > 1:
            parts.append(f"кадр {self.workspace.current_frame + 1}/{frames}")
        return " · ".join(parts)

    def _autosave_now(self) -> None:
        try:
            if self.doc.dirty:
                self.recovery.write_snapshot(self.doc, self.engine)
        except Exception:
            pass   # автосейв не должен ронять вкладку

    # ------------------------------------------------------------- отладка
    def screenshot(self, path: str) -> None:
        self.grab().save(path)


def get_lossy_report(fmt: str, doc) -> dict:
    """Перечень утрачиваемых свойств для формата с потерями (R1.4)."""
    fmt = fmt.lower().lstrip(".")
    losses = []
    if fmt in ("jpg", "jpeg"):
        losses = ["прозрачность (альфа-канал) — фон склеивается",
                  "точность цвета (сжатие с потерями)"]
    elif fmt == "gif":
        losses = ["градиенты (палитра ≤ 256 цветов)",
                  "прозрачность (однобитовая)"]
    elif fmt in ("png8",):
        losses = ["цвета (палитра ≤ 256)"]
    structure = []
    if fmt in ("jpg", "jpeg", "png", "gif", "webp", "bmp", "tga"):
        structure = ["структура слоёв (сливаются в композит)",
                     "обратимые фильтры (запекаются)",
                     "редактируемый текст и векторные кривые",
                     "анимация кадров (текущий кадр)"]
    if fmt == "psd":
        structure = ["редактируемая структура (экспортируется композит)"]
    return {"format": fmt, "losses": losses, "structure": structure,
            "accepted_hint": False,
            "total": len(losses) + len(structure)}
