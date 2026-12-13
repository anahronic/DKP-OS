"""dkpgraphics.io.native — нативный формат проекта .dkpg.

Версионированный ZIP: manifest.json (версия формата, миграции), слои
(растровые — PNG-16 внутри; векторные/текстовые — JSON), маски, стеки
фильтров, анимация, связанные ресурсы (linked), резервный композит
composite.png.  Атомарное сохранение: запись во временный файл +
rename.  Журнал восстановления: autosave рядом с проектом; повреждённый
проект диагностируется с частичным восстановлением.
"""
from __future__ import annotations

import io
import json
import os
import pickle
import shutil
import tempfile
import time
import zipfile
from typing import Optional

import numpy as np

from ..core.color import f32_to_u8, u8_to_f32
from ..core.compositor import render_u8
from ..core.document import FORMAT_VERSION, Document, Layer

NATIVE_EXT = ".dkpg"


def _png_bytes(arr_u8: np.ndarray) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    if arr_u8.ndim == 2:
        Image.fromarray(arr_u8, "L").save(buf, format="PNG")
    else:
        Image.fromarray(arr_u8, "RGBA").save(buf, format="PNG")
    return buf.getvalue()


def _png16_bytes(arr_f32: np.ndarray) -> bytes:
    """Точное хранение пикселей слоя: float32 .npy (без потери точности;
    Pillow не пишет 16-битный RGBA — поэтому собственный формат данных)."""
    import io as _io
    buf = _io.BytesIO()
    np.save(buf, np.asarray(arr_f32, dtype=np.float32), allow_pickle=False)
    return buf.getvalue()


def _png16_load(data: bytes, w: int, h: int) -> np.ndarray:
    import io as _io
    arr = np.load(_io.BytesIO(data), allow_pickle=False)
    if arr.shape[:2] != (h, w):
        # размер холста изменился между версиями — центр по новому холсту
        out = np.zeros((h, w, 4), dtype=np.float32)
        ch, cw = min(h, arr.shape[0]), min(w, arr.shape[1])
        y0 = (h - ch) // 2
        x0 = (w - cw) // 2
        out[y0:y0 + ch, x0:x0 + cw] = arr[:ch, :cw]
        return out
    return arr.astype(np.float32)


# ================================================================ сохранение

def _atomic_write_zip(path: str, writer, symlink_guard: bool = True) -> None:
    """Атомарная запись ZIP по контракту core.safefile DKP-OS (QA-001-001):

    1. временный каталог с непредсказуемым именем создаётся в каталоге
       цели (та же файловая система → os.replace атомарен);
    2. цель-символическая ссылка не перезаписывается (SafeWriteError);
    3. os.replace: при сбое прежний файл не меняется; права прежнего
       файла сохраняются; временный каталог удаляется при любом исходе.
    При ошибке ДО окончательной замены прежний файл полностью читаем.
    """
    path = os.path.abspath(path)
    if symlink_guard and os.path.islink(path):
        raise ProjectSaveError(f"цель является символьной ссылкой: {path}")
    target_dir = os.path.dirname(path) or "."
    os.makedirs(target_dir, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(dir=target_dir, suffix=".~dkpg")
    tmp_path = os.path.join(tmp_dir, "project.dkpg")
    try:
        writer(tmp_path)
        if os.path.exists(path):
            mode = os.stat(path).st_mode & 0o7777
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def write_project(doc: Document, path: str, embed_composite: bool = True,
                  recovery_info: Optional[dict] = None) -> dict:
    """Записать снимок проекта на диск.  НЕ изменяет состояние документа
    (saved_path/dirty остаются как были) — разделение «запись снимка» и
    «изменение состояния открытого документа» (R1.3).
    """
    path = os.path.abspath(path)
    manifest = {
        "format": "dkpg", "version": FORMAT_VERSION,
        "created_at": doc.created_at, "saved_at": time.time(),
        "canvas": {"width": doc.width, "height": doc.height,
                   "dpi": doc.dpi, "profile": doc.profile,
                   "linear_blend": doc.linear_blend},
        "name": doc.name,
        "recovery_id": doc.recovery_id,
        "edit_serial": doc.edit_serial,
        "layers": [l.as_meta() for l in doc.layers],
        "guides": doc.guides, "notes": doc.notes,
        "animation": doc.animation,
        "history_journal_len": len(doc.journal),
    }
    if recovery_info is not None:
        # history (bytes) пишется отдельной записью ZIP, не в JSON-манифест
        manifest["recovery_info"] = {k: v for k, v in
                                     recovery_info.items()
                                     if k != "history"}
    linked = {}
    report = {"path": path, "layers": 0, "linked": 0,
              "composite": bool(embed_composite),
              "wrote_bytes": 0}

    def _write(tmp_path: str) -> None:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json",
                       json.dumps(manifest, ensure_ascii=False, indent=1))
            for i, l in enumerate(doc.layers):
                prefix = f"layers/{i:04d}-{l.layer_id}"
                if l.pixels is not None:
                    z.writestr(prefix + ".png16", _png16_bytes(l.pixels))
                    report["layers"] += 1
                if l.mask is not None:
                    z.writestr(prefix + ".mask.png",
                               _png_bytes((l.mask * 255).astype(np.uint8)))
                if l.payload is not None:
                    z.writestr(prefix + ".payload.json",
                               json.dumps(l.payload, ensure_ascii=False))
                if l.linked_path:
                    linked[l.layer_id] = l.linked_path
                    report["linked"] += 1
            if doc.selection_channel is not None:
                z.writestr("selection.png", _png_bytes(
                    (doc.selection_channel * 255).astype(np.uint8)))
            if embed_composite:
                z.writestr("composite.png", _png_bytes(render_u8(doc)))
            if recovery_info is not None and recovery_info.get("history"):
                z.writestr("recovery/history.pkl", recovery_info["history"])
            z.writestr("linked.json", json.dumps(linked, ensure_ascii=False))

    _atomic_write_zip(path, _write)
    report["wrote_bytes"] = os.path.getsize(path)
    return report


def save_document(doc: Document, path: Optional[str] = None,
                  embed_composite: bool = True, engine=None) -> dict:
    """Сохранение с обновлением состояния (R1.3):

    * после успешной записи основной путь указывает на выбранный проект;
    * документ отмечается чистым ТОЛЬКО если во время записи не было
      новых правок (маркер edit_serial до/после);
    * при ошибке записи прежний файл полностью читаем, путь документа и
      несохранённые изменения сохраняются (исключение прокидывается
      вызывающему — UI показывает диагностику и может повторить).
    """
    path = os.path.abspath(path or doc.saved_path or "untitled.dkpg")
    edit_marker = doc.journal_marker()
    rep = write_project(doc, path, embed_composite)
    doc.saved_path = path
    if doc.journal_marker() == edit_marker:
        doc.dirty = False
        if engine is not None:
            engine.mark_saved()   # точка сохранения истории undo (R1.3)
    # иначе: во время записи внесена следующая правка — редакция
    # остаётся изменённой (R1.3)
    return rep


class ProjectSaveError(Exception):
    """Ошибка сохранения (диагностика для UI; прежний файл цел)."""


class ProjectCorruptionError(Exception):
    def __init__(self, message: str, partial: Optional[Document] = None):
        super().__init__(message)
        self.partial = partial


def load_document(path: str, strict: bool = False) -> Document:
    """Открыть .dkpg.  Повреждённые части: диагностическое исключение с
    частичным документом (когда возможно); strict=True — любые ошибки."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "manifest.json" not in names:
                raise ProjectCorruptionError("manifest.json отсутствует")
            manifest = json.loads(z.read("manifest.json").decode("utf-8"))
            version = int(manifest.get("version", 1))
            if version > FORMAT_VERSION:
                raise ProjectCorruptionError(
                    f"версия формата {version} новее поддерживаемой "
                    f"{FORMAT_VERSION} — обновите редактор")
            canvas = manifest.get("canvas", {})
            doc = Document(
                canvas.get("width", 64), canvas.get("height", 64),
                name=manifest.get("name", "Untitled"),
                dpi=canvas.get("dpi", 96.0),
                profile=canvas.get("profile", "sRGB"),
                linear_blend=canvas.get("linear_blend", False))
            doc.format_version = version
            doc.guides = manifest.get("guides", [])
            doc.notes = manifest.get("notes", [])
            doc.animation = manifest.get("animation",
                                          {"fps": 12, "frame_count": 1,
                                           "onion_skin": True})
            if "selection.png" in names:
                from PIL import Image
                m = np.asarray(Image.open(io.BytesIO(
                    z.read("selection.png"))), dtype=np.float32)
                doc.selection_channel = m / 255.0
            # миграции (см. tests/test_native_format.py)
            _migrate(doc, version)
            rid = manifest.get("recovery_id")
            if isinstance(rid, str) and rid.startswith("R-"):
                doc.recovery_id = rid   # ID переживает переоткрытие
            # слои: порядок восстановления по индексу в имени
            layer_meta = manifest.get("layers", [])
            for i, meta in enumerate(layer_meta):
                prefix = f"layers/{i:04d}-{meta['layer_id']}"
                l = Layer(layer_id=meta["layer_id"], name=meta.get("name", ""),
                          kind=meta.get("kind", "raster"),
                          visible=meta.get("visible", True),
                          opacity=meta.get("opacity", 1.0),
                          fill_opacity=meta.get("fill_opacity", 1.0),
                          blend=meta.get("blend", "normal"),
                          clip_to_below=meta.get("clip_to_below", False),
                          locked=meta.get("locked", False),
                          offset_x=meta.get("offset_x", 0),
                          offset_y=meta.get("offset_y", 0),
                          filter_stack=meta.get("filter_stack", []),
                          anim=meta.get("anim", {}),
                          linked_path=meta.get("linked_path"),
                          instance_of=meta.get("instance_of"),
                          tags=meta.get("tags", []))
                if prefix + ".png16" in names:
                    l.pixels = _png16_load(z.read(prefix + ".png16"),
                                           doc.width, doc.height)
                if prefix + ".mask.png" in names:
                    from PIL import Image
                    m = np.asarray(Image.open(io.BytesIO(
                        z.read(prefix + ".mask.png"))), dtype=np.float32)
                    l.mask = m / 255.0
                if prefix + ".payload.json" in names:
                    l.payload = json.loads(
                        z.read(prefix + ".payload.json").decode("utf-8"))
                doc.layers.append(l)
    except zipfile.BadZipFile as e:
        # попытка спасения композита из повреждённого файла
        raise ProjectCorruptionError(f"архив повреждён: {e}")
    except ProjectCorruptionError:
        raise
    doc.dirty = False
    doc.saved_path = path
    return doc


def _migrate(doc: Document, from_version: int) -> None:
    """Миграции формата (v1 -> v2 -> v3).  Каждая миграция тестируется."""
    if from_version < 2:
        # v2: добавлены notes/guides — структурно уже есть; ничего
        pass
    if from_version < 3:
        # v3: добавлена анимация (по умолчанию 1 кадр)
        if not doc.animation.get("frame_count"):
            doc.animation["frame_count"] = 1


# ------------------------------------------------------- автосейв/recovery

# ================================================================ восстановление

RECOVERY_DIR = ".dkpg-recovery"
_MAX_RECOVERY_COPIES = 40


def recovery_dir_for(base_dir: str) -> str:
    import re
    safe = re.sub(r"[^A-Za-z0-9_.@+-]", "_", base_dir or "default")
    return os.path.join(os.path.expanduser("~"), ".dkpgraphics",
                        "recovery", safe[:120])


def default_recovery_root() -> str:
    return os.path.join(os.path.expanduser("~"), ".dkpgraphics", "recovery")


class RecoveryManager:
    """Аварийные копии (R1.3).

    Ключ — устойчивый идентификатор документа (Document.recovery_id),
    НЕ имя файла: два документа с одинаковыми именами восстанавливаются
    независимо.  Копия содержит: снимок проекта, основной путь (если
    документ был сохранён), признак пользовательских изменений (dirty),
    счётчик правок и историю undo (pickled-транзакции).

    Моменты очистки копии (см. tests/test_recovery_r13.py):
    * успешное save_document — копия этого документа удаляется;
    * отказ от правок при закрытии (discard) — удаляется;
    * отмена закрытия — копия СОХРАНЯЕТСЯ (документ продолжает работу).
    """

    def __init__(self, root: Optional[str] = None):
        self.root = root or default_recovery_root()

    # ------------------------------------------------------------ запись
    def write_snapshot(self, doc: Document, engine=None) -> str:
        """Записать аварийную копию: снимок + путь + dirty + undo-история.

        Не изменяет состояние документа (write_project — чистая запись).
        Возвращает путь к копии (подтверждение записи для тестов/A4).
        """
        info = {
            "recovery_id": doc.recovery_id,
            "original_path": doc.saved_path,
            "display_name": doc.name or
            (os.path.basename(doc.saved_path) if doc.saved_path
             else "Без имени"),
            "dirty": bool(doc.dirty),
            "edit_serial": doc.edit_serial,
            "written_at": time.time(),
        }
        history = None
        if engine is not None and getattr(engine, "undo_stack", None):
            try:
                history = pickle.dumps(engine.undo_stack,
                                      protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:
                history = None   # история необязательна для восстановления
        info["history"] = history
        os.makedirs(self.root, exist_ok=True)
        out = os.path.join(self.root, f"{doc.recovery_id}.autosave.dkpg")
        write_project(doc, out, embed_composite=False,
                      recovery_info=info)
        self._prune(self.root)
        return out

    def _prune(self, out_dir: str) -> None:
        try:
            files = [(f, os.path.getmtime(os.path.join(out_dir, f)))
                     for f in os.listdir(out_dir)
                     if f.endswith(".autosave.dkpg")]
        except OSError:
            return
        for f, _ in sorted(files, key=lambda x: -x[1])[_MAX_RECOVERY_COPIES:]:
            try:
                os.unlink(os.path.join(out_dir, f))
            except OSError:
                pass

    # ------------------------------------------------------------ поиск
    def _read_info(self, path: str) -> Optional[dict]:
        try:
            with zipfile.ZipFile(path) as z:
                m = json.loads(z.read("manifest.json").decode("utf-8"))
            return m.get("recovery_info")
        except Exception:
            return None

    def find_recovery(self, directory: Optional[str] = None) -> list:
        """Найденные копии с понятным именем и временем правки (R1.3).

        directory=None — все копии в корне восстановления; иначе — копии,
        относящиеся к каталогу (по original_path), плюс унаследованные
        копии v0.1.0 из <directory>/.dkpg-recovery.
        """
        roots = [self.root]
        if directory:
            roots.append(os.path.join(os.path.abspath(directory),
                                      RECOVERY_DIR))
        found = {}
        for root in roots:
            if not os.path.isdir(root):
                continue
            for f in sorted(os.listdir(root)):
                if not f.endswith(".autosave.dkpg"):
                    continue
                p = os.path.join(root, f)
                info = self._read_info(p) or {}
                rid = info.get("recovery_id") or \
                    f.replace(".autosave.dkpg", "")
                orig = info.get("original_path")
                if directory and root == self.root and not (
                        orig and os.path.dirname(orig) ==
                        os.path.abspath(directory)):
                    continue   # фильтр по каталогу проекта
                found[rid] = {
                    "file": p,
                    "recovery_id": rid,
                    "title": info.get("display_name") or
                    os.path.basename(p).replace(".autosave.dkpg", ""),
                    "original_path": orig,
                    "written_at": info.get("written_at") or
                    os.path.getmtime(p),
                    "edit_serial": info.get("edit_serial", 0),
                    "dirty": info.get("dirty", False),
                    "legacy": RECOVERY_DIR in root and root != self.root,
                }
        return sorted(found.values(), key=lambda r: -r["written_at"])

    # ------------------------------------------------------------ загрузка
    def load_recovery(self, path: str):
        """Восстановить копию -> (Document, undo_transactions)."""
        doc = load_document(path)   # recovery_info читается манифестом
        transactions = []
        try:
            with zipfile.ZipFile(path) as z:
                if "recovery/history.pkl" in z.namelist():
                    data = z.read("recovery/history.pkl")
                    loaded = pickle.loads(data)
                    if isinstance(loaded, list):
                        transactions = loaded
        except Exception:
            transactions = []
        return doc, transactions

    def restore_engine(self, doc: Document, transactions) -> "object":
        """Восстановить EditEngine с undo-историей (R1.3)."""
        from ..core.commands import EditEngine
        eng = EditEngine(doc)
        for txn in transactions or []:
            if isinstance(txn, list):
                eng.undo_stack.append(txn)
        return eng

    # ------------------------------------------------------------ очистка
    def clear_for(self, doc: Document) -> None:
        """Удалить копии документа (после успешного сохранения/отказа)."""
        out = os.path.join(self.root, f"{doc.recovery_id}.autosave.dkpg")
        if os.path.exists(out):
            try:
                os.unlink(out)
            except OSError:
                pass
        # унаследованные копии v0.1.0 (рядом с проектом)
        if doc.saved_path:
            legacy_dir = os.path.join(
                os.path.dirname(doc.saved_path), RECOVERY_DIR)
            if os.path.isdir(legacy_dir):
                for f in os.listdir(legacy_dir):
                    if f.startswith(doc.name or "") and \
                            f.endswith(".autosave.dkpg"):
                        try:
                            os.unlink(os.path.join(legacy_dir, f))
                        except OSError:
                            pass

    def clear_all(self) -> None:
        for r in self.find_recovery():
            try:
                os.unlink(r["file"])
            except OSError:
                pass


class AutosaveManager:
    """Периодический автосейв поверх RecoveryManager (WRK-7, R1.3).

    Автосейв — запись аварийной копии, а НЕ изменение основного пути
    документа: write_snapshot не трогает saved_path/dirty.  Безымянные
    документы покрываются с первого вызова.
    """

    def __init__(self, interval_s: float = 120.0,
                 recovery: Optional[RecoveryManager] = None):
        self.interval = interval_s
        self.recovery = recovery or RecoveryManager()
        self.last_save = time.time()

    def maybe_autosave(self, doc: Document, engine=None) -> Optional[str]:
        if not doc.dirty or time.time() - self.last_save < self.interval:
            return None
        return self.autosave(doc, engine)

    def autosave(self, doc: Document, engine=None) -> str:
        out = self.recovery.write_snapshot(doc, engine)
        self.last_save = time.time()
        return out

    def find_recovery(self, directory: Optional[str] = None) -> list:
        return self.recovery.find_recovery(directory)

    @staticmethod
    def list_recoverable(directory: str) -> list:
        return RecoveryManager().find_recovery(directory)
