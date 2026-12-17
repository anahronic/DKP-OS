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
    # DKP-DEV-011-R1 (этап D): хост плагинов — заголовки CLAP и хостинговые части VST 3 SDK (MIT с 3.8)
    "clap-1.2.11.tar.gz": ("https://codeload.github.com/free-audio/clap/tar.gz/refs/tags/1.2.11",
                           "a107b95a7a3e2f5aed661f2774cd0d49e4e7f8e340c33819606a1101aa700a14",
                           "MIT (CLAP 1.2.11)"),
    "vst3_pluginterfaces-v3.8.1_build_84.tar.gz": (
        "https://codeload.github.com/steinbergmedia/vst3_pluginterfaces/tar.gz/refs/tags/v3.8.1_build_84",
        "19e88e225b6ecb4a3c429d3ff2fd511be9c6c8b8b1c7e86b05949b45c0553e2d", "MIT (VST 3 SDK 3.8.1)"),
    "vst3_base-v3.8.1_build_84.tar.gz": (
        "https://codeload.github.com/steinbergmedia/vst3_base/tar.gz/refs/tags/v3.8.1_build_84",
        "3ac62b2e271b87863ce50399b40549c204fc21065134247f87d8b84381692ced", "MIT (VST 3 SDK 3.8.1)"),
    "vst3_public_sdk-v3.8.1_build_84.tar.gz": (
        "https://codeload.github.com/steinbergmedia/vst3_public_sdk/tar.gz/refs/tags/v3.8.1_build_84",
        "f683db0c831dd6603a1bb8c7747a6e1dd223ac3423e288b08c5706cf30b76ae8", "MIT (VST 3 SDK 3.8.1)"),
}
# archives are unpacked (safe tar filter: no links, no absolute paths, no traversal) into these directories
EXTRACT = {
    "clap-1.2.11.tar.gz": "clap",
    "vst3_pluginterfaces-v3.8.1_build_84.tar.gz": "vst3sdk/pluginterfaces",
    "vst3_base-v3.8.1_build_84.tar.gz": "vst3sdk/base",
    "vst3_public_sdk-v3.8.1_build_84.tar.gz": "vst3sdk/public.sdk",
}


MARKER = ".dkp-extracted"


def tree_hashes(root: Path) -> dict:
    """Content of an unpacked source tree: relative path -> SHA-256 of a file, ``link:<target>`` of a symbolic link
    (the informational marker excluded)."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.name == MARKER:
            continue
        if p.is_symlink():
            out[p.relative_to(root).as_posix()] = "link:" + os.readlink(p)
        elif p.is_file():
            out[p.relative_to(root).as_posix()] = sha256(p)
    return out


def archive_hashes(archive: Path) -> dict:
    """What the tree must contain, taken from the SHA-256-verified archive itself on every build (audit R1-12: a
    record kept next to the tree in the same writable cache could be rewritten together with the tree)."""
    import tarfile
    out = {}
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        tops = {m.name.split("/", 1)[0] for m in members}
        strip = len(tops) == 1 and any(m.isdir() and m.name.rstrip("/") == next(iter(tops)) for m in members)
        for m in members:
            name = m.name.split("/", 1)[1] if strip and "/" in m.name else m.name
            if not name or m.isdir():
                continue
            if m.issym():
                out[name] = "link:" + m.linkname
            elif m.isfile() or m.islnk():
                f = tar.extractfile(m)
                out[name] = hashlib.sha256(f.read() if f is not None else b"").hexdigest()
    return out


def tree_ok(target: Path, archive: Path) -> bool:
    """The unpacked tree is exactly the content of the verified archive (AS4-02, audit R1-12): every file's
    SHA-256 and every link target compared with the archive's members — nothing missing, changed or added."""
    if not target.is_dir():
        return False
    return tree_hashes(target) == archive_hashes(archive)


def extract(dest: Path) -> None:
    import json
    import tarfile
    for name, sub in EXTRACT.items():
        target = dest / sub
        marker = target / MARKER
        want = PINS[name][1]
        if tree_ok(target, dest / name):
            continue
        if target.exists():
            print(f"[third-party] {name}: распакованные файлы не совпадают с архивом — распаковываю заново")
            shutil.rmtree(target)
        tmp = dest / (sub.replace("/", "_") + ".tmp")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        with tarfile.open(dest / name, "r:gz") as tar:
            tar.extractall(tmp, filter="data")
        tops = [p for p in tmp.iterdir()]
        root = tops[0] if len(tops) == 1 and tops[0].is_dir() else tmp
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(root), str(target))
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        # informational only (never trusted): which pinned archive the tree came from
        marker.write_text(json.dumps({"archive_sha256": want}), encoding="utf-8")
        if not tree_ok(target, dest / name):
            raise SystemExit(f"[third-party] ОТКАЗ: {name}: распакованное дерево не совпадает с архивом")
        print(f"[third-party] {name}: распакован в {target}")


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
    extract(dest)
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
