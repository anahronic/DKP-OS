# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Платформенный слой песочницы для Windows (2N, S-25 §5.3): AppContainer.

Это часть слоя платформы (как ``core/platform.py``): вызовы WinAPI через ``ctypes`` собраны здесь.

**Уровень «isolated» — AppContainer.** Процесс запускается в отдельном AppContainer (свой SID на каждый
сеанс; профиль создаётся перед запуском и удаляется после). Что это даёт и что проверяется тестами:

* **Файлы.** Процесс AppContainer открывает только объекты, ACL которых разрешает его SID, его
  capability или группу «ALL APPLICATION PACKAGES». Каталоги пользователя (профиль, рабочие копии,
  Stable, временные файлы) этого не разрешают — недоступны и на чтение. Разрешается: каталог сеанса
  (полный доступ только SID этого сеанса — сеансы не видят файлы друг друга) и среда исполнения
  (интерпретатор): чтение для собственной capability ``dkposSandboxRuntime`` выдаётся один раз и
  учитывается (``runtime_grant``/``runtime_revoke``). Системные каталоги Windows доступны на чтение
  (как всем приложениям AppContainer) — это не данные пользователя.
* **Сеть.** У AppContainer нет сетевых capability: исходящие соединения, в том числе на loopback,
  блокирует Windows Filtering Platform. Это проверяется пробным запуском (``probe``): если блокировка не
  подтверждена (например, отключён брандмауэр), гарантия «без сети» не заявляется.
* **Окружение** строится с нуля; дескрипторы — только явно переданные (``PROC_THREAD_ATTRIBUTE_HANDLE_LIST``).
* **Ресурсы** — объект задания: память, доля процессора, число процессов, завершение всего дерева.
* Хранилище секретов ОС (Credential Manager) для AppContainer недоступно; права администратора не нужны.

Модуль не импортирует Qt. Все функции на других ОС возвращают «недоступно».
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid

from . import platform as P

CAPABILITY = "dkposSandboxRuntime"        # собственная capability: чтение среды исполнения
PROFILE_PREFIX = "DKPOS.Sandbox."
HRESULT_ALREADY_EXISTS = 0x800700B7


def available() -> bool:
    return P.os_name() == "windows"


# ---------------------------------------------------------------------- ctypes
_API = None


def _api():
    global _API
    if _API is not None:
        return _API
    import ctypes
    from ctypes import wintypes as wt
    PSID = ctypes.c_void_p

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", PSID), ("Attributes", wt.DWORD)]

    class SECURITY_CAPABILITIES(ctypes.Structure):
        _fields_ = [("AppContainerSid", PSID), ("Capabilities", ctypes.POINTER(SID_AND_ATTRIBUTES)),
                    ("CapabilityCount", wt.DWORD), ("Reserved", wt.DWORD)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
                    ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                    ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                    ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                    ("hStdError", wt.HANDLE)]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD),
                    ("dwThreadId", wt.DWORD)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wt.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wt.BOOL)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    uenv = ctypes.WinDLL("userenv", use_last_error=True)
    kb = ctypes.WinDLL("kernelbase", use_last_error=True)
    uenv.CreateAppContainerProfile.argtypes = (wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD,
                                               ctypes.POINTER(PSID))
    uenv.CreateAppContainerProfile.restype = ctypes.c_long
    uenv.DeriveAppContainerSidFromAppContainerName.argtypes = (wt.LPCWSTR, ctypes.POINTER(PSID))
    uenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    uenv.DeleteAppContainerProfile.argtypes = (wt.LPCWSTR,)
    uenv.DeleteAppContainerProfile.restype = ctypes.c_long
    adv.ConvertSidToStringSidW.argtypes = (PSID, ctypes.POINTER(wt.LPWSTR))
    adv.FreeSid.argtypes = (PSID,)
    adv.FreeSid.restype = ctypes.c_void_p
    k32.LocalFree.argtypes = (ctypes.c_void_p,)
    k32.LocalFree.restype = ctypes.c_void_p
    kb.DeriveCapabilitySidsFromName.argtypes = (wt.LPCWSTR, ctypes.POINTER(ctypes.POINTER(PSID)),
                                                ctypes.POINTER(wt.DWORD), ctypes.POINTER(ctypes.POINTER(PSID)),
                                                ctypes.POINTER(wt.DWORD))
    k32.InitializeProcThreadAttributeList.argtypes = (ctypes.c_void_p, wt.DWORD, wt.DWORD,
                                                      ctypes.POINTER(ctypes.c_size_t))
    k32.UpdateProcThreadAttribute.argtypes = (ctypes.c_void_p, wt.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                              ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p)
    k32.DeleteProcThreadAttributeList.argtypes = (ctypes.c_void_p,)
    k32.CreateProcessW.argtypes = (wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL, wt.DWORD,
                                   ctypes.c_void_p, wt.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW),
                                   ctypes.POINTER(PROCESS_INFORMATION))
    k32.CreatePipe.argtypes = (ctypes.POINTER(wt.HANDLE), ctypes.POINTER(wt.HANDLE),
                               ctypes.POINTER(SECURITY_ATTRIBUTES), wt.DWORD)
    k32.SetHandleInformation.argtypes = (wt.HANDLE, wt.DWORD, wt.DWORD)
    k32.CreateFileW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES), wt.DWORD,
                                wt.DWORD, wt.HANDLE)
    k32.CreateFileW.restype = wt.HANDLE
    k32.ResumeThread.argtypes = (wt.HANDLE,)
    k32.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
    k32.WaitForSingleObject.restype = wt.DWORD
    k32.GetExitCodeProcess.argtypes = (wt.HANDLE, ctypes.POINTER(wt.DWORD))
    k32.CloseHandle.argtypes = (wt.HANDLE,)
    k32.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
    k32.TerminateProcess.argtypes = (wt.HANDLE, wt.UINT)
    k32.GetCurrentProcess.restype = wt.HANDLE
    adv.OpenProcessToken.argtypes = (wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE))
    adv.CreateRestrictedToken.argtypes = (wt.HANDLE, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p,
                                          wt.DWORD, ctypes.c_void_p, ctypes.POINTER(wt.HANDLE))
    adv.ConvertStringSidToSidW.argtypes = (wt.LPCWSTR, ctypes.POINTER(PSID))
    adv.GetLengthSid.argtypes = (PSID,)
    adv.GetLengthSid.restype = wt.DWORD
    adv.SetTokenInformation.argtypes = (wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD)
    adv.CreateProcessAsUserW.argtypes = (wt.HANDLE, wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL,
                                         wt.DWORD, ctypes.c_void_p, wt.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW),
                                         ctypes.POINTER(PROCESS_INFORMATION))
    _API = dict(ctypes=ctypes, wt=wt, k32=k32, adv=adv, uenv=uenv, kb=kb, SID_AND_ATTRIBUTES=SID_AND_ATTRIBUTES,
                SECURITY_CAPABILITIES=SECURITY_CAPABILITIES, STARTUPINFOEXW=STARTUPINFOEXW,
                PROCESS_INFORMATION=PROCESS_INFORMATION, SECURITY_ATTRIBUTES=SECURITY_ATTRIBUTES)
    return _API


def _sid_string(sid) -> str:
    a = _api()
    s = a["wt"].LPWSTR()
    if not a["adv"].ConvertSidToStringSidW(sid, a["ctypes"].byref(s)):
        raise a["ctypes"].WinError(a["ctypes"].get_last_error())
    try:
        return s.value
    finally:
        a["k32"].LocalFree(s)


class _CapabilitySid:
    """SID собственной capability (``DeriveCapabilitySidsFromName``). Память освобождается в ``close``."""

    def __init__(self, name: str):
        a = _api()
        ctypes, wt = a["ctypes"], a["wt"]
        PSID = ctypes.c_void_p
        self._groups, self._ng = ctypes.POINTER(PSID)(), wt.DWORD()
        self._caps, self._nc = ctypes.POINTER(PSID)(), wt.DWORD()
        if not a["kb"].DeriveCapabilitySidsFromName(name, ctypes.byref(self._groups), ctypes.byref(self._ng),
                                                    ctypes.byref(self._caps), ctypes.byref(self._nc)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.sid = self._caps[0]
        self.string = _sid_string(self.sid)

    def close(self):
        a = _api()
        for arr, n in ((self._groups, self._ng.value), (self._caps, self._nc.value)):
            if arr:
                for i in range(n):
                    a["k32"].LocalFree(arr[i])
                a["k32"].LocalFree(arr)
        self._groups = self._caps = None


_RUNTIME_SID = None


def capability_sid_string() -> str:
    """Строковый SID capability среды исполнения (для ACL)."""
    global _RUNTIME_SID
    if _RUNTIME_SID is None:
        cap = _CapabilitySid(CAPABILITY)
        _RUNTIME_SID = cap.string
        cap.close()
    return _RUNTIME_SID


# ---------------------------------------------------------------------- ACL (icacls — системная программа)
def _icacls() -> str:
    return os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "icacls.exe")


def acl_has(path: str, sid: str) -> bool:
    r = subprocess.run([_icacls(), path], capture_output=True, text=True, errors="replace",
                       creationflags=P.popen_flags())
    return r.returncode == 0 and sid in r.stdout


ALL_APP_PACKAGES = "S-1-15-2-1"
ALL_RESTRICTED_APP_PACKAGES = "S-1-15-2-2"      # LPAC (less privileged AppContainer) sees only these grants
_READ_MASK = 0x0001 | 0x80000000 | 0x10000000          # FILE_LIST_DIRECTORY/READ_DATA, GENERIC_READ, GENERIC_ALL
_EXEC_MASK = 0x0020 | 0x20000000 | 0x10000000          # FILE_TRAVERSE/EXECUTE, GENERIC_EXECUTE, GENERIC_ALL


def readable_by_all_app_packages(path: str, sid: str = ALL_APP_PACKAGES) -> bool:
    """Каталог уже открыт на чтение каждому AppContainer (ALL APPLICATION PACKAGES, так устроены
    ``Program Files`` и ``Common Files``): разрешающая запись для каталога и наследуемая — для его содержимого,
    без запрещающих. Права меняет только владелец/администратор, поэтому для таких каталогов выдача права
    контейнеру не нужна и невозможна. Проверка по SID (DACL через Win32 API), без зависимости от языка системы.
    ``sid=ALL_RESTRICTED_APP_PACKAGES`` — то же для LPAC: ``Common Files`` открыт и ему (аудит R1-5), поэтому
    скрыть системные папки плагинов от песочницы ни AppContainer, ни LPAC не может."""
    a = _api()
    ctypes, wt, adv, k32 = a["ctypes"], a["wt"], a["adv"], a["k32"]
    PSID = ctypes.c_void_p
    adv.GetNamedSecurityInfoW.argtypes = (wt.LPCWSTR, ctypes.c_int, wt.DWORD, ctypes.POINTER(PSID),
                                          ctypes.POINTER(PSID), ctypes.POINTER(ctypes.c_void_p),
                                          ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p))
    adv.GetNamedSecurityInfoW.restype = wt.DWORD
    adv.GetAce.argtypes = (ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p))
    adv.EqualSid.argtypes = (PSID, PSID)
    aap = PSID()
    if not adv.ConvertStringSidToSidW(sid, ctypes.byref(aap)):
        return False
    sd, dacl = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        # SE_FILE_OBJECT = 1, DACL_SECURITY_INFORMATION = 4
        if adv.GetNamedSecurityInfoW(path, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd)) != 0:
            return False
        if not dacl.value:
            return False                    # пустой DACL (доступ всем) не принимаем: необычно, решает владелец
        count = ctypes.cast(dacl.value + 4, ctypes.POINTER(ctypes.c_uint16))[0]     # ACL.AceCount
        self_ok = kids_ok = False
        for i in range(count):
            ace = ctypes.c_void_p()
            if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                return False
            hdr = ctypes.cast(ace.value, ctypes.POINTER(ctypes.c_uint8))
            ace_type, flags = hdr[0], hdr[1]
            if ace_type not in (0, 1):      # ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE
                continue
            if not adv.EqualSid(ctypes.c_void_p(ace.value + 8), aap):
                continue
            if ace_type == 1:
                return False                # запрещающая запись — не обходим
            mask = ctypes.cast(ace.value + 4, ctypes.POINTER(ctypes.c_uint32))[0]
            if not (mask & _READ_MASK and mask & _EXEC_MASK):
                continue
            if not flags & 0x08:            # INHERIT_ONLY_ACE: к самому каталогу не относится
                self_ok = True
            if flags & 0x01 and flags & 0x02:   # OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE
                kids_ok = True
        return self_ok and kids_ok
    finally:
        if sd.value:
            k32.LocalFree(sd)
        k32.LocalFree(aap)


def acl_grant(path: str, sid: str, rights: str = "RX") -> bool:
    """Наследуемое разрешение (каталог и всё внутри) для SID. ``rights``: ``RX`` или ``F``."""
    r = subprocess.run([_icacls(), path, "/grant", f"*{sid}:(OI)(CI)({rights})", "/Q"], capture_output=True,
                       text=True, errors="replace", creationflags=P.popen_flags())
    return r.returncode == 0


def acl_revoke(path: str, sid: str) -> bool:
    r = subprocess.run([_icacls(), path, "/remove:g", f"*{sid}", "/Q"], capture_output=True, text=True,
                       errors="replace", creationflags=P.popen_flags())
    return r.returncode == 0


def runtime_grant(path: str) -> bool:
    """Разрешить чтение и запуск ``path`` (каталог среды исполнения) процессам песочницы — только через
    capability DKP OS: другим AppContainer и сеансам это ничего не даёт. Повторно не выдаётся."""
    sid = capability_sid_string()
    return acl_has(path, sid) or acl_grant(path, sid, "RX")


def runtime_grant_file(path: str) -> bool:
    """Файл в каталоге среды исполнения читается по разрешению каталога. Файл, записанный через временный
    каталог (``safefile``: ``mkdtemp`` с правами только владельца), приносит собственный явный ACL и
    наследуемое разрешение не получает — тогда ACL файла сбрасывается на наследуемый от каталога."""
    sid = capability_sid_string()
    if acl_has(path, sid):
        return True
    r = subprocess.run([_icacls(), path, "/reset", "/Q"], capture_output=True, text=True, errors="replace",
                       creationflags=P.popen_flags())
    return r.returncode == 0 and acl_has(path, sid)


def runtime_revoke(path: str) -> bool:
    return acl_revoke(path, capability_sid_string())


# ---------------------------------------------------------------------- профиль AppContainer
class AppContainer:
    """Профиль AppContainer одного сеанса: создаётся в конструкторе, удаляется ``delete``."""

    def __init__(self, name: str | None = None):
        a = _api()
        ctypes = a["ctypes"]
        self.name = name or PROFILE_PREFIX + uuid.uuid4().hex[:16]
        self.sid = ctypes.c_void_p()
        hr = a["uenv"].CreateAppContainerProfile(self.name, self.name, "DKP OS sandbox session", None, 0,
                                                ctypes.byref(self.sid)) & 0xFFFFFFFF
        if hr == HRESULT_ALREADY_EXISTS:
            hr = a["uenv"].DeriveAppContainerSidFromAppContainerName(self.name, ctypes.byref(self.sid)) & 0xFFFFFFFF
        if hr != 0:
            raise OSError(f"CreateAppContainerProfile: 0x{hr:08X}")
        self.sid_string = _sid_string(self.sid)

    def delete(self) -> bool:
        a = _api()
        if self.sid:
            a["adv"].FreeSid(self.sid)
            self.sid = a["ctypes"].c_void_p()
        return delete_profile(self.name)


def delete_profile(name: str) -> bool:
    if not available():
        return False
    try:
        return (_api()["uenv"].DeleteAppContainerProfile(name) & 0xFFFFFFFF) == 0
    except OSError:
        return False


# ---------------------------------------------------------------------- ограниченный токен (restricted-process)
LOW_INTEGRITY_SID = "S-1-16-4096"


def restricted_low_token():
    """Первичный токен: копия токена пользователя без привилегий (``DISABLE_MAX_PRIVILEGE``), группы
    администраторов — только для запрета (``LUA_TOKEN``), **низкий уровень целостности**. Такой процесс
    не может изменять объекты обычного уровня (файлы и каталоги пользователя, реестр HKCU) — только то,
    что помечено низким уровнем. Чтение файлов пользователя он не ограничивает. Закрыть — ``close_handle``."""
    a = _api()
    ctypes, wt, adv, k32 = a["ctypes"], a["wt"], a["adv"], a["k32"]
    tok, restricted = wt.HANDLE(), wt.HANDLE()
    # TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ASSIGN_PRIMARY | TOKEN_ADJUST_DEFAULT
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0002 | 0x0008 | 0x0001 | 0x0080, ctypes.byref(tok)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not adv.CreateRestrictedToken(tok, 0x1 | 0x4, 0, None, 0, None, 0, None, ctypes.byref(restricted)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(tok)
    sid = ctypes.c_void_p()
    if not adv.ConvertStringSidToSidW(LOW_INTEGRITY_SID, ctypes.byref(sid)):
        k32.CloseHandle(restricted)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        label = a["SID_AND_ATTRIBUTES"](sid, 0x20)          # SE_GROUP_INTEGRITY
        size = ctypes.sizeof(label) + adv.GetLengthSid(sid)
        if not adv.SetTokenInformation(restricted, 25, ctypes.byref(label), size):   # TokenIntegrityLevel
            k32.CloseHandle(restricted)
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.LocalFree(sid)
    return restricted.value


def current_user_sid() -> str:
    """Строковый SID пользователя текущего процесса (``TokenUser``)."""
    a = _api()
    ctypes, wt, adv, k32 = a["ctypes"], a["wt"], a["adv"], a["k32"]
    tok = wt.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):   # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wt.DWORD()
        adv.GetTokenInformation.argtypes = (wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
                                            ctypes.POINTER(wt.DWORD))
        adv.GetTokenInformation(tok, 1, None, 0, ctypes.byref(size))                    # TokenUser
        buf = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(tok, 1, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        return _sid_string(sid)
    finally:
        k32.CloseHandle(tok)


def prepare_restricted_dir(path: str) -> bool:
    """Каталог сеанса restricted-process: явный полный доступ SID пользователя (если доступ к профилю дан
    только через группу «Администраторы», ограниченный токен его теряет: группа остаётся лишь для запрета) и
    метка низкого уровня целостности. Доступа к чему-либо вне каталога это не добавляет."""
    return acl_grant(path, current_user_sid(), "F") and label_low(path)


def close_handle(h):
    if h:
        _api()["k32"].CloseHandle(h)


def label_low(path: str) -> bool:
    """Пометить каталог низким уровнем целостности (наследуемо): процесс restricted-process может писать сюда."""
    r = subprocess.run([_icacls(), path, "/setintegritylevel", "(OI)(CI)L", "/Q"], capture_output=True, text=True,
                       errors="replace", creationflags=P.popen_flags())
    return r.returncode == 0


# ---------------------------------------------------------------------- запуск процесса
STDERR_TAIL = 65536     # длительный сеанс (канал): хранится только хвост stderr


class WinSandboxProcess:
    """Процесс, запущенный ``spawn``: ожидание, завершение дерева (объект задания), вывод с ограничением.
    С ``channel`` (длительный сеанс): stdout целиком уходит в ``channel.feed`` (пустой кусок — конец потока),
    от stderr хранится хвост, ``write``/``close_stdin`` — запись в stdin процесса."""

    def __init__(self, h_process, pid: int, job, out_handle, err_handle, output_limit: int, in_handle=None,
                 channel=None):
        import msvcrt
        self.h_process, self.pid, self.job = h_process, pid, job
        self.own_job = True          # False — объект задания закрывает общий реестр процессов
        self.output_limit = output_limit
        self.out, self.err = bytearray(), bytearray()
        self.truncated = False
        self.channel = channel
        self.stdin = None
        if in_handle is not None:
            self.stdin = os.fdopen(msvcrt.open_osfhandle(in_handle, 0), "wb", buffering=0)
        self._lock = threading.Lock()
        self._threads = []
        for handle, buf in ((out_handle, self.out), (err_handle, self.err)):
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
            t = threading.Thread(target=self._pump, args=(fd, buf), daemon=True)
            t.start()
            self._threads.append(t)

    def _pump(self, fd, buf):
        sink = self.channel.feed if self.channel is not None and buf is self.out else None
        try:
            with os.fdopen(fd, "rb", buffering=0) as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        return
                    if sink is not None:
                        sink(chunk)
                    elif self.channel is not None:
                        with self._lock:
                            buf.extend(chunk)
                            del buf[:-STDERR_TAIL]
                    else:
                        with self._lock:
                            room = self.output_limit - len(self.out) - len(self.err)
                            if room <= 0:
                                self.truncated = True
                                continue   # дочитываем, чтобы процесс не завис на записи; лишнее не храним
                            if len(chunk) > room:
                                self.truncated = True
                            buf.extend(chunk[:room])
        except (OSError, ValueError):
            return
        finally:
            if sink is not None:
                sink(b"")

    def write(self, data: bytes):
        if self.stdin is None:
            raise OSError("у процесса нет канала ввода")
        self.stdin.write(data)

    def close_stdin(self):
        if self.stdin is not None:
            try:
                self.stdin.close()
            except OSError:
                pass

    def poll(self):
        a = _api()
        if a["k32"].WaitForSingleObject(self.h_process, 0) != 0:
            return None
        code = a["wt"].DWORD()
        a["k32"].GetExitCodeProcess(self.h_process, a["ctypes"].byref(code))
        return int(code.value)

    def alive_tree(self) -> bool:
        n = P.win_job_active(self.job) if self.job else None
        if n is not None:
            return n > 0
        return self.poll() is None

    def kill_tree(self):
        if self.job:
            P.win_job_terminate(self.job)
        else:
            _api()["k32"].TerminateProcess(self.h_process, 1)

    def finish(self, timeout: float = 5.0):
        for t in self._threads:
            t.join(timeout)

    def close(self):
        a = _api()
        self.close_stdin()
        if self.h_process:
            a["k32"].CloseHandle(self.h_process)
            self.h_process = None
        if self.job and self.own_job:
            P.win_close_handle(self.job)
        self.job = None


def _env_block(env: dict):
    a = _api()
    items = sorted(env.items(), key=lambda kv: kv[0].upper())
    block = "".join(f"{k}={v}\0" for k, v in items) + "\0"
    return a["ctypes"].create_unicode_buffer(block, len(block))


def spawn(argv: list[str], *, cwd: str, env: dict, container: AppContainer | None, memory_mb=None, cpu_share=None,
          processes=None, output_limit: int = 4_000_000, token=None, channel=None) -> WinSandboxProcess:
    """Запустить ``argv`` в AppContainer ``container`` (``None`` — без него) или под первичным токеном ``token``
    (ограниченный токен restricted-process) с чистым окружением ``env``, в объекте задания с пределами.
    Процесс создаётся приостановленным, помещается в задание и только потом продолжается — все потомки
    тоже в задании. ``channel`` — длительный сеанс: stdin — канал от DKP OS, stdout — в ``channel.feed``."""
    a = _api()
    ctypes, wt, k32 = a["ctypes"], a["wt"], a["k32"]
    job = P.win_job_create(memory_mb, cpu_share, processes=processes, ui_restrict=True)
    if job is None:
        raise OSError("не удалось создать объект задания")
    sa = a["SECURITY_ATTRIBUTES"](ctypes.sizeof(a["SECURITY_ATTRIBUTES"]), None, True)
    out_r, out_w, err_r, err_w = wt.HANDLE(), wt.HANDLE(), wt.HANDLE(), wt.HANDLE()
    in_r, in_w = wt.HANDLE(), wt.HANDLE()
    handles_to_close = []
    try:
        for r, w in ((out_r, out_w), (err_r, err_w)):
            if not k32.CreatePipe(ctypes.byref(r), ctypes.byref(w), ctypes.byref(sa), 0):
                raise ctypes.WinError(ctypes.get_last_error())
            k32.SetHandleInformation(r, 1, 0)        # чтение остаётся у DKP OS, не наследуется
            handles_to_close.append(w)
        if channel is not None:
            if not k32.CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w), ctypes.byref(sa), 0):
                raise ctypes.WinError(ctypes.get_last_error())
            k32.SetHandleInformation(in_w, 1, 0)     # запись остаётся у DKP OS
            nul = in_r
        else:
            nul = k32.CreateFileW("NUL", 0x80000000, 3, ctypes.byref(sa), 3, 0, None)
        handles_to_close.append(nul)
        n_attr = 2 if container is not None else 1
        size = ctypes.c_size_t()
        k32.InitializeProcThreadAttributeList(None, n_attr, 0, ctypes.byref(size))
        alist = ctypes.create_string_buffer(size.value)
        if not k32.InitializeProcThreadAttributeList(alist, n_attr, 0, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        keep = []
        try:
            if container is not None:
                cap = _CapabilitySid(CAPABILITY)
                keep.append(cap)
                caps = (a["SID_AND_ATTRIBUTES"] * 1)()
                caps[0].Sid = cap.sid
                caps[0].Attributes = 0x4                 # SE_GROUP_ENABLED
                sc = a["SECURITY_CAPABILITIES"](container.sid, caps, 1, 0)
                keep += [caps, sc]
                if not k32.UpdateProcThreadAttribute(alist, 0, 0x00020009, ctypes.byref(sc), ctypes.sizeof(sc),
                                                     None, None):
                    raise ctypes.WinError(ctypes.get_last_error())
            hlist = (wt.HANDLE * 3)(nul, out_w, err_w)
            keep.append(hlist)
            if not k32.UpdateProcThreadAttribute(alist, 0, 0x00020002, hlist, ctypes.sizeof(hlist), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            si = a["STARTUPINFOEXW"]()
            si.StartupInfo.cb = ctypes.sizeof(a["STARTUPINFOEXW"])
            si.StartupInfo.dwFlags = 0x100               # STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = nul, out_w, err_w
            si.lpAttributeList = ctypes.cast(alist, ctypes.c_void_p)
            pi = a["PROCESS_INFORMATION"]()
            cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
            flags = 0x00080000 | 0x4 | 0x400 | 0x08000000  # EXTENDED_STARTUPINFO | SUSPENDED | UNICODE_ENV | NO_WINDOW
            if token is not None:
                # без консоли (DETACHED_PROCESS вместо CREATE_NO_WINDOW): процессу низкого уровня целостности
                # в служебном сеансе не удаётся создать скрытую консоль (STATUS_DLL_INIT_FAILED); ввод и вывод —
                # через переданные дескрипторы
                flags = (flags & ~0x08000000) | 0x00000008
                ok = a["adv"].CreateProcessAsUserW(token, None, cmd, None, None, True, flags, _env_block(env), cwd,
                                                   ctypes.byref(si), ctypes.byref(pi))
            else:
                ok = k32.CreateProcessW(None, cmd, None, None, True, flags, _env_block(env), cwd, ctypes.byref(si),
                                        ctypes.byref(pi))
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k32.DeleteProcThreadAttributeList(alist)
            for obj in keep:
                if isinstance(obj, _CapabilitySid):
                    obj.close()
        if not k32.AssignProcessToJobObject(job, pi.hProcess):
            k32.TerminateProcess(pi.hProcess, 1)
            k32.CloseHandle(pi.hThread)
            k32.CloseHandle(pi.hProcess)
            raise ctypes.WinError(ctypes.get_last_error())
        k32.ResumeThread(pi.hThread)
        k32.CloseHandle(pi.hThread)
    except Exception:
        for h in (out_r, err_r, in_w):
            if h:
                k32.CloseHandle(h)
        P.win_close_handle(job)
        raise
    finally:
        for h in handles_to_close:
            if h:
                k32.CloseHandle(h)
    proc = WinSandboxProcess(pi.hProcess, int(pi.dwProcessId), job, out_r.value, err_r.value, output_limit,
                             in_handle=in_w.value if channel is not None else None, channel=channel)
    return proc


def wait(proc: WinSandboxProcess, deadline: float | None, cancelled=lambda: False, step: float = 0.05):
    """Ждать завершения всего дерева процессов до ``deadline`` (monotonic) или отмены. Возвращает
    ``"exited"``, ``"timeout"`` или ``"cancelled"``."""
    while proc.alive_tree():
        if cancelled():
            return "cancelled"
        if deadline is not None and time.monotonic() >= deadline:
            return "timeout"
        time.sleep(step)
    return "exited"
