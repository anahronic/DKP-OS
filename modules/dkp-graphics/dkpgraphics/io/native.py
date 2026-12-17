# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.native — нативный формат проекта .dkpg (версия 4, DKP OS).

ZIP-архив:

* ``manifest.json`` — версия формата, холст, слои (атрибуты, векторное/текстовое содержимое, стеки фильтров,
  анимация, ссылки на тайлы пикселей и масок), направляющие, заметки, необязательные сведения
  восстановления и история правок;
* ``tiles/<sha256>.npy`` — тайлы 256×256 (float32, NPY без pickle), адресация по содержимому: одинаковые тайлы
  хранятся один раз; тайлы сплошного цвета — значением в манифесте, пустые — не хранятся;
* ``composite.png`` (до 16 Мпикс) и ``preview.png`` — готовое изображение для других программ (не читаются).

Безопасность (S-30 C2, GS-07): **pickle не используется ни при записи, ни при чтении**. История правок —
типизированный JSON (только операции ``layer_change``, ``add_layer``, ``remove_layer``) со ссылками на тайлы.
Чтение недоверенного файла: пределы числа и размера записей, суммы распакованных данных; имена записей — по
списку допустимых; заголовок NPY проверяется до выделения памяти (тип float32, форма тайла), значения —
конечные, SHA-256 содержимого — совпадает с именем; манифест — строгая проверка схемы (типы, конечные числа,
допустимые режимы смешивания и фильтры, пределы холста, числа слоёв и смещений). Связанные ресурсы не
открываются автоматически (только относительный путь внутри папки проекта по действию пользователя).
Старые форматы v1–v3 читаются с теми же проверками; ``recovery/history.pkl`` старых аварийных копий **не
исполняется**: документ открывается без истории с предупреждением.

Запись атомарная (``io/atomic``): при ошибке прежний файл не изменяется.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import time
import zipfile
import zlib
from typing import Optional

import numpy as np

from ..core.color import BLEND_MODES, f32_to_u8
from ..core.document import FORMAT_VERSION, Document, Layer
from ..core.tiles import TILE, Tile, TiledImage
from .limits import (MAX_ARCHIVE_BYTES, MAX_ENTRY_BYTES, MAX_JSON_BYTES, MAX_LAYERS, MAX_OFFSET, UnsafeInput,
                     check_canvas, check_finite, check_int)

NATIVE_EXT = ".dkpg"
COMPOSITE_MAX_PIXELS = 16_000_000
HISTORY_VERSION = 1
MAX_HISTORY_TXNS = 200
MAX_ENTRIES = 200_000
LAYER_KINDS = frozenset({"raster", "vector", "text", "group", "group_end", "adjustment"})
_SHA = re.compile(r"^[0-9a-f]{64}$")
_LAYER_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_TILE_NAME = re.compile(r"^tiles/([0-9a-f]{64})\.npy$")
_LEGACY_LAYER = re.compile(r"^layers/(\d{4})-([A-Za-z0-9_.:-]{1,64})\.(png16|mask\.png|payload\.json)$")
_ALLOWED_NAMES = re.compile(r"^(manifest\.json|composite\.png|preview\.png|selection\.png|linked\.json|"
                            r"recovery/history\.pkl|tiles/[0-9a-f]{64}\.npy|"
                            r"layers/\d{4}-[A-Za-z0-9_.:-]{1,64}\.(png16|mask\.png|payload\.json))$")
_LAYER_ATTRS_JSON = ("name", "kind", "visible", "opacity", "fill_opacity", "blend", "clip_to_below", "locked",
                     "mask_enabled", "offset_x", "offset_y", "payload", "filter_stack", "anim", "linked_path",
                     "instance_of", "tags")
_SNAP_KEYS = ("pixels", "mask", "visible", "opacity", "blend", "name", "offset_x", "offset_y", "filter_stack",
              "payload", "locked", "clip_to_below", "fill_opacity")


class ProjectSaveError(Exception):
    """Ошибка сохранения (диагностика для UI; прежний файл цел)."""


class ProjectCorruptionError(Exception):
    def __init__(self, message: str, partial: Optional[Document] = None):
        super().__init__(message)
        self.partial = partial


# Ошибки модуля zipfile на испорченном архиве, кроме BadZipFile (S-30 C7, фаззинг): повреждённый поток deflate,
# неподдерживаемая версия или метод сжатия, обрезанные данные.
_ARCHIVE_ERRORS = (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError)


def _str_in(value, allowed) -> bool:
    """Значение — строка из допустимого набора (список или словарь в JSON не хешируются)."""
    return isinstance(value, str) and value in allowed


# ================================================================ запись

class _TileWriter:
    """Тайлы в архив: один раз на содержимое (адрес — SHA-256 байтов NPY)."""

    def __init__(self, zf: zipfile.ZipFile):
        self.zf = zf
        self.by_tile_id: dict = {}
        self.written: set = set()

    def ref(self, tile: Tile):
        if tile.const is not None:
            return {"const": list(tile.const)}
        sha = self.by_tile_id.get(tile.id)
        if sha is None:
            buf = io.BytesIO()
            np.save(buf, np.ascontiguousarray(tile.data(), dtype=np.float32), allow_pickle=False)
            data = buf.getvalue()
            sha = hashlib.sha256(data).hexdigest()
            if sha not in self.written:
                self.zf.writestr(f"tiles/{sha}.npy", data)
                self.written.add(sha)
            self.by_tile_id[tile.id] = sha
        return sha

    def image(self, img: Optional[TiledImage]):
        if img is None:
            return None
        return {"w": img.width, "h": img.height, "c": img.channels,
                "tiles": [[tx, ty, self.ref(img.tile(tx, ty))] for tx, ty in sorted(img.tile_keys())]}


def _layer_meta(layer: Layer, tw: _TileWriter) -> dict:
    d = {"layer_id": layer.layer_id}
    for k in _LAYER_ATTRS_JSON:
        d[k] = getattr(layer, k, None)
    d["pixels"] = tw.image(layer.pixels)
    d["mask"] = tw.image(layer.mask)
    return d


def _history_json(engine, tw: _TileWriter) -> Optional[dict]:
    """Стек отмены/повтора — типизированный JSON (без pickle); тайлы — ссылки на общий набор."""
    if engine is None:
        return None

    def attrs(d):
        out = {}
        for k, v in (d or {}).items():
            if k in ("pixels", "mask"):
                out[k] = tw.image(v)
            elif k in _SNAP_KEYS:
                out[k] = v
        return out

    def cmd_json(cmd):
        if cmd.op == "layer_change":
            return {"op": "layer_change", "layer_id": cmd.params["layer_id"], "before": attrs(cmd._before),
                    "after": attrs(getattr(cmd, "_after", None))}
        if cmd.op == "add_layer":
            return {"op": "add_layer", "layer": _layer_meta(cmd.params["layer"], tw), "index": cmd.params["index"]}
        if cmd.op == "remove_layer":
            b = cmd._before or {}
            lay = b.get("layer")
            return {"op": "remove_layer", "layer_id": cmd.params["layer_id"],
                    "layer": _layer_meta(lay, tw) if lay is not None else None, "index": b.get("index")}
        raise ValueError(f"операция истории {cmd.op!r} не сериализуется")

    try:
        return {"version": HISTORY_VERSION,
                "undo": [[cmd_json(c) for c in txn] for txn in engine.undo_stack[-MAX_HISTORY_TXNS:]],
                "redo": [[cmd_json(c) for c in txn] for txn in engine.redo_stack[-MAX_HISTORY_TXNS:]],
                "saved_depth": int(getattr(engine, "_saved_depth", 0))}
    except (KeyError, ValueError, AttributeError):
        return None                                  # история необязательна для восстановления


def write_project(doc: Document, path: str, embed_composite: bool = True,
                  recovery_info: Optional[dict] = None, engine=None) -> dict:
    """Записать снимок проекта (атомарно). Не изменяет состояние документа (saved_path/dirty)."""
    from .atomic import write_atomic
    path = os.path.abspath(path)
    report = {"path": path, "layers": 0, "linked": 0, "composite": False, "tiles": 0, "wrote_bytes": 0,
              "history": False}

    def _write(tmp_path: str) -> None:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            tw = _TileWriter(z)
            layers = []
            for l in doc.layers:
                layers.append(_layer_meta(l, tw))
                if l.pixels is not None:
                    report["layers"] += 1
                if l.linked_path:
                    report["linked"] += 1
            sel = doc.selection_channel
            manifest = {
                "format": "dkpg", "version": FORMAT_VERSION, "generator": "DKP Graphics Studio",
                "created_at": doc.created_at, "saved_at": time.time(),
                "canvas": {"width": doc.width, "height": doc.height, "dpi": doc.dpi, "profile": doc.profile,
                           "linear_blend": doc.linear_blend},
                "name": doc.name, "recovery_id": doc.recovery_id, "edit_serial": doc.edit_serial,
                "layers": layers, "guides": doc.guides, "notes": doc.notes, "animation": doc.animation,
                "selection": tw.image(TiledImage.from_dense(np.asarray(sel, dtype=np.float32)))
                if sel is not None else None,
            }
            history = _history_json(engine, tw) if recovery_info is not None else None
            if recovery_info is not None:
                manifest["recovery_info"] = {k: v for k, v in recovery_info.items() if k != "history"}
                manifest["history"] = history
                report["history"] = history is not None
            report["tiles"] = len(tw.written)
            if embed_composite:
                from ..core.compositor import render_u8, thumbnail
                from PIL import Image
                if doc.width * doc.height <= COMPOSITE_MAX_PIXELS:
                    buf = io.BytesIO()
                    Image.fromarray(render_u8(doc), "RGBA").save(buf, format="PNG")
                    z.writestr("composite.png", buf.getvalue())
                    report["composite"] = True
                buf = io.BytesIO()
                Image.fromarray(thumbnail(doc, 512), "RGBA").save(buf, format="PNG")
                z.writestr("preview.png", buf.getvalue())
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False))

    try:
        write_atomic(path, _write)
    except (OSError, ValueError) as e:
        raise ProjectSaveError(f"проект не записан (прежний файл не изменён): {e}") from e
    report["wrote_bytes"] = os.path.getsize(path)
    return report


def save_document(doc: Document, path: Optional[str] = None,
                  embed_composite: bool = True, engine=None) -> dict:
    """Сохранение с обновлением состояния (R1.3): после успешной записи — основной путь; документ чистый, только
    если во время записи не было новых правок; при ошибке прежний файл цел, путь и изменения документа
    сохраняются (исключение — вызывающему)."""
    if not (path or doc.saved_path):
        raise ProjectSaveError("не указан путь сохранения")
    path = os.path.abspath(path or doc.saved_path)
    edit_marker = doc.journal_marker()
    rep = write_project(doc, path, embed_composite)
    doc.saved_path = path
    if doc.journal_marker() == edit_marker:
        doc.dirty = False
        if engine is not None:
            engine.mark_saved()
    return rep


# ================================================================ чтение

class _Archive:
    """Проверенный доступ к записям ZIP (пределы, допустимые имена)."""

    def __init__(self, z: zipfile.ZipFile):
        self.z = z
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise UnsafeInput("too_large", f"в проекте {len(infos)} записей (предел {MAX_ENTRIES})")
        names, total, self.ignored = {}, 0, []
        for i in infos:
            if i.filename in names:
                raise UnsafeInput("invalid", f"повторяющаяся запись {i.filename!r}")
            if i.is_dir():
                continue
            if not _ALLOWED_NAMES.match(i.filename):
                self.ignored.append(i.filename)
                continue
            if i.flag_bits & 0x1:
                raise UnsafeInput("invalid", "зашифрованная запись в проекте")
            if i.file_size > MAX_ENTRY_BYTES:
                raise UnsafeInput("too_large", f"запись {i.filename} больше предела")
            total += i.file_size
            if total > MAX_ARCHIVE_BYTES:
                raise UnsafeInput("too_large", "распакованный объём проекта больше предела")
            names[i.filename] = i
        self.infos = names

    def has(self, name: str) -> bool:
        return name in self.infos

    def read(self, name: str, limit: int = MAX_ENTRY_BYTES) -> bytes:
        info = self.infos[name]
        if info.file_size > limit:
            raise UnsafeInput("too_large", f"запись {name} больше {limit} байт")
        try:
            with self.z.open(info) as f:
                data = f.read(limit + 1)
        except _ARCHIVE_ERRORS as e:                    # повреждённое сжатие, неизвестный метод/версия ZIP
            raise ProjectCorruptionError(f"запись {name} повреждена: {type(e).__name__}: {e}") from None
        if len(data) > limit or len(data) != info.file_size:
            raise UnsafeInput("invalid", f"размер записи {name} не совпадает с заголовком")
        return data


def _npy_header(data: bytes):
    """Форма и тип массива NPY по заголовку — без чтения данных и без pickle."""
    f = io.BytesIO(data)
    try:
        major, _minor = np.lib.format.read_magic(f)
        if major == 1:
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(f)
        elif major in (2, 3):
            shape, fortran, dtype = np.lib.format.read_array_header_2_0(f)
        else:
            raise ValueError(major)
    except Exception as e:
        raise UnsafeInput("invalid", f"повреждённый заголовок массива: {e}") from None
    if dtype.hasobject:
        raise UnsafeInput("unsafe", "массив с объектами Python отклонён")
    return shape, fortran, dtype


def _load_npy(data: bytes, shape: tuple) -> np.ndarray:
    got_shape, _fortran, dtype = _npy_header(data)
    if tuple(got_shape) != tuple(shape) or dtype != np.dtype("<f4"):
        raise UnsafeInput("invalid", f"массив {got_shape} {dtype}, ожидался {shape} float32")
    arr = np.load(io.BytesIO(data), allow_pickle=False)
    if not np.isfinite(arr).all():
        raise UnsafeInput("invalid", "в пикселях нечисловые значения (NaN, бесконечность)")
    return np.clip(arr, 0.0, 1.0).astype(np.float32, copy=False)


class _TileReader:
    def __init__(self, ar: _Archive):
        self.ar = ar
        self.cache: dict = {}

    def tile(self, ref, channels: int) -> Tile:
        if isinstance(ref, dict) and set(ref) == {"const"}:
            vals = ref["const"]
            if not isinstance(vals, list) or len(vals) != channels:
                raise UnsafeInput("invalid", "значение сплошного тайла")
            return Tile(const=[check_finite(v, "значение тайла", 0.0, 1.0) for v in vals], channels=channels)
        if not isinstance(ref, str) or not _SHA.match(ref):
            raise UnsafeInput("invalid", "ссылка на тайл")
        key = (ref, channels)
        t = self.cache.get(key)
        if t is None:
            name = f"tiles/{ref}.npy"
            if not self.ar.has(name):
                raise UnsafeInput("invalid", f"нет тайла {ref[:12]}…")
            data = self.ar.read(name, limit=TILE * TILE * 4 * 4 + 4096)
            if hashlib.sha256(data).hexdigest() != ref:
                raise UnsafeInput("invalid", f"содержимое тайла {ref[:12]}… не совпадает с его адресом")
            t = Tile(_load_npy(data, (TILE, TILE, channels)), channels=channels)
            self.cache[key] = t
        return t

    def image(self, spec, canvas_w: int, canvas_h: int, channels: int) -> Optional[TiledImage]:
        if spec is None:
            return None
        if not isinstance(spec, dict):
            raise UnsafeInput("invalid", "описание изображения слоя")
        w, h = check_canvas(spec.get("w"), spec.get("h"))
        c = spec.get("c", channels)
        if c != channels:
            raise UnsafeInput("invalid", f"число каналов {c!r}, ожидалось {channels}")
        tiles = spec.get("tiles")
        if not isinstance(tiles, list) or len(tiles) > (w // TILE + 1) * (h // TILE + 1):
            raise UnsafeInput("invalid", "список тайлов")
        img = TiledImage(w, h, channels)
        for item in tiles:
            if not isinstance(item, list) or len(item) != 3:
                raise UnsafeInput("invalid", "запись тайла")
            tx = check_int(item[0], "номер тайла", 0, (w - 1) // TILE)
            ty = check_int(item[1], "номер тайла", 0, (h - 1) // TILE)
            img._tiles[(tx, ty)] = self.tile(item[2], channels)
        return img


def _json_value(v, depth=0):
    """Только JSON-значения с конечными числами, ограниченная вложенность."""
    if depth > 32:
        raise UnsafeInput("invalid", "слишком глубокая вложенность данных")
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            raise UnsafeInput("invalid", "нечисловое значение в данных")
        return v
    if isinstance(v, list):
        return [_json_value(x, depth + 1) for x in v]
    if isinstance(v, dict):
        return {str(k): _json_value(x, depth + 1) for k, x in v.items()}
    raise UnsafeInput("invalid", "недопустимое значение")


def _check_filter_stack(stack):
    from ..core.filters import OPERATIONS
    if not isinstance(stack, list) or len(stack) > 64:
        raise UnsafeInput("invalid", "стек фильтров")
    out = []
    for f in stack:
        if not isinstance(f, dict) or not _str_in(f.get("op"), OPERATIONS):
            raise UnsafeInput("invalid", f"неизвестный фильтр {f.get('op') if isinstance(f, dict) else f!r}")
        params = _json_value(f.get("params", {}))
        if not isinstance(params, dict):
            raise UnsafeInput("invalid", "параметры фильтра")
        item = {"op": f["op"], "params": params, "enabled": bool(f.get("enabled", True))}
        if f.get("mask") is not None:
            item["mask"] = _json_value(f["mask"])
        out.append(item)
    return out


def _check_linked(path):
    """Связанный ресурс: только относительный путь без выхода из папки проекта (открывается не автоматически)."""
    if path is None:
        return None
    if not isinstance(path, str) or len(path) > 1024:
        raise UnsafeInput("invalid", "путь связанного ресурса")
    p = path.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p) or ".." in p.split("/") or "://" in p:
        return None                                    # внешний путь не принимается (без доступа к нему)
    return p


def _layer_from_meta(meta, tr: _TileReader, doc: Document) -> Layer:
    if not isinstance(meta, dict):
        raise UnsafeInput("invalid", "описание слоя")
    lid = meta.get("layer_id")
    if not isinstance(lid, str) or not _LAYER_ID.match(lid):
        raise UnsafeInput("invalid", f"идентификатор слоя {lid!r}")
    kind = meta.get("kind", "raster")
    if not _str_in(kind, LAYER_KINDS):
        raise UnsafeInput("invalid", f"вид слоя {kind!r}")
    blend = meta.get("blend", "normal")
    if not _str_in(blend, BLEND_MODES):
        raise UnsafeInput("invalid", f"режим смешивания {blend!r}")
    payload = _json_value(meta.get("payload"))
    if payload is not None and not isinstance(payload, dict):
        raise UnsafeInput("invalid", "содержимое слоя")
    anim = _json_value(meta.get("anim") or {})
    tags = meta.get("tags") or []
    if not isinstance(anim, dict) or not isinstance(tags, list):
        raise UnsafeInput("invalid", "анимация или метки слоя")
    l = Layer(layer_id=lid, name=str(meta.get("name", ""))[:256], kind=kind,
              visible=bool(meta.get("visible", True)),
              opacity=check_finite(meta.get("opacity", 1.0), "прозрачность", 0.0, 1.0),
              fill_opacity=check_finite(meta.get("fill_opacity", 1.0), "прозрачность заливки", 0.0, 1.0),
              blend=blend, clip_to_below=bool(meta.get("clip_to_below", False)),
              locked=bool(meta.get("locked", False)), mask_enabled=bool(meta.get("mask_enabled", True)),
              offset_x=check_int(meta.get("offset_x", 0), "смещение слоя", -MAX_OFFSET, MAX_OFFSET),
              offset_y=check_int(meta.get("offset_y", 0), "смещение слоя", -MAX_OFFSET, MAX_OFFSET),
              payload=payload, filter_stack=_check_filter_stack(meta.get("filter_stack") or []),
              anim=anim, linked_path=_check_linked(meta.get("linked_path")),
              instance_of=meta.get("instance_of") if isinstance(meta.get("instance_of"), str) else None,
              tags=[str(t)[:64] for t in tags[:64]])
    if "pixels" in meta:
        l.pixels = tr.image(meta["pixels"], doc.width, doc.height, 4)
    if "mask" in meta:
        l.mask = tr.image(meta["mask"], doc.width, doc.height, 1)
    return l


def _read_manifest(ar: _Archive) -> dict:
    if not ar.has("manifest.json"):
        raise ProjectCorruptionError("manifest.json отсутствует")
    try:
        manifest = json.loads(ar.read("manifest.json", MAX_JSON_BYTES).decode("utf-8"),
                              parse_constant=lambda c: (_ for _ in ()).throw(UnsafeInput("invalid", c)))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ProjectCorruptionError(f"manifest.json повреждён: {e}") from None
    if not isinstance(manifest, dict):
        raise ProjectCorruptionError("manifest.json — не объект")
    return manifest


def load_document(path: str, strict: bool = False, with_history: bool = False):
    """Открыть .dkpg (любой версии 1–4) с проверкой пределов и схемы. ``with_history`` — вернуть
    ``(doc, history, warnings)``; иначе документ. Нарушение — ``UnsafeInput`` или ``ProjectCorruptionError``."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    warnings: list = []
    try:
        with zipfile.ZipFile(path) as z:
            ar = _Archive(z)
            if ar.ignored:
                warnings.append(f"пропущены неизвестные записи: {len(ar.ignored)}")
            manifest = _read_manifest(ar)
            version = manifest.get("version", 1)
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise ProjectCorruptionError(f"неверная версия формата {version!r}")
            if version > FORMAT_VERSION:
                raise ProjectCorruptionError(f"версия формата {version} новее поддерживаемой {FORMAT_VERSION} — "
                                             "обновите редактор")
            canvas = manifest.get("canvas") or {}
            if not isinstance(canvas, dict):
                raise UnsafeInput("invalid", "описание холста")
            w, h = check_canvas(canvas.get("width", 64), canvas.get("height", 64))
            doc = Document(w, h, name=str(manifest.get("name", "Untitled"))[:256],
                           dpi=check_finite(canvas.get("dpi", 96.0), "dpi", 1.0, 100_000.0),
                           profile=str(canvas.get("profile", "sRGB"))[:64],
                           linear_blend=bool(canvas.get("linear_blend", False)))
            doc.format_version = version
            doc.guides = _json_value(manifest.get("guides") or [])
            doc.notes = _json_value(manifest.get("notes") or [])
            doc.animation = _json_value(manifest.get("animation") or {"fps": 12, "frame_count": 1,
                                                                        "onion_skin": True})
            if not (isinstance(doc.guides, list) and isinstance(doc.notes, list)
                    and isinstance(doc.animation, dict)):
                raise UnsafeInput("invalid", "направляющие, заметки или анимация")
            layers = manifest.get("layers", [])
            if not isinstance(layers, list) or len(layers) > MAX_LAYERS:
                raise UnsafeInput("too_large", f"слоёв больше {MAX_LAYERS} или список повреждён")
            history = None
            if version >= 4:
                tr = _TileReader(ar)
                for meta in layers:
                    doc.add_layer(_layer_from_meta(meta, tr, doc))
                if manifest.get("selection") is not None:
                    doc.selection_channel = tr.image(manifest["selection"], w, h, 1).to_dense()
                if with_history and manifest.get("history") is not None:
                    try:
                        history = _history_from_json(manifest["history"], tr, doc)
                    except UnsafeInput as e:
                        warnings.append(f"история правок не загружена: {e}")
            else:
                _load_legacy_layers(ar, layers, doc, warnings)
                _migrate(doc, version)
            if ar.has("recovery/history.pkl"):
                warnings.append("история правок старого формата (pickle) не загружена: формат небезопасен, "
                                "документ открыт без истории")
            rid = manifest.get("recovery_id")
            if isinstance(rid, str) and re.match(r"^R-[0-9a-f]{12}$", rid):
                doc.recovery_id = rid
            es = manifest.get("edit_serial")
            if isinstance(es, int) and not isinstance(es, bool) and es >= 0:
                doc.edit_serial = es
            doc.load_warnings = warnings
    except _ARCHIVE_ERRORS as e:
        raise ProjectCorruptionError(f"архив повреждён: {type(e).__name__}: {e}") from None
    doc.dirty = False
    doc.saved_path = path
    if with_history:
        return doc, history, warnings
    return doc


def _load_legacy_layers(ar: _Archive, layers, doc: Document, warnings: list) -> None:
    """Формат v1–v3 (поставка Z.ai): слой — плотный NPY холста; маска и выделение — PNG (Pillow с пределом)."""
    from PIL import Image
    from .limits import MAX_DECODE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS
    tr = _TileReader(ar)
    for i, meta in enumerate(layers):
        lid = meta.get("layer_id") if isinstance(meta, dict) else None
        prefix = f"layers/{i:04d}-{lid}"
        meta2 = {k: v for k, v in (meta or {}).items() if k not in ("pixels", "mask", "pixels_shape")}
        l = _layer_from_meta(meta2, tr, doc)
        if ar.has(prefix + ".png16"):
            data = ar.read(prefix + ".png16")
            shape, _f, dtype = _npy_header(data)
            if len(shape) != 3 or shape[2] != 4 or dtype != np.dtype("<f4"):
                raise UnsafeInput("invalid", f"пиксели слоя {lid}: {shape} {dtype}")
            check_canvas(shape[1], shape[0], decode_whole=True)
            l.pixels = TiledImage.from_dense(_load_npy(data, tuple(shape)))
        if ar.has(prefix + ".mask.png"):
            m = np.asarray(Image.open(io.BytesIO(ar.read(prefix + ".mask.png"))).convert("L"), dtype=np.float32)
            l.mask = m / 255.0
        if ar.has(prefix + ".payload.json"):
            l.payload = _json_value(json.loads(ar.read(prefix + ".payload.json", MAX_JSON_BYTES).decode("utf-8")))
        doc.add_layer(l)
    if ar.has("selection.png"):
        m = np.asarray(Image.open(io.BytesIO(ar.read("selection.png"))).convert("L"), dtype=np.float32)
        doc.selection_channel = m / 255.0


def _migrate(doc: Document, from_version: int) -> None:
    """Миграции v1 -> v2 -> v3 (v4 — тайлы; старые файлы читаются через _load_legacy_layers)."""
    if from_version < 3 and not doc.animation.get("frame_count"):
        doc.animation["frame_count"] = 1


def _history_from_json(hist, tr: _TileReader, doc: Document):
    """История из JSON -> (undo, redo, saved_depth); только разрешённые операции, без импорта классов."""
    from ..core.commands import Command
    if not isinstance(hist, dict) or hist.get("version") != HISTORY_VERSION:
        raise UnsafeInput("invalid", "версия истории правок")

    def attrs(d):
        if not isinstance(d, dict):
            raise UnsafeInput("invalid", "атрибуты в истории")
        out = {}
        for k, v in d.items():
            if k not in _SNAP_KEYS:
                raise UnsafeInput("invalid", f"атрибут истории {k!r}")
            if k == "pixels":
                out[k] = tr.image(v, doc.width, doc.height, 4)
            elif k == "mask":
                out[k] = tr.image(v, doc.width, doc.height, 1)
            elif k == "filter_stack":
                out[k] = _check_filter_stack(v or [])
            elif k == "blend":
                if not _str_in(v, BLEND_MODES):
                    raise UnsafeInput("invalid", "режим смешивания в истории")
                out[k] = v
            elif k in ("opacity", "fill_opacity"):
                out[k] = check_finite(v, k, 0.0, 1.0)
            elif k in ("offset_x", "offset_y"):
                out[k] = check_int(v, k, -MAX_OFFSET, MAX_OFFSET)
            else:
                out[k] = _json_value(v)
        return out

    def cmd(c):
        if not isinstance(c, dict):
            raise UnsafeInput("invalid", "команда истории")
        op = c.get("op")
        if op == "layer_change":
            lid = c.get("layer_id")
            if not isinstance(lid, str) or not _LAYER_ID.match(lid):
                raise UnsafeInput("invalid", "слой в истории")
            out = Command(op="layer_change", params={"layer_id": lid})
            out._before = attrs(c.get("before"))
            if c.get("after") is not None:
                out._after = attrs(c.get("after"))
            return out
        if op == "add_layer":
            idx = c.get("index")
            return Command(op="add_layer", params={"layer": _layer_from_meta(c.get("layer"), tr, doc),
                                                   "index": idx if isinstance(idx, int) else None})
        if op == "remove_layer":
            out = Command(op="remove_layer", params={"layer_id": str(c.get("layer_id"))})
            if c.get("layer") is not None:
                idx = c.get("index")
                out._before = {"layer": _layer_from_meta(c["layer"], tr, doc),
                               "index": idx if isinstance(idx, int) else 0}
            return out
        raise UnsafeInput("invalid", f"операция истории {op!r} не разрешена")

    undo = hist.get("undo") or []
    redo = hist.get("redo") or []
    if not isinstance(undo, list) or not isinstance(redo, list) or len(undo) + len(redo) > 2 * MAX_HISTORY_TXNS:
        raise UnsafeInput("invalid", "размер истории правок")
    if not all(isinstance(txn, list) and len(txn) <= 10_000 for txn in undo + redo):
        raise UnsafeInput("invalid", "транзакция истории правок")
    return ([[cmd(c) for c in txn] for txn in undo], [[cmd(c) for c in txn] for txn in redo],
            check_int(hist.get("saved_depth", 0), "точка сохранения", 0, 10 ** 6))


# ================================================================ восстановление

def default_recovery_root() -> str:
    """Каталог аварийных копий вне DKP OS: стандартный каталог данных приложения ОС (Qt); в DKP OS — каталог
    данных модуля, выданный хостом (HostServices.storage)."""
    from PySide6.QtCore import QStandardPaths
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    if not base:
        raise ProjectSaveError("нет каталога данных приложения для аварийных копий")
    return os.path.join(base, "DKP Graphics Studio", "recovery")


class RecoveryManager:
    """Аварийные копии по устойчивому идентификатору документа (Document.recovery_id). Копия: снимок проекта,
    основной путь, признак изменений, счётчик правок и история правок (JSON, без pickle).

    Очистка: успешное сохранение и отказ от правок — копия документа удаляется; отмена закрытия — остаётся."""

    MAX_COPIES = 40

    def __init__(self, root: Optional[str] = None):
        self.root = root or default_recovery_root()

    def path_for(self, doc: Document) -> str:
        return os.path.join(self.root, f"{doc.recovery_id}.autosave.dkpg")

    def write_snapshot(self, doc: Document, engine=None) -> str:
        info = {"recovery_id": doc.recovery_id, "original_path": doc.saved_path,
                "display_name": doc.name or (os.path.basename(doc.saved_path) if doc.saved_path else "Без имени"),
                "dirty": bool(doc.dirty), "edit_serial": doc.edit_serial, "written_at": time.time()}
        os.makedirs(self.root, exist_ok=True)
        out = self.path_for(doc)
        write_project(doc, out, embed_composite=False, recovery_info=info, engine=engine)
        self._prune()
        return out

    def _prune(self) -> None:
        try:
            files = [(f, os.path.getmtime(os.path.join(self.root, f)))
                     for f in os.listdir(self.root) if f.endswith(".autosave.dkpg")]
        except OSError:
            return
        for f, _ in sorted(files, key=lambda x: -x[1])[self.MAX_COPIES:]:
            try:
                os.unlink(os.path.join(self.root, f))
            except OSError:
                pass

    def _read_info(self, path: str) -> Optional[dict]:
        try:
            with zipfile.ZipFile(path) as z:
                m = _read_manifest(_Archive(z))
            info = m.get("recovery_info")
            return _json_value(info) if isinstance(info, dict) else None
        except Exception:
            return None

    def find_recovery(self, directory: Optional[str] = None) -> list:
        found = {}
        if not os.path.isdir(self.root):
            return []
        for f in sorted(os.listdir(self.root)):
            if not f.endswith(".autosave.dkpg"):
                continue
            p = os.path.join(self.root, f)
            info = self._read_info(p) or {}
            rid = info.get("recovery_id") or f.replace(".autosave.dkpg", "")
            orig = info.get("original_path")
            if directory and not (orig and os.path.dirname(orig) == os.path.abspath(directory)):
                continue
            found[rid] = {"file": p, "recovery_id": rid,
                          "title": info.get("display_name") or f.replace(".autosave.dkpg", ""),
                          "original_path": orig, "written_at": info.get("written_at") or os.path.getmtime(p),
                          "edit_serial": info.get("edit_serial", 0), "dirty": info.get("dirty", False)}
        return sorted(found.values(), key=lambda r: -r["written_at"])

    def load_recovery(self, path: str):
        """Копия -> (Document, EditEngine с историей, предупреждения). Документ помечается изменённым и получает
        исходный путь копии (если он был)."""
        from ..core.commands import EditEngine
        doc, history, warnings = load_document(path, with_history=True)
        info = self._read_info(path) or {}
        orig = info.get("original_path")
        doc.saved_path = orig if isinstance(orig, str) else None
        doc.dirty = True
        eng = EditEngine(doc)
        if history is not None:
            undo, redo, saved = history
            eng.undo_stack, eng.redo_stack = undo, redo
            eng._saved_depth = saved if saved <= len(undo) else -1
        return doc, eng, warnings

    def clear_for(self, doc: Document) -> None:
        try:
            os.unlink(self.path_for(doc))
        except OSError:
            pass

    def clear_all(self) -> None:
        for r in self.find_recovery():
            try:
                os.unlink(r["file"])
            except OSError:
                pass


class AutosaveManager:
    """Периодическая аварийная копия поверх RecoveryManager: не меняет основной путь и признак изменений."""

    def __init__(self, interval_s: float = 120.0, recovery: Optional[RecoveryManager] = None):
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
