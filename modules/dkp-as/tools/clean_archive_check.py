# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clean source archive check of DKP Audio Studio (DKP-DEV-011-R1; AT-31, AS3-17, AS4-01, AS6-12).

    python modules/dkp-as/tools/clean_archive_check.py [--commit HEAD] [--work DIR] [--report FILE] [--no-tests]

1. ``git archive`` of the commit (every tracked file, nothing else) — the archive's SHA-256 and a manifest of
   every file with its SHA-256;
2. independent extraction into an empty directory (no absolute paths, no ``..``, no links) and comparison: the
   extracted file list is exactly ``git ls-tree`` of the commit and every file's bytes equal the committed blob;
3. license files present (LICENSE, NOTICE of DKP OS and of the module; third-party pins and licenses in
   ``tools/build_native.py``);
4. in the extracted tree only: the native build with the pinned, SHA-256-verified third-party sources
   (``tools/build_native.py``: CMake, build, CTest), then the module's tests (``dkpas_tests``) against that build.

Exit code 0 only when every step passed; the JSON report lists each step, the archive SHA-256 and the counts.
Nothing of the working tree is used after the archive is made."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[3]


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def git(*args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True, **kw)


def committed_files(commit: str) -> dict:
    """path -> SHA-256 of the committed blob (bytes as stored, no eol conversion)."""
    out = git("ls-tree", "-r", "-z", "--full-tree", commit).stdout.split(b"\0")
    files, blobs = {}, []
    for rec in out:
        if not rec:
            continue
        meta, path = rec.split(b"\t", 1)
        mode, kind, obj = meta.split()
        if kind != b"blob":
            continue
        if mode == b"120000":
            files[path.decode("utf-8")] = "link"
            continue
        blobs.append((path.decode("utf-8"), obj.decode()))
    # one git process for every blob (git cat-file --batch: "<oid> <type> <size>\n<bytes>\n")
    p = subprocess.Popen(["git", "-C", str(REPO), "cat-file", "--batch"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE)
    try:
        for path, oid in blobs:
            p.stdin.write(oid.encode() + b"\n")
            p.stdin.flush()
            header = p.stdout.readline().split()
            size = int(header[2])
            data = p.stdout.read(size)
            p.stdout.read(1)
            files[path] = sha256_bytes(data)
    finally:
        p.stdin.close()
        p.wait(60)
    return files


def safe_extract(zpath: Path, dest: Path) -> dict:
    got = {}
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            name = info.filename
            p = PurePosixPath(name)
            if p.is_absolute() or ".." in p.parts or ":" in name or name.startswith("/"):
                raise SystemExit(f"unsafe archive entry: {name!r}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                got[name] = "link"
                continue
            if name.endswith("/"):
                continue
            data = z.read(info)
            target = dest.joinpath(*p.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            got[name] = sha256_bytes(data)
    return got


def run(cmd, cwd, env=None, log=None) -> int:
    t0 = time.time()
    r = subprocess.run([str(c) for c in cmd], cwd=str(cwd), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if log is not None:
        log.append({"cmd": [str(c) for c in cmd], "rc": r.returncode, "seconds": round(time.time() - t0, 1),
                    "tail": (r.stdout + r.stderr)[-3000:]})
    return r.returncode


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", default="HEAD")
    ap.add_argument("--work")
    ap.add_argument("--report")
    ap.add_argument("--no-tests", action="store_true")
    a = ap.parse_args(argv)
    commit = git("rev-parse", a.commit, text=True).stdout.strip()
    work = Path(a.work) if a.work else Path(tempfile.mkdtemp(prefix="dkpas-clean-"))
    work.mkdir(parents=True, exist_ok=True)
    report = {"commit": commit, "platform": platform.platform(), "python": sys.version.split()[0], "steps": {}}
    ok = True
    # 1. archive
    zpath = work / f"dkp-os-{commit[:12]}.zip"
    git("archive", "--format=zip", "-o", str(zpath), commit)
    report["archive"] = {"file": zpath.name, "sha256": sha256_bytes(zpath.read_bytes()), "bytes": zpath.stat().st_size}
    # 2. extraction and comparison
    src = work / "src"
    if src.exists():
        shutil.rmtree(src)
    src.mkdir()
    extracted = safe_extract(zpath, src)
    want = committed_files(commit)
    missing = sorted(set(want) - set(extracted))
    extra = sorted(set(extracted) - set(want))
    differ = sorted(p for p in set(want) & set(extracted) if want[p] != extracted[p])
    report["steps"]["manifest"] = {"files": len(want), "missing": missing[:20], "extra": extra[:20],
                                   "different": differ[:20],
                                   "ok": not missing and not extra and not differ}
    (work / "MANIFEST.sha256").write_text("".join(f"{h}  {p}\n" for p, h in sorted(want.items())), encoding="utf-8")
    ok &= report["steps"]["manifest"]["ok"]
    # 3. licenses
    need = ["LICENSE", "NOTICE", "modules/dkp-as/LICENSE", "modules/dkp-as/tools/build_native.py",
            "dependencies.json", "constraints.txt"]
    absent = [n for n in need if not (src / n).is_file()]
    report["steps"]["licenses"] = {"required": need, "absent": absent, "ok": not absent}
    ok &= not absent
    # 4. build and tests in the extracted tree only
    log = []
    env = dict(os.environ)
    env.pop("DKPAS_ENGINE_LIB", None)
    rc = run([sys.executable, "modules/dkp-as/tools/build_native.py"], src, env, log)
    report["steps"]["native_build_ctest"] = {"rc": rc, "ok": rc == 0, "log": log[-1]}
    ok &= rc == 0
    if not a.no_tests and rc == 0:
        log = []
        rc = run([sys.executable, "-m", "pytest", "modules/dkp-as/dkpas_tests", "-q", "-p", "no:cacheprovider",
                  "-k", "not soak", "--timeout", "900"], src, env, log)
        tail = log[-1]["tail"].strip().splitlines()
        report["steps"]["module_tests"] = {"rc": rc, "ok": rc == 0, "summary": tail[-1] if tail else "",
                                           "seconds": log[-1]["seconds"]}
        ok &= rc == 0
    report["ok"] = bool(ok)
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if a.report:
        Path(a.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
