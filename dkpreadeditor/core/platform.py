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
