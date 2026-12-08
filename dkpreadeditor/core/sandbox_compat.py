# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Совместимость Python-процессов с изолированной средой Windows (S-26: без снижения изоляции).

В AppContainer у обычных программ на Python три несовместимости:

1. **Нулевое устройство** (``NUL``, ``os.devnull``) не открывается: ACL устройства не разрешает доступ пакетам
   приложений, изменить его можно только правами администратора и для всей системы. На нём построены захват
   вывода pytest, ``subprocess.DEVNULL`` и многое другое.
2. **Каталоги с правами 0o700** (``os.mkdir(путь, 0o700)``, а значит ``tempfile.mkdtemp`` и временные каталоги
   pytest): Python 3.12.4+ в Windows даёт им ACL «только владелец», и процесс AppContainer теряет доступ к
   каталогу, который сам создал.
3. **Недоступные пути хоста** (родитель рабочей копии, выданной на чтение): ``pathlib`` бросает
   ``PermissionError`` там, где ``os.path`` возвращает ``False`` — так падает сбор тестов pytest.

Изоляция **не ослабляется**. Запуску в AppContainer добавляется каталог совместимости DKP OS (первым в
``PYTHONPATH``; только чтение через capability DKP OS) с ``sitecustomize``. При запуске он проверяет, нужно ли
каждое исправление, и включает только нужные:

* ``NUL``: открытие ``nul``, ``\\\\.\\NUL``, ``<каталог>\\nul`` (``open``, ``io.open``, ``os.open``, ``pathlib``)
  даёт **новый пустой временный файл** в каталоге сеанса: чтение сразу возвращает конец данных, запись
  принимается; файл удаляется при закрытии (``O_TEMPORARY``) и не наследуется;
* 0o700: такой каталог наследует ACL родителя — каталоги сеанса и так закрыты для всех, кроме сеанса;
* ``Path.exists/is_dir/is_file/is_symlink``: недоступный путь — как отсутствующий (как в ``os.path``);
  доступ к нему по-прежнему запрещён;
* собственный ``sitecustomize`` окружения, если он есть, выполняется после исправлений;
* дочерние процессы наследуют окружение и получают те же исправления.

Работает с любым интерпретатором (DKP OS, интерпретатор проекта), ничего не запускает вне песочницы и не
меняет окружения Python. Не действует при запуске с ``-I``, ``-E`` или ``-S`` и для программ не на Python —
они по-прежнему получают отказ (KL-041).
"""
from __future__ import annotations

import os
from pathlib import Path

from . import safefile

ENV_COMPAT = "DKP_SANDBOX_COMPAT"

SHIM = r'''# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# DKP OS: совместимость Python с изолированной средой Windows (dkpreadeditor/core/sandbox_compat.py).
# Создаётся DKP OS; изменения перезаписываются.


def _dkpos_emulate_nul(base):
    import builtins
    import io
    import os

    real_os_open, real_io_open = os.open, io.open
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_BINARY | os.O_TEMPORARY | os.O_NOINHERIT

    def is_nul(path):
        if isinstance(path, int):
            return False
        try:
            p = os.fspath(path)
        except TypeError:
            return False
        if isinstance(p, bytes):
            p = os.fsdecode(p)
        if not isinstance(p, str):
            return False
        return p.replace("/", "\\").rstrip().rsplit("\\", 1)[-1].lower() in ("nul", "nul:")

    def fresh():
        while True:
            path = os.path.join(base, "dkpos-nul-%d-%s" % (os.getpid(), os.urandom(6).hex()))
            try:
                return real_os_open(path, flags, 0o600)
            except FileExistsError:
                continue

    def os_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None and is_nul(path):
            return fresh()
        if dir_fd is None:
            return real_os_open(path, flags, mode)
        return real_os_open(path, flags, mode, dir_fd=dir_fd)

    def io_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True,
                opener=None):
        if is_nul(file):
            return real_io_open(fresh(), mode, buffering, encoding, errors, newline, True)
        return real_io_open(file, mode, buffering, encoding, errors, newline, closefd, opener)

    os.open = os_open
    io.open = io_open
    builtins.open = io_open


def _dkpos_chain():
    """Выполнить следующий ``sitecustomize`` из ``sys.path`` (собственный у окружения), как без DKP OS."""
    import importlib.machinery
    import importlib.util
    import os
    import sys

    def key(p):
        return os.path.normcase(os.path.abspath(p))

    here = key(os.path.dirname(__file__))
    cwd = key(os.getcwd())
    rest = [p for p in sys.path if isinstance(p, str) and p and key(p) not in (here, cwd)]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)


def _dkpos_private_dirs(base):
    """``os.mkdir(путь, 0o700)`` в Windows (Python 3.12.4+) даёт ACL «только владелец» — процесс AppContainer
    теряет доступ к созданному им же каталогу (``tempfile.mkdtemp``, временные каталоги pytest). Если это так,
    такой каталог наследует ACL родителя: каталоги сеанса и так закрыты для всех, кроме сеанса."""
    import os

    probe = os.path.join(base, "dkpos-probe-%d-%s" % (os.getpid(), os.urandom(4).hex()))
    try:
        os.mkdir(probe, 0o700)
    except OSError:
        return
    try:
        os.listdir(probe)
        return                                   # доступ есть — исправление не нужно
    except PermissionError:
        pass
    finally:
        try:
            os.rmdir(probe)
        except OSError:
            pass
    real_mkdir = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        if mode == 0o700:
            mode = 0o777                         # в Windows значим только особый случай 0o700
        if dir_fd is None:
            return real_mkdir(path, mode)
        return real_mkdir(path, mode, dir_fd=dir_fd)

    os.mkdir = mkdir


def _dkpos_hidden_paths():
    """Пути хоста вне выданных песочнице (например, родитель рабочей копии) AppContainer не открывает:
    ``os.path.exists/isdir/isfile`` в этом случае возвращают ``False``, а ``pathlib`` Python 3.12 бросает
    ``PermissionError`` (так падает сбор тестов pytest). Для ``Path.exists/is_dir/is_file/is_symlink``
    недоступный путь — как отсутствующий, как в ``os.path``."""
    import pathlib

    def wrap(name):
        real = getattr(pathlib.Path, name)

        def check(self, *args, **kwargs):
            try:
                return real(self, *args, **kwargs)
            except PermissionError:
                return False

        check.__name__, check.__qualname__, check.__doc__ = real.__name__, real.__qualname__, real.__doc__
        setattr(pathlib.Path, name, check)

    for name in ("exists", "is_dir", "is_file", "is_symlink"):
        wrap(name)


def _dkpos_main():
    import os

    base = os.environ.get("DKP_SANDBOX_COMPAT")
    if os.name == "nt" and base and os.path.isdir(base):
        try:
            os.close(os.open("nul", os.O_RDWR))
        except OSError:
            _dkpos_emulate_nul(base)
            _dkpos_hidden_paths()                # NUL закрыт — значит, процесс в AppContainer
        _dkpos_private_dirs(base)
    _dkpos_chain()


_dkpos_main()
'''


def ensure_shim(base_dir) -> str:
    """Каталог совместимости (только ``sitecustomize.py``) в ``base_dir``; файл перезаписывается при отличии."""
    d = Path(base_dir) / "python-compat"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "sitecustomize.py"
    try:
        same = f.read_text(encoding="utf-8") == SHIM
    except OSError:
        same = False
    if not same:
        safefile.write_text(f, SHIM, newline="\n")
    return str(d)


def apply(env: dict, shim_dir: str, tmp_dir: str) -> dict:
    """Окружение запуска: каталог совместимости первым в ``PYTHONPATH``, ``tmp_dir`` — временный каталог сеанса."""
    env = dict(env)
    rest = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([shim_dir] + ([rest] if rest else []))
    env[ENV_COMPAT] = tmp_dir
    return env
