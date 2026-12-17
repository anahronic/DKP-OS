# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Безопасная атомарная запись файлов для всей платформы (QA-001-001; DKP-DEV-001.18).

Прежняя схема ``<цель>.~tmp`` → ``os.replace`` была небезопасна: предсказуемое имя временного файла
позволяло заранее подложить на его место символическую ссылку, и запись уходила в чужой файл.

Правила этого модуля:
1. Временное содержимое пишется в **собственный каталог** со случайным именем, созданный
   эксклюзивно (``tempfile.mkdtemp``: имя непредсказуемо, каталог создаётся заново, на POSIX — права
   0700) **в той же папке, что и цель**, — значит, в той же файловой системе, и замена атомарна.
   Заранее существующие файлы и ссылки с «похожими» именами никогда не открываются.
2. Цель, которая сама является символической ссылкой, не записывается: ``SafeWriteError``.
   Запись не уходит по ссылке, а ссылка не подменяется обычным файлом незаметно.
3. Обновление существующего файла (``overwrite=True``) — ``os.replace``: атомарно; при сбое
   прежний файл не меняется. Права доступа прежнего файла сохраняются. Жёсткие ссылки: замена
   создаёт новый файл; другие имена прежнего файла сохраняют **прежнее** содержимое (не портятся).
4. Создание нового файла без перезаписи (``overwrite=False``) — ``os.link``: атомарно и без
   перезаписи; если цель уже есть — ``FileExistsError``. На файловых системах без жёстких ссылок —
   эксклюзивное создание ``O_CREAT|O_EXCL`` и копирование (без перезаписи, но не атомарно).
5. Удаляется только собственный временный каталог текущей операции.
6. ``before_replace`` вызывается после успешной записи и до замены — например, закрыть документ,
   который держит цель открытой (Windows не заменяет открытые файлы).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import errno
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Callable

TEMP_SUFFIX = ".~tmp"  # окончание имени временного КАТАЛОГА (по нему тесты ищут остатки)
_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _default_mode() -> int:
    if os.name == "nt":
        return 0o666
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


_NEW_FILE_MODE = _default_mode()


class SafeWriteError(OSError):
    """Запись отклонена правилами безопасности (цель — символическая ссылка, каталог и т.п.)."""


def check_target(path) -> Path:
    """Абсолютный путь цели; отказ, если цель — символическая ссылка или каталог."""
    path = Path(os.path.abspath(path))
    if path.is_symlink():
        raise SafeWriteError(errno.ELOOP, "цель записи — символическая ссылка; запись отклонена", str(path))
    if path.exists() and not path.is_file():
        raise SafeWriteError(errno.EISDIR, "цель записи не является обычным файлом", str(path))
    if not path.parent.is_dir():
        raise FileNotFoundError(errno.ENOENT, "нет папки для записи", str(path.parent))
    return path


def _fsync(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | _O_BINARY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _copy_exclusive(src: Path, dst: Path) -> None:
    """Создать dst эксклюзивно (без перезаписи) и скопировать содержимое src."""
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY | _O_NOFOLLOW, _NEW_FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        try:
            os.remove(dst)  # файл создан этой операцией — удаляем только его
        except OSError:
            pass
        raise


def write_atomic(path, writer: Callable[[str], object], *, overwrite: bool = True,
                 before_replace: Callable[[], object] | None = None) -> Path:
    """Записать файл через ``writer(tmp_path)`` и атомарно поставить его на место ``path``.

    ``writer`` получает путь к новому файлу внутри собственного временного каталога и должен
    полностью записать туда содержимое (библиотеки, умеющие сохранять только по пути: PyMuPDF,
    python-docx, zipfile, …). Возвращает абсолютный путь цели.
    """
    target = check_target(path)
    workdir = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=TEMP_SUFFIX, dir=target.parent))
    try:
        tmp = workdir / ("content" + target.suffix)  # расширение сохраняется: некоторые писатели смотрят на него
        writer(str(tmp))
        if tmp.is_symlink() or not tmp.is_file():
            raise SafeWriteError(errno.EINVAL, "писатель не создал обычный файл", str(tmp))
        _fsync(tmp)
        if overwrite:
            if target.exists():
                try:
                    os.chmod(tmp, stat.S_IMODE(target.stat().st_mode))
                except OSError:
                    pass
            else:
                os.chmod(tmp, _NEW_FILE_MODE)
            if before_replace is not None:
                before_replace()
            check_target(target)  # цель могли подменить ссылкой, пока шла запись
            os.replace(tmp, target)
        else:
            os.chmod(tmp, _NEW_FILE_MODE)
            if before_replace is not None:
                before_replace()
            try:
                os.link(tmp, target)  # атомарно и без перезаписи: FileExistsError, если цель уже есть
            except FileExistsError:
                raise
            except OSError:
                _copy_exclusive(tmp, target)  # ФС без жёстких ссылок
        return target
    finally:
        shutil.rmtree(workdir, ignore_errors=True)  # только собственный каталог этой операции


def write_bytes(path, data: bytes, **kw) -> Path:
    def w(tmp):
        with open(tmp, "xb") as f:
            f.write(data)
    return write_atomic(path, w, **kw)


def write_text(path, text: str, encoding: str = "utf-8", newline: str | None = None, **kw) -> Path:
    """Текст: ``newline=None`` — переводы строк платформы (как ``open(path, "w")``), ``"\\n"`` — без
    преобразования."""
    def w(tmp):
        with open(tmp, "x", encoding=encoding, newline=newline) as f:
            f.write(text)
    return write_atomic(path, w, **kw)


def is_link(path) -> bool:
    """Символическая ссылка или точка соединения Windows (junction)."""
    p = os.fspath(path)
    if os.path.islink(p):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(p))


def _is_reparse(path: str) -> bool:
    """Символическая ссылка, точка соединения или иная точка повторного анализа Windows (по lstat, без перехода)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)      # FILE_ATTRIBUTE_REPARSE_POINT


def _parts_inside(root, rel) -> tuple:
    base = Path(os.path.abspath(root))
    p = Path(os.path.abspath(os.path.join(base, os.fspath(rel))))
    for b in (base, Path(os.path.realpath(base))):  # корень доверенный: ссылки выше и в нём самом — его собственные
        try:
            parts = p.relative_to(b).parts
            break
        except ValueError:
            continue
    else:
        raise SafeWriteError(errno.EACCES, "путь вне разрешённого каталога; отклонено", str(p))
    if not parts:
        raise SafeWriteError(errno.EISDIR, "путь совпадает с самим каталогом", str(p))
    return base, parts


def path_inside(root, rel) -> Path:
    """Путь ``rel`` (относительный или абсолютный) внутри ``root``, если ни одна его часть ниже ``root`` не ссылка,
    не точка соединения и не иная точка повторного анализа (проверка через lstat, по ссылкам не переходим); иначе
    ``SafeWriteError``. ``root`` выбирает вызывающий (доверенный каталог). Для путей, которые сообщает менее
    доверенный процесс (модуль в песочнице): DKP OS не читает и не пишет по его указке вне его каталога (аудит R1-6)."""
    base, parts = _parts_inside(root, rel)
    cur = base
    for part in parts:
        cur = cur / part
        if _is_reparse(str(cur)):
            raise SafeWriteError(errno.ELOOP, "в пути ссылка или точка соединения; отклонено", str(cur))
    return cur


def _same_file(a, b) -> bool:
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _posix_dir_chain(base: Path, parts, create: bool) -> int:
    """Дескриптор каталога ``base/parts...``: каждый следующий открывается относительно предыдущего с O_NOFOLLOW —
    подмена части пути ссылкой во время обхода невозможна. ``create`` — недостающие каталоги создаются (0700)."""
    dfd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=dfd)
                except FileExistsError:
                    pass
            nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _O_NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
        return dfd
    except BaseException:
        os.close(dfd)
        raise


_POSIX_AT = os.name != "nt" and bool(_O_NOFOLLOW) and hasattr(os, "O_DIRECTORY")


def open_inside(root, rel):
    """Открыть на чтение обычный файл внутри ``root``, не переходя по ссылкам (``path_inside``). POSIX: цепочка
    ``openat`` с O_NOFOLLOW. Windows: проверка до и после открытия и совпадение открытого файла с проверенным
    (том и номер файла). Не обычный файл и файл с несколькими жёсткими ссылками — отказ. Двоичный файловый объект."""
    p = path_inside(root, rel)
    base, parts = _parts_inside(root, rel)
    before = None
    if _POSIX_AT:
        dfd = _posix_dir_chain(base, parts[:-1], create=False)
        try:
            fd = os.open(parts[-1], os.O_RDONLY | _O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=dfd)
        finally:
            os.close(dfd)
    else:
        before = os.lstat(p)
        fd = os.open(p, os.O_RDONLY | _O_BINARY)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise SafeWriteError(errno.EINVAL, "не обычный файл или у файла несколько имён; отклонено", str(p))
        if before is not None:
            after = os.lstat(path_inside(root, rel))
            if not (_same_file(st, before) and _same_file(st, after)):
                raise SafeWriteError(errno.EBUSY, "файл подменён во время открытия; отклонено", str(p))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def create_inside(root, rel_dir, name: str, writer: Callable[[object], object]) -> Path:
    """Создать новый файл ``root/rel_dir/name`` (без перезаписи: ``FileExistsError``) и записать его через
    ``writer(файл)``, не переходя по ссылкам; недостающие каталоги создаются. POSIX: цепочка ``openat`` с O_NOFOLLOW
    и ``O_EXCL``. Windows: проверки пути до и после создания и совпадение созданного файла с файлом по пути, иначе
    отказ. При ошибке созданный файл удаляется. Для записи в каталог, куда пишет и менее доверенный процесс."""
    if not name or name in (".", "..") or any(c in name for c in "/\\:\0"):
        raise SafeWriteError(errno.EINVAL, "недопустимое имя файла", name)
    base = Path(os.path.abspath(root))
    rel_parts = Path(os.fspath(rel_dir)).parts if rel_dir else ()
    if any(x in ("..", ".") for x in rel_parts) or (rel_parts and Path(os.fspath(rel_dir)).is_absolute()):
        raise SafeWriteError(errno.EACCES, "каталог вне разрешённого; отклонено", os.fspath(rel_dir))
    target = base.joinpath(*rel_parts, name)
    if _POSIX_AT:
        dfd = _posix_dir_chain(base, rel_parts, create=True)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, _NEW_FILE_MODE, dir_fd=dfd)
            try:
                with os.fdopen(fd, "wb") as f:
                    writer(f)
                    f.flush()
                    os.fsync(f.fileno())
            except BaseException:
                try:
                    os.unlink(name, dir_fd=dfd)
                except OSError:
                    pass
                raise
        finally:
            os.close(dfd)
        return target
    cur = base
    for part in rel_parts:
        cur = cur / part
        if _is_reparse(str(cur)):
            raise SafeWriteError(errno.ELOOP, "в пути ссылка или точка соединения; отклонено", str(cur))
        try:
            os.mkdir(cur)
        except FileExistsError:
            pass
    fd = os.open(path_inside(base, target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, _NEW_FILE_MODE)
    f = os.fdopen(fd, "wb")
    ok = False
    st = None
    try:
        st = os.fstat(fd)
        if not _same_file(st, os.lstat(path_inside(base, target))):
            raise SafeWriteError(errno.EBUSY, "каталог подменён во время записи; отклонено", str(target))
        writer(f)
        f.flush()
        os.fsync(fd)
        ok = True
    finally:
        f.close()
        if not ok and st is not None:
            try:
                if _same_file(st, os.lstat(path_inside(base, target))):   # удаляем только созданный здесь файл
                    os.remove(target)
            except OSError:
                pass
    return target


def move_dir(src, dst) -> None:
    """Переместить каталог в пределах одного тома одним переименованием (восстановление данных из копии).

    ``src`` — каталог, не ссылка; ``dst`` не существует (ничего не перезаписывается). При ошибке ОС ничего
    не меняется — вызывающий откатывает уже выполненные перемещения."""
    s, d = os.fspath(src), os.fspath(dst)
    if is_link(s) or not os.path.isdir(s):
        raise NotADirectoryError(s)
    if os.path.lexists(d):
        raise FileExistsError(d)
    os.rename(s, d)


def remove_links_inside(root) -> int:
    """Удалить все символические ссылки и точки соединения внутри ``root``, **не заходя по ним**.

    Вызывается перед удалением каталога внешними программами: ``git worktree remove --force`` проходит
    по точке соединения и удаляет содержимое её цели (S-23 §4, анализ угроз 2J). Цели ссылок не меняются.
    Возвращает число удалённых ссылок."""
    n = 0
    root = os.fspath(root)
    if is_link(root):
        return 0   # сам корень — ссылка: его удаляет вызывающий как ссылку, внутрь не заходим
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        for name in list(dirnames):
            full = os.path.join(dirpath, name)
            if is_link(full):
                try:
                    os.rmdir(full)          # ссылка на каталог и точка соединения удаляются без цели
                except OSError:
                    os.unlink(full)
                dirnames.remove(name)
                n += 1
        for name in filenames:
            full = os.path.join(dirpath, name)
            if is_link(full):
                os.unlink(full)
                n += 1
    return n
