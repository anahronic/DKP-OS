# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.core.automation — действия, пакетная обработка, dry run
(AUT).  Скриптовый API редактора (sdk) — здесь же: единый набор правок
применим из UI (запись действий), из скрипта и из CLI.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from ..core.document import Document, Layer
from ..io.native import load_document, save_document


class BatchError(Exception):
    pass


@dataclass
class BatchTask:
    kind: str                     # open | action | export | save | close
    params: dict = field(default_factory=dict)

    def describe(self) -> str:
        return f"{self.kind}: {json.dumps(self.params, ensure_ascii=False)[:80]}"


class BatchQueue:
    """Очередь пакетной обработки с dry run и предсказуемым повтором
    (контроль AUT): отмена сохраняет только завершённые результаты."""

    def __init__(self, name: str = "batch"):
        self.name = name
        self.tasks: List[BatchTask] = []
        self.results: List[dict] = []
        self.on_progress: Optional[Callable] = None
        self.cancel_requested = False

    def add(self, task: BatchTask) -> "BatchQueue":
        self.tasks.append(task)
        return self

    def open(self, path: str) -> "BatchQueue":
        return self.add(BatchTask("open", {"path": path}))

    def action(self, action_name: str, params: Optional[dict] = None
               ) -> "BatchQueue":
        return self.add(BatchTask("action",
                                 {"action": action_name,
                                  "params": params or {}}))

    def export(self, out_path: str, fmt: str = "png",
               quality: int = 92) -> "BatchQueue":
        return self.add(BatchTask("export", {"out": out_path, "fmt": fmt,
                                             "quality": quality}))

    def save(self, path: Optional[str] = None) -> "BatchQueue":
        return self.add(BatchTask("save", {"path": path}))

    def close(self) -> "BatchQueue":
        return self.add(BatchTask("close", {}))

    # ---------------------------------------------------------------- run
    def dry_run(self) -> List[str]:
        """Проверить очередь без выполнения: валидация путей/действий."""
        out = []
        doc: Optional[Document] = None
        for t in self.tasks:
            if t.kind == "open":
                if not os.path.exists(t.params["path"]):
                    out.append(f"FAIL open: {t.params['path']} не найден")
                else:
                    out.append(f"ok open: {t.params['path']}")
                    doc = "pending"
            elif t.kind == "action":
                if not ACTIONS.get(t.params["action"]):
                    out.append(f"FAIL action: неизвестное действие "
                               f"{t.params['action']}")
                else:
                    out.append(f"ok action: {t.params['action']}")
            elif t.kind == "export":
                out.append(f"ok export: {t.params['out']}")
            elif t.kind == "save":
                out.append(f"ok save: {t.params.get('path') or '(проект)'}")
            elif t.kind == "close":
                doc = None
                out.append("ok close")
        return out

    def run(self, engine_factory=None) -> dict:
        """Выполнить очередь.  Отмена: только завершённые результаты
        сохраняются, повторный запуск предсказуем (детерминированные
        действия)."""
        from .automation import run_action   # локальный импорт ниже
        started = time.time()
        doc: Optional[Document] = None
        engine = None
        completed = 0
        for t in self.tasks:
            if self.cancel_requested:
                self.results.append({"task": t.describe(), "skipped": True})
                continue
            try:
                if t.kind == "open":
                    doc = load_document(t.params["path"])
                    if engine_factory:
                        engine = engine_factory(doc)
                    self.results.append(
                        {"task": t.describe(), "ok": True,
                         "layers": len(doc.layers)})
                elif t.kind == "action":
                    if doc is None:
                        raise BatchError("нет открытого документа")
                    act = ACTIONS.get(t.params["action"])
                    if act is None:
                        raise BatchError(
                            f"неизвестное действие {t.params['action']}")
                    act(doc, engine, t.params.get("params", {}))
                    self.results.append({"task": t.describe(), "ok": True})
                elif t.kind == "export":
                    if doc is None:
                        raise BatchError("нет открытого документа")
                    out = t.params["out"]
                    if t.params.get("fmt") == "png":
                        from ..core.compositor import render_u8
                        from ..io.raster import save_image
                        save_image(render_u8(doc), out,
                                   quality=t.params.get("quality", 92))
                    elif t.params.get("fmt") == "dkpg":
                        save_document(doc, out)
                    else:
                        from ..core.compositor import render_u8
                        from ..io.raster import save_image
                        save_image(render_u8(doc), out)
                    self.results.append({"task": t.describe(), "ok": True,
                                         "file": out})
                elif t.kind == "save":
                    if doc is None:
                        raise BatchError("нет открытого документа")
                    p = save_document(doc, t.params["path"] or
                                       (doc.saved_path or "batch.dkpg"))
                    self.results.append({"task": t.describe(), "ok": True,
                                         "saved": p["path"]})
                elif t.kind == "close":
                    doc = None
                    self.results.append({"task": t.describe(), "ok": True})
                completed += 1
            except Exception as e:
                self.results.append({"task": t.describe(), "error": str(e)})
            if self.on_progress:
                self.on_progress(completed, len(self.tasks))
        return {"queue": self.name, "completed": completed,
                "total": len(self.tasks),
                "cancelled": self.cancel_requested,
                "elapsed_s": round(time.time() - started, 3),
                "results": self.results}


# ------------------------------------------------------------- действия

def run_action(doc: Document, engine, name: str, params: dict) -> None:
    """Выполнить именованное действие (единый реестр для UI/скриптов/CLI)."""
    act = ACTIONS.get(name)
    if act is None:
        raise KeyError(f"неизвестное действие: {name}")
    act(doc, engine, params)


def _act_resize(doc, engine, p):
    doc.resize_canvas(p["width"], p["height"],
                      anchor=p.get("anchor", "center"))


def _act_auto_levels(doc, engine, p):
    from ..core.filters import op_levels
    for l in doc.layers:
        if l.kind == "raster" and l.pixels is not None and l.visible:
            l.filter_stack.append({"op": "levels", "enabled": True,
                                   "params": {"in_black": 10, "in_white": 245,
                                              "gamma": 1.0}})


def _act_exposure(doc, engine, p):
    for l in doc.layers:
        if l.kind == "raster" and l.pixels is not None and l.visible:
            l.filter_stack.append({"op": "exposure", "enabled": True,
                                   "params": {"stops":
                                              p.get("stops", 0.5)}})


def _act_sharpen(doc, engine, p):
    for l in doc.layers:
        if l.kind == "raster" and l.pixels is not None and l.visible:
            l.filter_stack.append({"op": "unsharp_mask", "enabled": True,
                                   "params": {"amount":
                                              p.get("amount", 1.0)}})


def _act_watermark(doc, engine, p):
    from ..core.text import make_text_payload
    from ..core.document import Layer
    wm = Layer(layer_id=f"WM-{len(doc.layers)}", kind="text",
               name="Водяной знак",
               payload=make_text_payload(
                   p.get("text", "© DKP Studio"),
                   size=p.get("size", 32), color=(1, 1, 1, 0.7)))
    wm.offset_x = p.get("x", 24)
    wm.offset_y = p.get("y", doc.height - 80)
    doc.add_layer(wm)


def _act_export_png(doc, engine, p):
    from ..core.compositor import render_u8
    from ..io.raster import save_image
    save_image(render_u8(doc), p["out"],
               quality=p.get("quality", 92))


ACTIONS = {
    "resize": _act_resize,
    "auto_levels": _act_auto_levels,
    "exposure": _act_exposure,
    "sharpen": _act_sharpen,
    "watermark": _act_watermark,
    "export_png": _act_export_png,
}
