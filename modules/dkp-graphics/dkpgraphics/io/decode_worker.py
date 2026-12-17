# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.decode_worker — разбор недоверенного файла в изолированном процессе (S-30 C2, GS-07, GS-08).

Запускается Sandbox Manager DKP OS (уровень ``isolated``: без сети, без файлов пользователя, запись — только в
каталог сеанса). Вход — копия файла в рабочем каталоге сеанса; выход — проект ``.dkpg`` версии 4 и отчёт
``report.json`` в ``out/``. Процесс DKP OS открывает результат строгим разборщиком формата v4 (тайлы NPY без
pickle, проверка схемы), то есть сторонние декодеры (Pillow, psd-tools, QtSvg) в процессе DKP OS не работают.

Коды завершения: 0 — готово; 3 — файл отклонён проверкой (``UnsafeInput``: размер, сжатие, ссылки, схема);
4 — файл не разобран (повреждён, неподдерживаемый вариант). Сообщение — одной строкой JSON в stdout.
"""
from __future__ import annotations

import json
import os
import sys

MAX_INPUT_BYTES = 2 * 1024 ** 3
RASTER_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp", ".gif", ".tga"}


def decode(path: str):
    """Файл -> (Document, отчёт). Пределы — до декодирования пикселей."""
    from PIL import Image
    from .limits import MAX_DECODE_PIXELS, UnsafeInput, check_canvas
    Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS            # предупреждение Pillow -> ошибка ниже
    size = os.path.getsize(path)
    if size > MAX_INPUT_BYTES:
        raise UnsafeInput("too_large", f"файл больше {MAX_INPUT_BYTES} байт")
    ext = os.path.splitext(path)[1].lower()
    report = {"format": ext.lstrip("."), "warnings": [], "non_editable": []}
    import warnings
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    if ext in RASTER_EXTS:
        from ..core.document import Document
        from .raster import open_image
        with Image.open(path) as probe:                      # размер — из заголовка, до декодирования
            check_canvas(probe.width, probe.height, decode_whole=True)
            n_frames = getattr(probe, "n_frames", 1)
        if n_frames > 1:
            report["warnings"].append(f"анимация: открыт первый кадр из {n_frames}")
        rgba = open_image(path)
        doc = Document(rgba.shape[1], rgba.shape[0], name=os.path.splitext(os.path.basename(path))[0])
        doc.new_raster("Фон").pixels = rgba
        return doc, report
    if ext == ".psd":
        from .layered import read_psd
        with open(path, "rb") as f:
            head = f.read(26)
        if head[:4] != b"8BPS" or head[4:6] != b"\x00\x01":
            raise UnsafeInput("invalid", "не PSD версии 1 (сигнатура)")
        h, w = int.from_bytes(head[14:18], "big"), int.from_bytes(head[18:22], "big")
        check_canvas(w, h, decode_whole=True)
        doc = read_psd(path); rep = getattr(doc, "import_report", {})
        report.update({k: rep.get(k) for k in ("layers", "groups", "masks")})
        report["warnings"] += list(rep.get("warnings", []))
        report["non_editable"] += list(rep.get("non_editable", []))
        return doc, report
    if ext == ".ora":
        from .exchange import import_ora
        return import_ora(path), report
    if ext == ".svg":
        from .exchange import import_svg
        return import_svg(path), report
    if ext == ".dkpg":
        from .native import load_document
        doc, _history, warn = load_document(path, with_history=True)
        report["warnings"] += list(warn)
        return doc, report
    raise UnsafeInput("unsupported", f"формат {ext or '(без расширения)'} не поддерживается")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2:
        print(json.dumps({"error": "usage", "message": "decode_worker ВХОД КАТАЛОГ_ВЫХОДА"}))
        return 2
    src, out_dir = argv
    from .limits import UnsafeInput
    from .native import ProjectCorruptionError, write_project
    try:
        doc, report = decode(src)
        os.makedirs(out_dir, exist_ok=True)
        rep = write_project(doc, os.path.join(out_dir, "result.dkpg"), embed_composite=False)
        report.update({"width": doc.width, "height": doc.height, "layer_count": len(doc.layers),
                       "tiles": rep["tiles"]})
        with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False)
        print(json.dumps({"ok": True}))
        return 0
    except UnsafeInput as e:
        print(json.dumps({"error": e.code, "message": str(e)}, ensure_ascii=False))
        return 3
    except (ProjectCorruptionError, OSError, ValueError, SyntaxError, EOFError) as e:
        print(json.dumps({"error": "corrupt", "message": f"{type(e).__name__}: {e}"[:500]}, ensure_ascii=False))
        return 4
    except Exception as e:      # noqa: BLE001 — любой сбой декодера сообщается, процесс DKP OS не затрагивается
        print(json.dumps({"error": "decoder", "message": f"{type(e).__name__}: {e}"[:500]}, ensure_ascii=False))
        return 4


if __name__ == "__main__":
    sys.exit(main())
