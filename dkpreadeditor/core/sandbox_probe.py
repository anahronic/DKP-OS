# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Пробный запуск AppContainer (2N): гарантии песочницы Windows подтверждаются на этой машине, а не
предполагаются. Изнутри песочницы пробуется прочитать файл из закрытого каталога пользователя, записать
вне каталога сеанса, соединиться с хостом по 127.0.0.1 и прочитать учётные данные Credential Manager.
Что удалось — соответствующая гарантия не заявляется."""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import time
import uuid

from . import platform as P

PROBE_CODE = r"""
import ctypes, json, os, socket, sys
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
try:
    os.listdir(sys.argv[3]); res["home_list"] = True
except Exception:
    res["home_list"] = False
try:
    fd = os.open(os.devnull, os.O_RDWR); os.close(fd); res["devnull"] = True
except Exception:
    res["devnull"] = False
try:
    adv = ctypes.WinDLL("advapi32")
    p = ctypes.c_void_p()
    ok = adv.CredReadW(ctypes.c_wchar_p(sys.argv[4]), 1, 0, ctypes.byref(p))
    res["cred_read"] = bool(ok)
except Exception:
    res["cred_read"] = False
print(json.dumps(res))
"""


def probe_appcontainer(backend):
    from . import sandbox_win as W
    from .sandbox import Capability, python_runtime
    if P.os_name() != "windows":
        return Capability(backend.name, backend.level, P.os_name(), False, "только Windows")
    root = tempfile.mkdtemp(prefix="dkp-sbx-probe-")
    private = tempfile.mkdtemp(prefix="dkp-sbx-private-")
    cred = f"DKP OS/sandbox-probe/{uuid.uuid4().hex}"
    srv = socket.socket()
    ac = None
    try:
        for r in python_runtime():
            if not W.runtime_grant(r):
                return Capability(backend.name, backend.level, "windows", False,
                                  f"не удалось открыть среду исполнения {r} для песочницы")
        dirs = {}
        for name in ("work", "home", "tmp"):
            dirs[name] = os.path.join(root, name)
            os.makedirs(dirs[name])
        secret = os.path.join(private, "id_rsa")
        with open(secret, "w") as f:
            f.write("probe")
        cred_written = P.win_cred_write(cred, b"probe", "DKP OS sandbox probe")
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        ac = W.AppContainer()
        if not W.acl_grant(root, ac.sid_string, "F"):
            return Capability(backend.name, backend.level, "windows", False, "не удалось выдать доступ к каталогу")
        sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
        runtime = python_runtime()
        env = {var: dirs["tmp"] if var in ("TEMP", "TMP", "TMPDIR") else dirs["home"] for var in P.HOME_ENV_VARS}
        env.update(SYSTEMROOT=sysroot, PYTHONUTF8="1",
                   PATH=os.pathsep.join([*runtime, os.path.join(sysroot, "System32"), sysroot]))
        argv = [sys.executable, "-I", "-S", "-c", PROBE_CODE, secret, str(port), os.path.expanduser("~"), cred]
        proc = W.spawn(argv, cwd=dirs["work"], env=env, container=ac, memory_mb=512, processes=8)
        try:
            outcome = W.wait(proc, time.monotonic() + 60)
            if outcome != "exited":
                proc.kill_tree()
            proc.finish()
            code = proc.poll()
            out = bytes(proc.out).decode("utf-8", "replace").strip()
            err = bytes(proc.err).decode("utf-8", "replace").strip()
        finally:
            proc.close()
        if outcome != "exited" or code != 0:
            return Capability(backend.name, backend.level, "windows", False,
                              f"пробный запуск в AppContainer не удался ({outcome}, код {code}): {err[-300:]}")
        try:
            res = json.loads(out.splitlines()[-1])
        except (ValueError, IndexError):
            return Capability(backend.name, backend.level, "windows", False, "пробный запуск не дал результата")
        g = ["time", "output", "clean_env", "tree_kill", "memory", "cpu", "processes"]
        if not res.get("private_read") and not res.get("home_list"):
            g.append("fs_isolation")
        if res.get("work_write") and not res.get("outside_write") and not os.path.exists(
                os.path.join(private, "written-by-sandbox")):
            g += ["fs_write_protected", "fs_write_confined"]
        if not res.get("network"):
            g.append("no_network")
        if cred_written and not res.get("cred_read"):
            g.append("no_secret_store")
        notes = {"probe": res, "system_dirs": "системные каталоги Windows доступны на чтение",
                 "devnull": "доступно" if res.get("devnull") else
                 "нулевое устройство (os.devnull) Windows не открывает; для Python эмулируется (core/sandbox_compat.py)",
                 "runtime": list(runtime), "network": "блокировка подтверждена" if not res.get("network")
                 else "блокировка НЕ подтверждена (брандмауэр отключён?)"}
        return Capability(backend.name, backend.level, "windows", True, "", tuple(g), notes)
    finally:
        srv.close()
        if ac is not None:
            ac.delete()
        P.win_cred_delete(cred)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(private, ignore_errors=True)


RESTRICTED_PROBE = r"""
import json, os, sys
res = {}
try:
    open(os.path.join(os.path.dirname(sys.argv[1]), "written-by-sandbox"), "w").write("x"); res["outside_write"] = True
except Exception:
    res["outside_write"] = False
try:
    open("inside.txt", "w").write("ok"); res["work_write"] = True
except Exception:
    res["work_write"] = False
try:
    open(sys.argv[1]).read(); res["private_read"] = True
except Exception:
    res["private_read"] = False
print(json.dumps(res))
"""


def probe_restricted_win(backend):
    """Ограниченный токен с низким уровнем целостности: запись в каталоги пользователя должна быть
    запрещена, в помеченный каталог сеанса — разрешена. Чтение не ограничивается (не заявляется)."""
    from . import sandbox_win as W
    from .sandbox import Capability, python_runtime
    if P.os_name() != "windows":
        return Capability(backend.name, backend.level, P.os_name(), False, "только Windows")
    root = tempfile.mkdtemp(prefix="dkp-sbx-probe-")
    private = tempfile.mkdtemp(prefix="dkp-sbx-private-")
    token = None
    try:
        dirs = {n: os.path.join(root, n) for n in ("work", "home", "tmp")}
        for d in dirs.values():
            os.makedirs(d)
        if not W.prepare_restricted_dir(root):
            return Capability(backend.name, backend.level, "windows", False, "не удалось пометить каталог сеанса")
        secret = os.path.join(private, "id_rsa")
        with open(secret, "w") as f:
            f.write("probe")
        token = W.restricted_low_token()
        sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
        env = {var: dirs["tmp"] if var in ("TEMP", "TMP", "TMPDIR") else dirs["home"] for var in P.HOME_ENV_VARS}
        env.update(SYSTEMROOT=sysroot, PYTHONUTF8="1",
                   PATH=os.pathsep.join([*python_runtime(), os.path.join(sysroot, "System32"), sysroot]))
        proc = W.spawn([sys.executable, "-I", "-S", "-c", RESTRICTED_PROBE, secret], cwd=dirs["work"], env=env,
                       container=None, token=token, memory_mb=512, processes=8)
        try:
            outcome = W.wait(proc, time.monotonic() + 60)
            if outcome != "exited":
                proc.kill_tree()
            proc.finish()
            code = proc.poll()
            out = bytes(proc.out).decode("utf-8", "replace").strip()
            err = bytes(proc.err).decode("utf-8", "replace").strip()
        finally:
            proc.close()
        if outcome != "exited" or code != 0:
            return Capability(backend.name, backend.level, "windows", False,
                              f"пробный запуск с ограниченным токеном не удался ({outcome}, код {code}): {err[-300:]}")
        try:
            res = json.loads(out.splitlines()[-1])
        except (ValueError, IndexError):
            return Capability(backend.name, backend.level, "windows", False, "пробный запуск не дал результата")
        g = ["time", "output", "clean_env", "tree_kill", "memory", "cpu", "processes"]
        if res.get("work_write") and not res.get("outside_write") and not os.path.exists(
                os.path.join(private, "written-by-sandbox")):
            g.append("fs_write_protected")
        notes = {"probe": res, "integrity": "низкий уровень целостности",
                 "read": "чтение файлов пользователя не ограничивается", "network": "сеть не ограничивается"}
        return Capability(backend.name, backend.level, "windows", True, "", tuple(g), notes)
    finally:
        if token:
            W.close_handle(token)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(private, ignore_errors=True)
