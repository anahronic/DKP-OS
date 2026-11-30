"""Сборка пакета передачи или независимого аудита (Governance §10–§11).

    python tools/make_handoff_package.py DKP-DEV-000 --files docs/handoffs/DKP-DEV-000_HANDOFF.md AGENTS.md …
    python tools/make_handoff_package.py DKP-QA-001 --dir docs/reviews/DKP-QA-001 --files …

Результат: dist/<ID>.zip с файлами (пути сохраняются) и FILE_MANIFEST.json:
  task, commit (полный SHA), branch, created, repository, files[{path, size, sha256}].

Безопасность: в пакет попадают только файлы, отслеживаемые git, и только из явного списка. Файлы с
признаками секретов (*.pfx, *.pem, *.key, .env, credentials*) отклоняются. Незакоммиченные
изменения в выбранных файлах — ошибка: пакет должен соответствовать коммиту.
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


def git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def collect(files, dirs, require_clean=True):
    paths = []
    for d in dirs:
        listed = git("ls-files", "--", d).splitlines()
        if not listed:
            raise SystemExit(f"{d}: нет отслеживаемых файлов")
        paths += listed
    for f in files:
        rel = Path(f).as_posix()
        if not git("ls-files", "--", rel).strip():
            raise SystemExit(f"{rel}: файл не отслеживается git — в пакет не включается")
        paths.append(rel)
    seen, out = set(), []
    for p in paths:
        if p in seen:
            continue
        seen.add(p)
        name = Path(p).name
        if any(fnmatch.fnmatch(name, pat) for pat in FORBIDDEN):
            raise SystemExit(f"{p}: похож на секрет или пользовательские данные — отклонён")
        out.append(p)
    dirty = git("status", "--porcelain", "--", *out).strip() if require_clean else ""
    if dirty:
        raise SystemExit("Есть незакоммиченные изменения в файлах пакета:\n" + dirty)
    return out


def build(task, files, dirs, out_dir=DIST, require_clean=True):
    paths = collect(files, dirs, require_clean)
    commit = git("rev-parse", "HEAD").strip()
    manifest = {
        "task": task, "repository": REPO_URL, "commit": commit,
        "branch": git("branch", "--show-current").strip() or "(detached)",
        "created": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "files": [],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{task}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            data = (ROOT / p).read_bytes()
            manifest["files"].append({"path": p, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            z.writestr(p, data)
        z.writestr("FILE_MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return target, manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description="Пакет передачи / аудита DKP OS")
    ap.add_argument("task", help="идентификатор задачи, например DKP-DEV-000")
    ap.add_argument("--files", nargs="*", default=[], help="отслеживаемые файлы")
    ap.add_argument("--dir", dest="dirs", action="append", default=[], help="включить все отслеживаемые файлы каталога")
    a = ap.parse_args(argv)
    target, manifest = build(a.task, a.files, a.dirs)
    print(f"{target} — {len(manifest['files'])} файлов, коммит {manifest['commit'][:10]}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
