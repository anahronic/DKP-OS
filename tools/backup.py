# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Резервное копирование и проверка восстановления (DKP-INFRA-004, MASTER_ROADMAP_GPT §8, RECOVERY.md).

    python tools/backup.py create --dest D:/DKP-OS-backups          полный резерв (вне репозитория)
    python tools/backup.py verify D:/DKP-OS-backups/<name>.bundle  проверка хеша и bundle
    python tools/backup.py restore-test <bundle> --workdir DIR [--run-tests]
                                                                   восстановление в новый каталог,
                                                                   git fsck, сверка ссылок, тесты

Резерв ``create`` — набор файлов с общим именем ``DKP-OS-<UTC>-<sha>``:
* ``.bundle``          — ``git bundle create --all`` (все ветки и теги);
* ``.bundle.sha256``   — SHA-256 bundle;
* ``.manifest.json``   — HEAD, ветка, все ссылки, ключевые поля PROJECT_STATE, версии инструментов,
                         ИМЕНА неотслеживаемых файлов (без содержимого — это могут быть документы
                         пользователя);
* ``.uncommitted.patch`` — незакоммиченные изменения отслеживаемых файлов (если есть).

Ограничения (документированы в RECOVERY.md):
* bundle не содержит LFS, подмодулей, Issues и PR (в проекте их нет);
* секреты в резерв не входят;
* копирование в облако и на внешний носитель выполняет основатель;
* периодичность — вопрос Q-003.

Каталог назначения не может находиться внутри репозитория. Только стандартная библиотека. Каждая
команда проверяет коды завершения git и возвращает ненулевой код при любой ошибке.
"""
import argparse
import datetime
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Fail(Exception):
    pass


def git(cwd, *args, binary=False):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=not binary,
                       **({} if binary else {"encoding": "utf-8", "errors": "replace"}))
    if r.returncode != 0:
        err = r.stderr if not binary else r.stderr.decode("utf-8", "replace")
        raise Fail(f"git {' '.join(args)} → код {r.returncode}: {err.strip()[-600:]}")
    return r.stdout


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def refs(cwd) -> dict:
    out = git(cwd, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags")
    return dict(line.split(" ", 1) for line in out.splitlines() if line.strip())


def create(root: Path, dest: Path) -> dict:
    root, dest = root.resolve(), dest.resolve()
    if dest == root or root in dest.parents:
        raise Fail("каталог резерва должен находиться вне репозитория")
    dest.mkdir(parents=True, exist_ok=True)
    head = git(root, "rev-parse", "HEAD").strip()
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"DKP-OS-{stamp}-{head[:10]}"
    bundle = dest / f"{name}.bundle"
    git(root, "bundle", "create", str(bundle), "--all")
    git(root, "bundle", "verify", str(bundle))
    digest = sha256(bundle)
    (dest / f"{name}.bundle.sha256").write_text(f"{digest}  {bundle.name}\n", encoding="utf-8")
    patch = git(root, "diff", "HEAD", "--binary", binary=True)
    if patch:
        (dest / f"{name}.uncommitted.patch").write_bytes(patch)
    state = {}
    sp = root / "PROJECT_STATE.json"
    if sp.exists():
        s = json.loads(sp.read_text(encoding="utf-8"))
        state = {k: s.get(k) for k in ("project_version", "active_phase", "stable_tag", "baseline_sha",
                                         "last_verified_sha", "next_action", "updated_at")}
    untracked = git(root, "ls-files", "-o", "--exclude-standard").split("\n")
    manifest = {
        "name": name, "created": stamp, "repository_path": str(root), "head": head,
        "branch": git(root, "branch", "--show-current").strip() or "(detached)",
        "refs": refs(root), "bundle": bundle.name, "bundle_sha256": digest, "bundle_size": bundle.stat().st_size,
        "uncommitted_patch": f"{name}.uncommitted.patch" if patch else None,
        "untracked_files_names_only": [u for u in untracked if u],
        "project_state": state, "git": git(root, "--version").strip(), "python": platform.python_version(),
        "platform": platform.platform(),
        "not_included": ["secrets", "untracked file contents", "Git LFS objects (none used)",
                         "submodules (none used)", "GitHub issues/PR/wiki metadata (none with unique content)",
                         ".venv and downloaded tools (reinstall from requirements/constraints)"],
    }
    (dest / f"{name}.manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                                 encoding="utf-8")
    return manifest


def verify(bundle: Path) -> dict:
    bundle = bundle.resolve()
    shafile = bundle.with_name(bundle.name + ".sha256")
    if not shafile.exists():
        raise Fail(f"нет файла хеша {shafile.name}")
    expected = shafile.read_text(encoding="utf-8").split()[0]
    actual = sha256(bundle)
    if expected != actual:
        raise Fail(f"SHA-256 не совпадает: ожидался {expected}, получен {actual}")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="dkp-bundle-verify-") as tmp:
        git(tmp, "init", "-q")  # git bundle verify требует репозиторий; у bundle --all нет предков
        heads = git(tmp, "bundle", "verify", str(bundle))
    return {"sha256": actual, "verify": heads.strip().splitlines()[-1] if heads.strip() else "ok"}


def restore_test(bundle: Path, workdir: Path, run_tests: bool = False) -> dict:
    bundle, workdir = bundle.resolve(), workdir.resolve()
    verify(bundle)
    manifest_path = bundle.with_name(bundle.name[:-len(".bundle")] + ".manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    target = workdir / "DKP-OS-restored"
    if target.exists():
        raise Fail(f"{target} уже существует — восстановление только в новый каталог")
    workdir.mkdir(parents=True, exist_ok=True)
    git(workdir, "clone", "-q", str(bundle), str(target))
    for ref in git(target, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin").split():
        if ref not in ("origin/HEAD", "origin") and not ref.endswith("/HEAD"):
            branch = ref.split("/", 1)[1]
            if branch != git(target, "branch", "--show-current").strip():
                git(target, "branch", "-q", "--track", branch, ref)
    git(target, "fsck", "--full")
    result = {"restored": str(target), "fsck": "ok", "refs_match": None, "tests": None}
    if manifest:
        restored = refs(target)
        missing = {r: s for r, s in manifest["refs"].items() if restored.get(r) != s}
        result["refs_match"] = not missing
        if missing:
            raise Fail(f"ссылки не совпадают с манифестом: {sorted(missing)[:10]}")
    if run_tests:
        r = subprocess.run([sys.executable, str(target / "tools" / "verify.py"), "--root", str(target), "tests",
                            "--scope", "fast"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        result["tests"] = {"returncode": r.returncode, "tail": r.stdout.strip().splitlines()[-1:] if r.stdout else []}
        if r.returncode != 0:
            raise Fail("тесты восстановленной копии не прошли: " + (r.stdout[-1500:] + r.stderr[-500:]))
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Резервное копирование DKP OS (DKP-INFRA-004)")
    ap.add_argument("--root", default=str(ROOT))
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--dest", required=True)
    v = sub.add_parser("verify")
    v.add_argument("bundle")
    r = sub.add_parser("restore-test")
    r.add_argument("bundle")
    r.add_argument("--workdir", required=True)
    r.add_argument("--run-tests", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "create":
            m = create(Path(a.root), Path(a.dest))
            print(f"РЕЗЕРВ СОЗДАН: {Path(a.dest) / m['bundle']}\n  HEAD {m['head']}, ссылок {len(m['refs'])}, "
                  f"SHA-256 {m['bundle_sha256'][:16]}…, незакоммиченные изменения: "
                  f"{'да (patch)' if m['uncommitted_patch'] else 'нет'}")
        elif a.cmd == "verify":
            res = verify(Path(a.bundle))
            print(f"РЕЗЕРВ ЦЕЛ: SHA-256 {res['sha256'][:16]}…, git bundle verify: OK")
        else:
            res = restore_test(Path(a.bundle), Path(a.workdir), a.run_tests)
            print(f"ВОССТАНОВЛЕНИЕ ПРОВЕРЕНО: {res['restored']}; fsck OK; ссылки совпадают: {res['refs_match']}; "
                  f"тесты: {res['tests']['tail'] if res['tests'] else 'не запускались'}")
    except Fail as e:
        print(f"ОТКАЗ: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    sys.exit(main())
