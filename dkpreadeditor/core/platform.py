# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Слой платформы: всё, что зависит от операционной системы (DKP-DEV-001.10, KL-009, ADR-0004).

Код приложения не обращается к ``%APPDATA%``, ``%WINDIR%\\Fonts``, ``ctypes.windll`` и т.п. напрямую —
только через этот модуль. На Windows поведение совпадает с версией 1.4.

Модуль не импортирует Qt. Имя ``platform`` внутри пакета не скрывает стандартный модуль: импорт
абсолютный.
"""
from __future__ import annotations

import os
import platform as _std_platform
import sys
from pathlib import Path

TECTONIC_VERSION = "0.17.0"
_TECTONIC_BASE = ("https://github.com/tectonic-typesetting/tectonic/releases/download/"
                  "tectonic%40{v}/tectonic-{v}-{target}.{ext}")

# шрифты с кириллицей и ивритом: сначала шрифты Windows (как в 1.4), затем свободные шрифты Linux/macOS
TEXT_FONTS = ["arial.ttf", "segoeui.ttf", "tahoma.ttf", "calibri.ttf", "Arial.ttf", "Arial Unicode.ttf",
              "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf", "FreeSans.ttf"]


def os_name(plat: str | None = None) -> str:
    p = plat or sys.platform
    if p.startswith("win"):
        return "windows"
    if p == "darwin":
        return "macos"
    if p.startswith("linux"):
        return "linux"
    return "other"


def user_data_root(plat: str | None = None, env: dict | None = None, home: Path | None = None) -> Path:
    """Каталог пользовательских данных приложений по правилам ОС."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    kind = os_name(plat)
    if kind == "windows":
        return Path(env.get("APPDATA") or home / "AppData" / "Roaming")
    if kind == "macos":
        return home / "Library" / "Application Support"
    return Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")


def font_dirs(plat: str | None = None, env: dict | None = None, home: Path | None = None) -> list[Path]:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    kind = os_name(plat)
    if kind == "windows":
        return [Path(env.get("WINDIR", "C:/Windows")) / "Fonts",
                Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local") / "Microsoft" / "Windows" / "Fonts"]
    if kind == "macos":
        return [Path("/System/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"),
                Path("/Library/Fonts"), home / "Library" / "Fonts"]
    return [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), home / ".local" / "share" / "fonts",
            home / ".fonts"]


def find_font(names=TEXT_FONTS, dirs: list[Path] | None = None) -> str | None:
    """Первый найденный файл шрифта из ``names`` (в порядке приоритета); на Linux — с поиском в подкаталогах."""
    dirs = font_dirs() if dirs is None else dirs
    for name in names:
        for d in dirs:
            p = d / name
            if p.is_file():
                return str(p)
    for name in names:  # подкаталоги (/usr/share/fonts/truetype/dejavu/…)
        for d in dirs:
            if d.is_dir():
                for p in d.rglob(name):
                    if p.is_file():
                        return str(p)
    return None


def executable_name(base: str, plat: str | None = None) -> str:
    return base + ".exe" if os_name(plat) == "windows" else base


def tectonic_asset(plat: str | None = None, machine: str | None = None, version: str = TECTONIC_VERSION):
    """(url, "zip"|"tar.gz") сборки Tectonic для ОС и архитектуры или None, если сборки нет."""
    kind = os_name(plat)
    m = (machine or _std_platform.machine()).lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "x64": "x86_64", "arm64": "aarch64",
            "aarch64": "aarch64"}.get(m)
    targets = {
        ("windows", "x86_64"): ("x86_64-pc-windows-msvc", "zip"),
        ("linux", "x86_64"): ("x86_64-unknown-linux-gnu", "tar.gz"),
        ("linux", "aarch64"): ("aarch64-unknown-linux-musl", "tar.gz"),
        ("macos", "x86_64"): ("x86_64-apple-darwin", "tar.gz"),
        ("macos", "aarch64"): ("aarch64-apple-darwin", "tar.gz"),
    }
    t = targets.get((kind, arch))
    if t is None:
        return None
    return _TECTONIC_BASE.format(v=version, target=t[0], ext=t[1]), t[1]


def extract_archive(archive: Path, kind: str, dest: Path):
    """Распаковка zip / tar.gz без выхода за пределы ``dest``."""
    import tarfile
    import zipfile
    dest = Path(dest).resolve()
    if kind == "zip":
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                if not (dest / n).resolve().is_relative_to(dest):
                    raise ValueError(f"Небезопасный путь в архиве: {n}")
            z.extractall(dest)
    else:
        with tarfile.open(archive, "r:gz") as tf:
            tf.extractall(dest, filter="data")


def make_executable(path: Path):
    if os_name() != "windows" and Path(path).exists():
        os.chmod(path, os.stat(path).st_mode | 0o111)


def set_app_user_model_id(app_id: str) -> bool:
    """Windows: группировка окна и закреплённого ярлыка на панели задач."""
    if os_name() != "windows":
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return True
    except Exception:
        return False


def enable_console_ctrl_c() -> bool:
    """Windows: восстановить обычную обработку Ctrl+C. Признак «игнорировать Ctrl+C» наследуется
    дочерними процессами; если среда, запустившая DKP OS, его установила, Ctrl+C во встроенном
    терминале не прерывал бы программы. События Ctrl+C псевдоконсоли (ConPTY) получают только
    подключённые к ней процессы, а не сама DKP OS."""
    if os_name() != "windows":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False))
    except Exception:
        return False


def hide_file(path) -> bool:
    """Скрыть служебный файл (на Windows — атрибут «скрытый»; на других ОС имя уже начинается с точки)."""
    if os_name() != "windows":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02))
    except Exception:
        return False


def win_set_titlebar(hwnd: int, dark: bool, caption: int | None = None, text: int | None = None,
                     border: int | None = None) -> bool:
    """Windows DWM: тёмный заголовок (Windows 10) и цвета заголовка/текста/рамки (Windows 11).
    Цвета — COLORREF (0x00BBGGRR); None — цвет по умолчанию."""
    if os_name() != "windows":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        h = wintypes.HWND(hwnd)
        dwm = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (новые и старые сборки Windows 10)
            if dwm.DwmSetWindowAttribute(h, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
        default = 0xFFFFFFFF  # DWMWA_COLOR_DEFAULT
        for attr, color in ((35, caption), (36, text), (34, border)):
            v = ctypes.c_uint(default if color is None else color)
            dwm.DwmSetWindowAttribute(h, attr, ctypes.byref(v), 4)
        return True
    except Exception:
        return False


def win_refresh_titlebar(hwnd: int, redraw: bool) -> bool:
    """Windows 10 перерисовывает заголовок только после смены состояния окна."""
    if os_name() != "windows":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        h = wintypes.HWND(hwnd)
        user32 = ctypes.windll.user32
        user32.SetWindowPos(h, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        active = user32.GetForegroundWindow() == h.value
        user32.SendMessageW(h, 0x0086, 0 if active else 1, 0)  # WM_NCACTIVATE: перерисовать заголовок
        user32.SendMessageW(h, 0x0086, 1 if active else 0, 0)
        if redraw:
            user32.RedrawWindow(h, None, None, 0x0001 | 0x0400 | 0x0004)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------- процессы (A6, A7)
# Жизненный цикл дочерних процессов: дерево процессов завершается целиком, ограничения ресурсов
# действуют во время работы, после аварии DKP OS процессы не остаются работать.
# Windows — объект задания (Job Object): KILL_ON_JOB_CLOSE (закрылся дескриптор — завершены все
# процессы задания, в том числе при аварии DKP OS), предел памяти всего дерева, предел доли
# процессора. POSIX — отдельная группа процессов (``start_new_session``), RLIMIT_AS, nice,
# PR_SET_PDEATHSIG (Linux).

_WIN_CREATE_SUSPENDED = 0x00000004
_WIN_CREATE_NEW_PROCESS_GROUP = 0x00000200
_WIN_CREATE_NO_WINDOW = 0x08000000
_WIN_BELOW_NORMAL = 0x00004000
_WIN_IDLE = 0x00000040


def popen_flags(suspended: bool = False, low_priority: bool = False, idle: bool = False) -> int:
    """``creationflags`` для ``subprocess.Popen`` на Windows (на других ОС — 0)."""
    if os_name() != "windows":
        return 0
    flags = _WIN_CREATE_NEW_PROCESS_GROUP | _WIN_CREATE_NO_WINDOW
    if suspended:
        flags |= _WIN_CREATE_SUSPENDED
    if idle:
        flags |= _WIN_IDLE
    elif low_priority:
        flags |= _WIN_BELOW_NORMAL
    return flags


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.c_void_p)
    k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.c_void_p,) * 4
    k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    return k


def _job_structs():
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Io(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                                   "OtherOperationCount", "ReadTransferCount",
                                                   "WriteTransferCount", "OtherTransferCount")]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class Accounting(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

    class CpuRate(ctypes.Structure):
        _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]

    return Extended, Accounting, CpuRate


def win_job_create(memory_mb: int | None = None, cpu_share: float | None = None, *, processes: int | None = None,
                   ui_restrict: bool = False) -> int | None:
    """Новый объект задания: завершение всех процессов при закрытии дескриптора, пределы ресурсов.
    ``processes`` — наибольшее число одновременно работающих процессов дерева; ``ui_restrict`` — запрет
    доступа к буферу обмена, чужим окнам, глобальным атомам, параметрам системы и выходу из сеанса
    (песочница 2N). Возвращает дескриптор или None (не Windows или ошибка)."""
    if os_name() != "windows":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k = _kernel32()
        Extended, _acc, CpuRate = _job_structs()
        job = k.CreateJobObjectW(None, None)
        if not job:
            return None
        info = Extended()
        flags = 0x2000                                    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_mb:
            flags |= 0x200                                # JOB_OBJECT_LIMIT_JOB_MEMORY
            info.JobMemoryLimit = int(memory_mb) * 1024 * 1024
        if processes:
            flags |= 0x8                                  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            info.BasicLimitInformation.ActiveProcessLimit = int(processes)
        info.BasicLimitInformation.LimitFlags = flags
        if not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k.CloseHandle(job)
            return None
        if cpu_share:
            rate = CpuRate()
            rate.ControlFlags = 0x1 | 0x4                 # ENABLE | HARD_CAP
            rate.CpuRate = max(1, min(10000, int(round(cpu_share * 10000))))
            k.SetInformationJobObject(job, 15, ctypes.byref(rate), ctypes.sizeof(rate))
        if ui_restrict:
            ui = wintypes.DWORD(0xFF)                     # все JOB_OBJECT_UILIMIT_* (JobObjectBasicUIRestrictions)
            if not k.SetInformationJobObject(job, 4, ctypes.byref(ui), ctypes.sizeof(ui)):
                k.CloseHandle(job)
                return None
        return int(job)
    except Exception:
        return None


def win_job_memory_peak(job: int) -> int | None:
    """Наибольший объём памяти, занятый процессами задания (байты), или None."""
    if os_name() != "windows" or not job:
        return None
    try:
        import ctypes
        Extended, _acc, _cpu = _job_structs()
        info = Extended()
        if not _kernel32().QueryInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info), None):
            return None
        return int(info.PeakJobMemoryUsed)
    except Exception:
        return None


def win_job_assign(job: int, process_handle: int | None = None, pid: int | None = None) -> bool:
    """Поместить процесс в задание (по дескриптору процесса или по PID)."""
    if os_name() != "windows" or not job:
        return False
    try:
        k = _kernel32()
        h, own = process_handle, False
        if h is None and pid:
            h = k.OpenProcess(0x0100 | 0x0001 | 0x1000, False, int(pid))  # SET_QUOTA|TERMINATE|QUERY_LIMITED
            own = True
        if not h:
            return False
        try:
            return bool(k.AssignProcessToJobObject(job, h))
        finally:
            if own:
                k.CloseHandle(h)
    except Exception:
        return False


def win_resume_process(process_handle: int) -> bool:
    """Продолжить процесс, созданный с CREATE_SUSPENDED (после помещения в задание)."""
    if os_name() != "windows":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        nt = ctypes.WinDLL("ntdll")
        nt.NtResumeProcess.argtypes = (wintypes.HANDLE,)
        return nt.NtResumeProcess(process_handle) == 0
    except Exception:
        return False


def win_job_terminate(job: int, code: int = 1) -> bool:
    if os_name() != "windows" or not job:
        return False
    try:
        return bool(_kernel32().TerminateJobObject(job, code))
    except Exception:
        return False


def win_job_active(job: int) -> int | None:
    """Число работающих процессов задания (None — неизвестно)."""
    if os_name() != "windows" or not job:
        return None
    try:
        import ctypes
        _ext, Accounting, _cpu = _job_structs()
        acc = Accounting()
        if not _kernel32().QueryInformationJobObject(job, 1, ctypes.byref(acc), ctypes.sizeof(acc), None):
            return None
        return int(acc.ActiveProcesses)
    except Exception:
        return None


def win_close_handle(handle: int) -> None:
    if os_name() == "windows" and handle:
        try:
            _kernel32().CloseHandle(handle)
        except Exception:
            pass


def process_start_time(pid: int) -> int | None:
    """Время запуска работающего процесса в единицах ОС (для сверки PID после аварии) или None,
    если процесса нет. Отличает процесс от другого с тем же переиспользованным PID; 0 — процесс
    есть, но время узнать нельзя (не Windows и не Linux)."""
    if not pid or pid <= 0:
        return None
    if os_name() == "windows":
        try:
            import ctypes
            from ctypes import wintypes
            k = _kernel32()
            h = k.OpenProcess(0x1000, False, int(pid))    # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                code = wintypes.DWORD()
                if not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
                    return None
                times = [ctypes.c_uint64() for _ in range(4)]
                if not k.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
                    return None
                return int(times[0].value)
            finally:
                k.CloseHandle(h)
        except Exception:
            return None
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            stat = f.read().decode("ascii", "replace")
        fields = stat[stat.rindex(")") + 2:].split()
        if fields[0] in ("Z", "X"):        # зомби и завершённые — не работают
            return None
        return int(fields[19])             # starttime (поле 22)
    except (OSError, ValueError, IndexError):
        pass
    try:
        os.kill(int(pid), 0)
    except OSError:
        return None
    return 0


def posix_group_members(pgid: int) -> list[int]:
    """PID работающих процессов группы (Linux, по /proc); на других ОС — пустой список."""
    out = []
    if not pgid:
        return out
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                stat = f.read().decode("ascii", "replace")
            fields = stat[stat.rindex(")") + 2:].split()
            if int(fields[2]) == pgid and fields[0] not in ("Z", "X"):
                out.append(int(name))
        except (OSError, ValueError, IndexError):
            continue
    return out


def kill_tree(pid: int, pgid: int | None = None, graceful: bool = False) -> bool:
    """Завершить процесс и его потомков: Windows — ``taskkill /T /F``; POSIX — сигнал группе процессов
    (SIGTERM при ``graceful``, иначе SIGKILL)."""
    import signal
    import subprocess
    if os_name() == "windows":
        if not pid:
            return False
        r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True,
                           creationflags=_WIN_CREATE_NO_WINDOW)
        return r.returncode == 0
    sig = signal.SIGTERM if graceful else signal.SIGKILL
    try:
        if pgid:
            os.killpg(int(pgid), sig)
        elif pid:
            os.kill(int(pid), sig)
        return True
    except OSError:
        return False


def posix_child_setup(memory_mb: int | None = None, nice: int = 0, die_with_parent: bool = True):
    """``preexec_fn`` для POSIX: предел адресного пространства, понижение приоритета и (Linux) завершение
    процесса вместе с создавшим его потоком DKP OS. Всё нужное разрешается до fork."""
    if os_name() == "windows":
        return None
    import resource
    import signal
    limit = int(memory_mb) * 1024 * 1024 if memory_mb else None
    prctl = None
    if die_with_parent and sys.platform.startswith("linux"):
        try:
            import ctypes
            prctl = ctypes.CDLL(None, use_errno=True).prctl
        except Exception:
            prctl = None
    parent = os.getpid()
    sigkill = int(signal.SIGKILL)

    def setup():
        if prctl is not None:
            prctl(1, sigkill)              # PR_SET_PDEATHSIG
            if os.getppid() != parent:     # родитель успел завершиться до prctl
                os._exit(1)
        if limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        if nice:
            os.nice(nice)
    return setup


# ---------------------------------------------------------------------- окружение дочерних процессов (2J)
# переменные, которые получают тесты задачи разработки (безопасный промежуточный режим, S-23 §4): только
# системные и языковые; секреты, токены, сокеты агентов SSH, учётные данные облаков и Git не передаются
CHILD_ENV_ALLOW = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "OS",
                             "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER",
                             "PROCESSOR_LEVEL", "PROCESSOR_REVISION", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ",
                             "SHELL", "TERM", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "QT_QPA_PLATFORM",
                             "QT_QPA_FONTDIR", "PYTHONUTF8", "PYTHONIOENCODING", "VIRTUAL_ENV", "SSL_CERT_FILE",
                             "REQUESTS_CA_BUNDLE"})
# домашний каталог, данные приложений и временные файлы — перенаправляются в каталог прогона
HOME_ENV_VARS = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                 "XDG_CACHE_HOME", "XDG_STATE_HOME", "TEMP", "TMP", "TMPDIR")


# ---------------------------------------------------------------------- хранилище учётных данных ОС (2I)
# Windows Credential Manager: общие учётные данные (CRED_TYPE_GENERIC) пользователя, хранятся
# зашифрованными средствами ОС (DPAPI). Значение — байты; размер не больше CRED_MAX_CREDENTIAL_BLOB_SIZE.

WIN_CRED_MAX_BLOB = 5 * 512


def _advapi():
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    a = ctypes.WinDLL("advapi32", use_last_error=True)
    P = ctypes.POINTER(CREDENTIALW)
    a.CredWriteW.argtypes = (P, wintypes.DWORD)
    a.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(P))
    a.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
    a.CredEnumerateW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                 ctypes.POINTER(ctypes.POINTER(P)))
    a.CredFree.argtypes = (ctypes.c_void_p,)
    a.CredFree.restype = None
    return a, CREDENTIALW


def win_cred_write(target: str, blob: bytes, comment: str = "") -> bool:
    if os_name() != "windows" or len(blob) > WIN_CRED_MAX_BLOB:
        return False
    import ctypes
    a, CREDENTIALW = _advapi()
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob) if blob else (ctypes.c_ubyte * 1)()
    cred = CREDENTIALW()
    cred.Type = 1                           # CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Comment = comment or None
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = 2                        # CRED_PERSIST_LOCAL_MACHINE: этот пользователь, без роуминга
    cred.UserName = "dkp-os"
    ok = bool(a.CredWriteW(ctypes.byref(cred), 0))
    ctypes.memset(buf, 0, len(blob) or 1)   # копия значения в памяти процесса не остаётся
    return ok


WIN_ERROR_NOT_FOUND = 1168      # ERROR_NOT_FOUND: учётных данных с таким именем нет


def cred_read_state(ok: bool, last_error: int) -> str:
    """Итог ``CredReadW`` (QA-002-002-R1): ``present``; ``absent`` — только при ``ERROR_NOT_FOUND``;
    любая другая ошибка (нет сеанса входа, отказ доступа, сбой службы) — ``unknown``, а не «отсутствует»."""
    if ok:
        return "present"
    return "absent" if last_error == WIN_ERROR_NOT_FOUND else "unknown"


def win_cred_lookup(target: str) -> tuple[str, bytes | None, str]:
    """Состояние учётных данных: ``(present, значение, "")``, ``(absent, None, "")`` или
    ``(unknown, None, причина)``. Недоступность хранилища не выдаётся за отсутствие записи."""
    if os_name() != "windows":
        return "unknown", None, "не Windows"
    import ctypes
    try:
        a, CREDENTIALW = _advapi()
        p = ctypes.POINTER(CREDENTIALW)()
        ok = bool(a.CredReadW(target, 1, 0, ctypes.byref(p)))
        err = 0 if ok else ctypes.get_last_error()
    except (OSError, AttributeError) as e:
        return "unknown", None, type(e).__name__
    state = cred_read_state(ok, err)
    if state != "present":
        return state, None, "" if state == "absent" else f"CredReadW: ошибка {err}"
    try:
        c = p.contents
        blob = bytes(ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)) if c.CredentialBlobSize else b""
    finally:
        a.CredFree(p)
    return "present", blob, ""


def win_cred_read(target: str) -> bytes | None:
    """Значение учётных данных или ``None``, если их нет или состояние неизвестно (см. ``win_cred_lookup``)."""
    state, blob, _ = win_cred_lookup(target)
    return blob if state == "present" else None


def win_cred_delete(target: str) -> bool:
    if os_name() != "windows":
        return False
    a, _ = _advapi()
    return bool(a.CredDeleteW(target, 1, 0))


def win_cred_list(prefix: str) -> list[str]:
    """Имена учётных данных, начинающиеся с ``prefix`` (без значений)."""
    if os_name() != "windows":
        return []
    import ctypes
    from ctypes import wintypes
    a, CREDENTIALW = _advapi()
    count = wintypes.DWORD()
    arr = ctypes.POINTER(ctypes.POINTER(CREDENTIALW))()
    if not a.CredEnumerateW(prefix + "*", 0, ctypes.byref(count), ctypes.byref(arr)):
        return []
    try:
        return [arr[i].contents.TargetName for i in range(count.value)]
    finally:
        a.CredFree(arr)
