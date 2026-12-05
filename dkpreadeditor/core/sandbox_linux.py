# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Платформенный слой песочницы для Linux (2N, S-25 §5.3): bubblewrap.

Уровень «isolated»: ``bwrap`` (лицензия LGPL-2.0-or-later, вызывается как внешняя программа) создаёт
новые пространства имён пользователя, PID, IPC, UTS, cgroup и — если сеть не разрешена — сети (внутри
только выключенный loopback, хост недоступен даже по 127.0.0.1). Корневая файловая система собирается из
минимума: ``/usr`` и системные библиотеки на чтение, каталоги среды исполнения на чтение, ``/proc``,
``/dev``, временный ``/tmp`` и каталог сеанса на запись. **Домашний каталог, рабочие копии, Stable,
``/run`` (сокеты D-Bus и хранилища секретов), ``/var`` и остальная файловая система не монтируются.**
Окружение — только явно переданное. ``--die-with-parent`` и отдельная группа процессов: отмена и
завершение DKP OS завершают всё дерево. Пределы памяти — ``RLIMIT_AS``; число процессов и доля процессора
без делегированной cgroup не ограничиваются (гарантии не заявляются).

Пробный запуск (``probe``) проверяет на этой машине: запуск вообще возможен (непривилегированные
пространства имён пользователя могут быть запрещены, например AppArmor в Ubuntu 24.04), файл вне
песочницы не виден, запись вне каталога сеанса невозможна, соединение с хостом не проходит, сокетов
хранилища секретов нет. Что не подтверждено — не заявляется.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile

from . import platform as P

SYSTEM_DIRS = ("bin", "sbin", "lib", "lib32", "lib64", "libx32")
ETC_FILES = ("ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives", "localtime", "nsswitch.conf",
             "passwd", "group", "hosts", "mime.types")


def bwrap_path() -> str | None:
    return shutil.which("bwrap") if P.os_name() == "linux" else None


def bwrap_argv(argv: list, *, dirs: dict, runtime=(), read_only=(), network: bool = False,
               exe: str | None = None) -> list:
    """Команда ``bwrap … -- argv`` для сеанса ``dirs`` (``work``, ``home``, ``tmp``)."""
    cmd = [exe or bwrap_path() or "bwrap", "--unshare-user", "--unshare-ipc", "--unshare-pid", "--unshare-uts",
           "--unshare-cgroup-try", "--die-with-parent", "--new-session"]
    if not network:
        cmd.append("--unshare-net")
    cmd += ["--ro-bind", "/usr", "/usr"]
    for d in SYSTEM_DIRS:
        p = "/" + d
        if os.path.islink(p):
            cmd += ["--symlink", os.readlink(p), p]
        elif os.path.isdir(p):
            cmd += ["--ro-bind", p, p]
    for f in ETC_FILES:
        p = "/etc/" + f
        if os.path.exists(p):
            cmd += ["--ro-bind", p, p]
    cmd += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    seen = set()
    for r in list(runtime) + list(read_only):
        r = os.path.realpath(str(r))
        if r in seen or not os.path.exists(r):
            continue
        seen.add(r)
        cmd += ["--ro-bind", r, r]
    for name in ("work", "home", "tmp"):
        cmd += ["--bind", dirs[name], dirs[name]]
    cmd += ["--chdir", dirs["work"], "--"]
    return cmd + [str(a) for a in argv]


PROBE_CODE = r"""
import json, os, socket, sys
res = {}
try:
    open(sys.argv[1]).read(); res["private_read"] = True
except Exception:
    res["private_read"] = False
try:
    open(os.path.join(os.path.dirname(sys.argv[1]), "written-by-sandbox"), "w").write("x"); res["outside_write"] = True
except Exception:
    res["outside_write"] = False
try:
    open("inside.txt", "w").write("ok"); res["work_write"] = True
except Exception:
    res["work_write"] = False
s = socket.socket(); s.settimeout(2)
try:
    s.connect(("127.0.0.1", int(sys.argv[2]))); res["network"] = True
except Exception:
    res["network"] = False
res["secret_store_socket"] = os.path.exists("/run/user") or bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
res["home_visible"] = os.path.exists(sys.argv[3])
print(json.dumps(res))
"""


def probe(backend):
    """Проверить bubblewrap на этой машине и вернуть ``Capability`` с подтверждёнными гарантиями."""
    from .sandbox import Capability
    exe = bwrap_path()
    if P.os_name() != "linux":
        return Capability(backend.name, backend.level, P.os_name(), False, "только Linux")
    if not exe:
        return Capability(backend.name, backend.level, "linux", False,
                          "bubblewrap (bwrap) не установлен — установите пакет bubblewrap")
    root = tempfile.mkdtemp(prefix="dkp-sbx-probe-")
    private = tempfile.mkdtemp(prefix="dkp-sbx-private-")
    srv = socket.socket()
    try:
        dirs = {}
        for name in ("work", "home", "tmp"):
            dirs[name] = os.path.join(root, name)
            os.makedirs(dirs[name])
        secret = os.path.join(private, "id_rsa")
        with open(secret, "w") as f:
            f.write("probe")
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        runtime = tuple({os.path.normpath(sys.base_prefix), os.path.normpath(sys.prefix)})
        cmd = bwrap_argv([sys.executable, "-I", "-S", "-c", PROBE_CODE, secret, str(port), os.path.expanduser("~")],
                         dirs=dirs, runtime=runtime, exe=exe)
        env = {"PATH": "/usr/bin:/bin", "HOME": dirs["home"], "TMPDIR": dirs["tmp"], "LANG": "C.UTF-8"}
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=30, env=env, cwd=dirs["work"])
        except (OSError, subprocess.TimeoutExpired) as e:
            return Capability(backend.name, backend.level, "linux", False, f"bwrap не запускается: {e}")
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()[:300]
            return Capability(backend.name, backend.level, "linux", False,
                              "bwrap не создаёт пространства имён (непривилегированные пространства имён "
                              f"пользователя запрещены?): {err}")
        import json
        try:
            res = json.loads((r.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return Capability(backend.name, backend.level, "linux", False, "пробный запуск не дал результата")
        g = ["time", "output", "clean_env", "tree_kill", "memory"]
        if not res.get("private_read") and not res.get("home_visible"):
            g.append("fs_isolation")
        if res.get("work_write") and not res.get("outside_write") and not os.path.exists(
                os.path.join(private, "written-by-sandbox")):
            g.append("fs_write_confined")
        if not res.get("network"):
            g.append("no_network")
        if not res.get("secret_store_socket"):
            g.append("no_secret_store")
        notes = {"bwrap": exe, "probe": res, "processes": "не ограничивается без делегированной cgroup",
                 "cpu": "не ограничивается без делегированной cgroup", "syscalls": "фильтр seccomp не применяется"}
        return Capability(backend.name, backend.level, "linux", True, "", tuple(g), notes)
    finally:
        srv.close()
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(private, ignore_errors=True)
