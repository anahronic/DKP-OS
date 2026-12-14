# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сборка нативного движка DKP Audio Studio (DKP-DEV-011 D9, U09): Windows, Linux, macOS.

    python modules/dkp-as/tools/build_native.py [--build-dir DIR] [--config Release|Debug] [--sanitize asan|tsan]
                                                [--no-tests] [--generator NAME] [--fetch-only]

* закреплённые сторонние исходники скачиваются с официальных адресов и **проверяются по SHA-256** до
  использования (несовпадение — отказ); кэш — вне репозитория (``DKPAS_THIRD_PARTY`` или
  ``<LOCALAPPDATA|XDG_CACHE_HOME>/dkp-os/dkpas-third-party``);
* CMake → сборка → CTest; результат — путь к библиотеке (``DKPAS_ENGINE_LIB`` для моста Python);
* никаких изменений окружения владельца (без установки пакетов, без записи вне каталога сборки и кэша).
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1]
PINS = {
    # имя: (адрес, SHA-256, лицензия)
    "miniaudio.h": ("https://raw.githubusercontent.com/mackron/miniaudio/0.11.26/miniaudio.h",
                    "6b376c7fbb1352ba1e0e432ab66069b335ea9405e45cb6c30b97ef0f3c9c3e0e",
                    "MIT-0 OR Unlicense (miniaudio 0.11.26)"),
}


def cache_dir() -> Path:
    env = os.environ.get("DKPAS_THIRD_PARTY")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME") or \
        os.path.expanduser("~/.cache")
    return Path(base) / "dkp-os" / "dkpas-third-party"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fetch(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name, (url, want, lic) in PINS.items():
        target = dest / name
        if target.is_file() and sha256(target) == want:
            print(f"[third-party] {name}: в кэше, SHA-256 совпадает ({lic})")
            continue
        tmp = dest / (name + ".part")
        with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        got = sha256(tmp)
        if got != want:
            tmp.unlink()
            raise SystemExit(f"[third-party] ОТКАЗ: {name} SHA-256 {got} != {want}")
        tmp.replace(target)
        print(f"[third-party] {name}: скачан, SHA-256 совпадает ({lic})")
    return dest


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    r = subprocess.run([str(c) for c in cmd], **kw)
    if r.returncode != 0:
        raise SystemExit(r.returncode)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-dir", default=str(MODULE / "native" / "build"))
    ap.add_argument("--config", default="Release", choices=("Release", "Debug", "RelWithDebInfo"))
    ap.add_argument("--sanitize", choices=("asan", "tsan"))
    ap.add_argument("--generator")
    ap.add_argument("--no-tests", action="store_true")
    ap.add_argument("--fetch-only", action="store_true")
    a = ap.parse_args(argv)
    tp = fetch(cache_dir())
    if a.fetch_only:
        return 0
    build = Path(a.build_dir)
    cmake = shutil.which("cmake") or "cmake"
    cfg = [cmake, "-S", MODULE / "native", "-B", build, f"-DCMAKE_BUILD_TYPE={a.config}",
           f"-DDKPAS_THIRD_PARTY_DIR={tp.as_posix()}"]
    if a.generator:
        cfg += ["-G", a.generator]
    if a.sanitize == "asan":
        cfg += ["-DDKPAS_ENABLE_ASAN=ON", "-DDKPAS_ENABLE_UBSAN=ON"]
    elif a.sanitize == "tsan":
        cfg += ["-DDKPAS_ENABLE_TSAN=ON"]
    run(cfg)
    run([cmake, "--build", build, "--config", a.config, "-j", str(os.cpu_count() or 4)])
    if not a.no_tests:
        ctest = shutil.which("ctest") or str(Path(cmake).with_name("ctest"))
        env = dict(os.environ)
        env.setdefault("ASAN_OPTIONS", "detect_leaks=1")
        cmd = [ctest, "--test-dir", build, "-C", a.config, "--output-on-failure"]
        if a.sanitize == "tsan" and platform.system() == "Linux" and shutil.which("setarch"):
            # TSan (GCC 11) не запускается при mmap_rnd_bits=32 («unexpected memory mapping»): процесс тестов —
            # без случайного размещения памяти; настройки системы не меняются
            cmd = ["setarch", platform.machine(), "-R"] + cmd
        run(cmd, env=env)
    names = {"Windows": ("dkpas_engine.dll", "libdkpas_engine.dll"), "Darwin": ("libdkpas_engine.dylib",)}.get(
        platform.system(), ("libdkpas_engine.so",))
    for sub in ("", a.config):
        for n in names:
            p = build / sub / n
            if p.is_file():
                print(f"DKPAS_ENGINE_LIB={p}")
                return 0
    print("библиотека не найдена в каталоге сборки", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
