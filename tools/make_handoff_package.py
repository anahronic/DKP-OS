# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сборка пакета передачи или независимого аудита (Governance §10–§11, DKP-INFRA-005).

    python tools/make_handoff_package.py DKP-DEV-000 [--commit SHA] --files docs/handoffs/X.md AGENTS.md …
    python tools/make_handoff_package.py DKP-QA-001 --commit SHA --dir docs/reviews/DKP-QA-001 --files …

Результат — ``dist/<ID>.zip`` с файлами (пути сохраняются) и ``FILE_MANIFEST.json``:
task, commit (полный SHA), branch, created, repository, files[{path, size, sha256}].

**Содержимое берётся из указанного коммита** (по умолчанию HEAD) через ``git show <sha>:<путь>``,
а не из рабочей директории. Поэтому незакоммиченные правки в пакет не попадают, и пакет точно
соответствует SHA из манифеста.

Безопасность:
* включаются только файлы из явного списка, присутствующие в коммите;
* имена, похожие на секреты (``*.pfx``, ``*.pem``, ``*.key``, ``.env``, ``credentials*``…), отклоняются;
* **содержимое** каждого файла проверяется ``secret_scan`` (ключи, токены, e-mail, личные пути);
  при находке сборка прерывается.

Только стандартная библиотека.
"""
import argparse
import datetime
import fnmatch
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
REPO_URL = "https://github.com/anahronic/DKP-OS"
FORBIDDEN = ["*.pfx", "*.p12", "*.pem", "*.key", "*.crt", "*.cer", ".env", ".env.*", "credentials*", "secrets*",
             "*.sqlite", "*.lnk"]

sys.path.insert(0, str(Path(__file__).resolve().parent))
import secret_scan  # noqa: E402

sys.path.pop(0)


def git(*args, root=ROOT):
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def blob(commit, path, root=ROOT) -> bytes:
    r = subprocess.run(["git", "show", f"{commit}:{path}"], cwd=root, capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"{path}: нет в коммите {commit[:10]} — в пакет не включается")
    return r.stdout


def collect(commit, files, dirs, root=ROOT):
    paths = []
    for d in dirs:
        listed = git("ls-tree", "-r", "--name-only", commit, "--", d, root=root).splitlines()
        if not listed:
            raise SystemExit(f"{d}: нет файлов в коммите {commit[:10]}")
        paths += listed
    for f in files:
        rel = Path(f).as_posix()
        if not git("ls-tree", "--name-only", commit, "--", rel, root=root).strip():
            raise SystemExit(f"{rel}: файл не отслеживается git в коммите {commit[:10]} — в пакет не включается")
        paths.append(rel)
    seen, out = set(), []
    for p in paths:
        if p in seen:
            continue
        seen.add(p)
        if any(fnmatch.fnmatch(Path(p).name, pat) for pat in FORBIDDEN):
            raise SystemExit(f"{p}: имя похоже на секрет или пользовательские данные — отклонён")
        out.append(p)
    return out


def build(task, files, dirs, out_dir=DIST, commit="HEAD", root=ROOT):
    sha = git("rev-parse", f"{commit}^{{commit}}", root=root).strip()
    paths = collect(sha, files, dirs, root)
    contents = {p: blob(sha, p, root) for p in paths}
    found = [f for p, data in contents.items() for f in secret_scan.scan_bytes(data, p)]
    if found:
        raise SystemExit("в содержимом найдены возможные секреты или личные данные: "
                         + "; ".join(f"{n}:{l} {k}" for n, l, k in found[:20]))
    branches = git("branch", "--contains", sha, "--format=%(refname:short)", root=root).split()
    manifest = {"task": task, "repository": REPO_URL, "commit": sha, "branch": ", ".join(branches) or "(detached)",
                "created": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "source": "git commit content (not the working directory)", "files": []}
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{task}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p, data in contents.items():
            manifest["files"].append({"path": p, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            z.writestr(p, data)
        z.writestr("FILE_MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return target, manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description="Пакет передачи / аудита DKP OS")
    ap.add_argument("task", help="идентификатор задачи, например DKP-DEV-000")
    ap.add_argument("--commit", default="HEAD", help="коммит, из которого берётся содержимое")
    ap.add_argument("--files", nargs="*", default=[], help="файлы из коммита")
    ap.add_argument("--dir", dest="dirs", action="append", default=[], help="все файлы каталога в коммите")
    a = ap.parse_args(argv)
    target, manifest = build(a.task, a.files, a.dirs, commit=a.commit)
    print(f"{target} — {len(manifest['files'])} файлов, коммит {manifest['commit'][:10]}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
