# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Безопасный импорт исходной поставки (ZIP) стороннего исполнителя (DKP-DEV-011 §2, U01).

    python tools/vendor_import.py inspect ARCHIVE --sha HEX [--json OUT]
    python tools/vendor_import.py extract ARCHIVE DEST --sha HEX [--strip PREFIX] [--manifest OUT]

``inspect`` проверяет архив, ничего не распаковывая на диск:

* SHA-256 архива совпадает с ожидаемым (иначе — отказ);
* пути: нет абсолютных, с буквой диска, с ``..``, обратной косой чертой как разделителем, потоков
  NTFS (``:``), имён устройств Windows (``CON``, ``NUL``, ``COM1``…), завершающих точек и пробелов,
  управляющих символов;
* нет повторяющихся записей и записей, совпадающих без учёта регистра (Windows и macOS их сольют);
* нет символических ссылок (биты режима Unix) и записей-устройств;
* пределы: число записей, общий объём, объём записи, коэффициент сжатия (защита от «бомб»);
* CRC каждой записи (данные читаются в память по частям, на диск не пишутся).

``extract`` распаковывает в новый пустой каталог только допустимые файлы и пишет манифест
(путь, размер, SHA-256) включённых и исключённых файлов с причиной исключения. Исключаются по
**сигнатуре и имени файла**, а не по имени каталога (ошибка поставщика ``rsync --exclude=core``
удаляла исходники ``native/core/``):

* дампы памяти ELF (``e_type = ET_CORE``) и любые исполняемые файлы ELF, PE, Mach-O;
* байт-код и кэши: ``*.pyc``, ``__pycache__/``, ``.pytest_cache/``, ``*.egg-info/``;
* чужие репозитории и окружения: ``.git/``, ``.venv/``, ``venv/``, ``env/``, ``node_modules/``;
* каталоги сборки верхнего уровня поставки: ``build/``, ``dist/``, ``_build/``;
* скомпилированные библиотеки и объектные файлы (``.so``, ``.dll``, ``.dylib``, ``.o``, ``.obj``,
  ``.a``, ``.lib``, ``.exe``) — независимо от сигнатуры.

Код поставки не запускается и не импортируется. Только стандартная библиотека.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath

MAX_ENTRIES = 20000
MAX_TOTAL = 1024 * 1024 * 1024          # 1 ГиБ распакованных данных
MAX_ENTRY = 256 * 1024 * 1024           # 256 МиБ на запись
MAX_RATIO = 200                          # распакованный / сжатый размер одной записи
CHUNK = 1 << 20

_DEVICE = re.compile(r"^(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$)(\..*)?$", re.I)
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_JUNK_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", ".hg", ".svn",
              ".venv", "venv", "env", "node_modules", ".tox", ".eggs"}
_TOP_BUILD_DIRS = {"build", "dist", "_build", "cmake-build-debug", "cmake-build-release"}
_BINARY_EXT = {".pyc", ".pyo", ".so", ".dll", ".dylib", ".o", ".obj", ".a", ".lib", ".exe", ".pdb",
               ".ilk", ".exp", ".class", ".jar", ".whl"}


class ArchiveRejected(Exception):
    """Архив отвергнут целиком (неверный хеш, опасный путь, превышение пределов, CRC)."""


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def check_name(name: str) -> str:
    """Проверить имя записи; вернуть нормализованный путь POSIX или вызвать ArchiveRejected."""
    if "\\" in name:
        raise ArchiveRejected(f"обратная косая черта в пути: {name!r}")
    if _CTRL.search(name):
        raise ArchiveRejected(f"управляющий символ в пути: {name!r}")
    p = PurePosixPath(name)
    if name.startswith("/") or p.is_absolute():
        raise ArchiveRejected(f"абсолютный путь: {name!r}")
    parts = [x for x in p.parts if x not in ("", ".")]
    if not parts:
        raise ArchiveRejected(f"пустой путь: {name!r}")
    for part in parts:
        if part == "..":
            raise ArchiveRejected(f"выход за каталог: {name!r}")
        if ":" in part:
            raise ArchiveRejected(f"диск или поток NTFS в пути: {name!r}")
        if _DEVICE.match(part):
            raise ArchiveRejected(f"имя устройства Windows: {name!r}")
        if part != part.rstrip(". "):
            raise ArchiveRejected(f"завершающая точка или пробел: {name!r}")
    return "/".join(parts)


def classify(head: bytes) -> str | None:
    """Тип двоичного файла по сигнатуре: 'elf-core', 'elf', 'pe', 'macho' или None."""
    if head[:4] == b"\x7fELF" and len(head) >= 18:
        little = head[5] == 1
        e_type = int.from_bytes(head[16:18], "little" if little else "big")
        return "elf-core" if e_type == 4 else "elf"
    if head[:2] == b"MZ":
        return "pe"
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
                    b"\xca\xfe\xba\xbe"):
        return "macho"
    return None


def exclusion(path: str, head: bytes) -> str | None:
    """Причина исключения файла из импортируемого дерева или None."""
    parts = path.split("/")
    for d in parts[:-1]:
        if d in _JUNK_DIRS or d.endswith(".egg-info"):
            return f"служебный каталог {d}/"
    if len(parts) > 1 and parts[0] in _TOP_BUILD_DIRS:
        return f"каталог сборки {parts[0]}/"
    if len(parts) > 2 and parts[1] in _TOP_BUILD_DIRS:   # поставка с общим корневым каталогом
        return f"каталог сборки {parts[1]}/"
    kind = classify(head)
    if kind == "elf-core":
        return "дамп памяти ELF (ET_CORE)"
    if kind is not None:
        return f"исполняемый файл ({kind})"
    ext = PurePosixPath(path).suffix.lower()
    if ext in _BINARY_EXT:
        return f"скомпилированный файл ({ext})"
    return None


def entry_name(info: zipfile.ZipInfo) -> str:
    """Имя записи. Без флага UTF-8 (бит 11) zipfile читает имя как cp437; многие архиваторы пишут UTF-8
    без флага — тогда имя перекодируется (иначе «ИНСТРУКЦИИ» превращается в «╨ÿ╨¥…»)."""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


def _check_mode(info: zipfile.ZipInfo):
    mode = (info.external_attr >> 16) & 0xFFFF
    if not mode:
        return
    if stat.S_ISLNK(mode):
        raise ArchiveRejected(f"символическая ссылка: {info.filename!r}")
    kind = stat.S_IFMT(mode)
    if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
        raise ArchiveRejected(f"специальный файл (устройство, канал): {info.filename!r}")


def inspect(archive, expected_sha: str, case_conflicts: str = "reject") -> dict:
    """Проверить архив целиком (см. описание модуля). Возвращает отчёт; при нарушении — ArchiveRejected.
    ``case_conflicts='exclude'``: записи, совпадающие без учёта регистра, не отвергают архив, а все
    исключаются из импорта (с причиной в манифесте) — решение о них принимается вручную."""
    archive = Path(archive)
    actual = sha256_file(archive)
    if actual.lower() != expected_sha.strip().lower():
        raise ArchiveRejected(f"SHA-256 архива {actual} не совпадает с ожидаемым {expected_sha}")
    entries, seen, folded, conflicts = [], set(), {}, {}
    total = 0
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ArchiveRejected(f"слишком много записей: {len(infos)}")
        for info in infos:
            raw = entry_name(info)
            name = check_name(raw.rstrip("/") if info.is_dir() else raw)
            if name in seen:
                raise ArchiveRejected(f"повторяющаяся запись: {name!r}")
            seen.add(name)
            low = name.casefold()
            if low in folded and folded[low] != name:
                if case_conflicts != "exclude":
                    raise ArchiveRejected(f"записи различаются только регистром: {folded[low]!r} и {name!r}")
                conflicts.setdefault(low, {folded[low]}).add(name)
            folded.setdefault(low, name)
            _check_mode(info)
            if info.flag_bits & 0x1:
                raise ArchiveRejected(f"зашифрованная запись: {name!r}")
            if info.is_dir():
                continue
            if info.file_size > MAX_ENTRY:
                raise ArchiveRejected(f"слишком большая запись: {name!r} ({info.file_size} байт)")
            total += info.file_size
            if total > MAX_TOTAL:
                raise ArchiveRejected(f"общий объём больше {MAX_TOTAL} байт")
            if info.file_size > CHUNK and info.file_size / max(1, info.compress_size) > MAX_RATIO:
                raise ArchiveRejected(f"подозрительный коэффициент сжатия: {name!r}")
            # CRC и фактический размер: читать по частям, не доверяя заголовку
            h, size, head = hashlib.sha256(), 0, b""
            try:
                with zf.open(info) as src:
                    for block in iter(lambda: src.read(CHUNK), b""):
                        size += len(block)
                        if size > info.file_size or size > MAX_ENTRY:
                            raise ArchiveRejected(f"данные записи длиннее заголовка: {name!r}")
                        if len(head) < 64:
                            head += block[:64 - len(head)]
                        h.update(block)
            except zipfile.BadZipFile as exc:
                raise ArchiveRejected(f"повреждённая запись {name!r}: {exc}") from exc
            if size != info.file_size:
                raise ArchiveRejected(f"размер записи не совпадает с заголовком: {name!r}")
            entries.append({"path": name, "size": size, "sha256": h.hexdigest(),
                            "excluded": exclusion(name, head)})
    for e in entries:
        group = conflicts.get(e["path"].casefold())
        if group:
            others = ", ".join(sorted(group - {e["path"]}))
            e["excluded"] = f"совпадает без учёта регистра с {others}"
    return {"archive": archive.name, "sha256": actual, "entries": len(infos), "files": len(entries),
            "bytes": total, "items": entries}


def extract(archive, dest, expected_sha: str, strip: str = "", case_conflicts: str = "reject") -> dict:
    """Распаковать допустимые файлы в новый пустой каталог ``dest``; вернуть манифест.
    ``strip`` — общий корневой каталог поставки, который не переносится (например ``DKP-AS/``)."""
    report = inspect(archive, expected_sha, case_conflicts)
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise ArchiveRejected(f"каталог назначения не пуст: {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    prefix = strip.strip("/") + "/" if strip else ""
    included, excluded = [], []
    with zipfile.ZipFile(archive) as zf:
        by_name = {check_name(entry_name(i)): i for i in zf.infolist() if not i.is_dir()}
        for item in report["items"]:
            if item["excluded"]:
                excluded.append({k: item[k] for k in ("path", "size", "sha256", "excluded")})
                continue
            rel = item["path"]
            if prefix:
                if not rel.startswith(prefix):
                    excluded.append({**{k: item[k] for k in ("path", "size", "sha256")},
                                     "excluded": f"вне корневого каталога {prefix}"})
                    continue
                rel = rel[len(prefix):]
            target = root.joinpath(*rel.split("/"))
            if not target.resolve().is_relative_to(root):
                raise ArchiveRejected(f"выход за каталог при распаковке: {rel!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha256()
            with zf.open(by_name[item["path"]]) as src, open(target, "xb") as out:
                for block in iter(lambda: src.read(CHUNK), b""):
                    h.update(block)
                    out.write(block)
            if h.hexdigest() != item["sha256"]:
                raise ArchiveRejected(f"данные записи изменились при повторном чтении: {rel!r}")
            included.append({"path": rel, "size": item["size"], "sha256": item["sha256"]})
    return {"archive": report["archive"], "archive_sha256": report["sha256"], "zip_entries": report["entries"],
            "files_in_archive": report["files"], "included": included, "excluded": excluded}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("inspect")
    a.add_argument("archive")
    a.add_argument("--sha", required=True)
    a.add_argument("--json")
    a.add_argument("--case-conflicts", choices=("reject", "exclude"), default="reject")
    b = sub.add_parser("extract")
    b.add_argument("archive")
    b.add_argument("dest")
    b.add_argument("--sha", required=True)
    b.add_argument("--strip", default="")
    b.add_argument("--manifest")
    b.add_argument("--case-conflicts", choices=("reject", "exclude"), default="reject")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    try:
        if args.cmd == "inspect":
            rep = inspect(args.archive, args.sha, args.case_conflicts)
            bad = [i for i in rep["items"] if i["excluded"]]
            print(f"архив проверен: {rep['entries']} записей, {rep['files']} файлов, {rep['bytes']} байт; "
                  f"будет исключено {len(bad)}")
            for i in bad:
                print(f"  исключить: {i['path']} ({i['size']} байт) — {i['excluded']}")
            out = rep
            path = args.json
        else:
            out = extract(args.archive, args.dest, args.sha, args.strip, args.case_conflicts)
            print(f"распаковано: {len(out['included'])} файлов; исключено {len(out['excluded'])}")
            for i in out["excluded"]:
                print(f"  исключено: {i['path']} — {i['excluded']}")
            path = args.manifest
        if path:
            Path(path).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except ArchiveRejected as exc:
        print(f"ОТКАЗ: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
