# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контуры Stable / Development / Testing (docs/architecture/adr/0005-stable-development-testing.md).

Независимый внешний механизм запуска и восстановления: только стандартная библиотека Python и git,
код приложения не импортируется — поэтому работает, даже если Development сломан.

    python tools/contours.py status                  состояние контуров
    python tools/contours.py stable-install [--ref vX.Y.Z]
                                                     установить/обновить Stable (git worktree .stable/)
                                                     на указанный тег (по умолчанию — последний v*)
    python tools/contours.py stable-run [файлы…]     запустить Stable (обычный профиль пользователя);
                                                     если Stable не установлен — рабочую копию
    python tools/contours.py dev-run [файлы…]        запустить рабочую копию с профилем .dkp-profile/dev
    python tools/contours.py test [аргументы pytest] прогнать тесты (контур Testing)

Ручное восстановление без этого скрипта — см. AGENTS.md, раздел «Восстановление».
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STABLE = ROOT / ".stable"
DEV_PROFILE = ROOT / ".dkp-profile" / "dev"
VENV_DIR = ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin")
BASELINE_TAG = "baseline-1.4"


def _python(gui: bool) -> str:
    names = (["pythonw.exe"] if gui and os.name == "nt" else []) + ["python.exe" if os.name == "nt" else "python"]
    for n in names:
        p = VENV_DIR / n
        if p.exists():
            return str(p)
    return sys.executable


def _git(*args, cwd=ROOT, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


STABLE_TAG = re.compile(r"^v\d+\.\d+\.\d+$")  # кандидаты vX.Y.Z-rc.N в Stable не попадают (ADR-0011)


def pick_stable(tags):
    """Последний стабильный тег из списка, отсортированного по убыванию версии."""
    return next((t for t in tags if STABLE_TAG.match(t)), BASELINE_TAG)


def latest_stable_tag():
    return pick_stable(_git("tag", "--list", "v*", "--sort=-v:refname").splitlines())


def stable_ref():
    if not (STABLE / "main.py").exists():
        return None
    head = _git("rev-parse", "HEAD", cwd=STABLE, check=False)
    tag = _git("describe", "--tags", "--exact-match", "--match", "v*", "HEAD", cwd=STABLE, check=False)
    return tag or head[:10]


def _link_tools(dst_root: Path):
    """Внешние инструменты не хранятся в git (tectonic.exe) — даём Stable доступ к ним без копии."""
    src_dir, dst_dir = ROOT / "tools", dst_root / "tools"
    for exe in src_dir.glob("*.exe"):
        target = dst_dir / exe.name
        if target.exists():
            continue
        dst_dir.mkdir(exist_ok=True)
        try:
            os.link(exe, target)  # жёсткая ссылка: без лишнего места на диске
        except OSError:
            shutil.copy2(exe, target)


def cmd_status(_):
    print(f"Репозиторий:  {ROOT}")
    print(f"Development:  ветка {_git('branch', '--show-current') or '(detached)'}, "
          f"коммит {_git('rev-parse', '--short', 'HEAD')}, профиль {DEV_PROFILE}")
    ref = stable_ref()
    print(f"Stable:       {ref + ' в ' + str(STABLE) if ref else 'не установлен (запускается рабочая копия)'}")
    print(f"Последний стабильный тег: {latest_stable_tag()}")
    dirty = _git("status", "--porcelain")
    print(f"Незакоммиченные изменения: {'да' if dirty else 'нет'}")


def cmd_stable_install(a):
    ref = a.ref or latest_stable_tag()
    _git("rev-parse", "--verify", f"{ref}^{{commit}}")
    if (STABLE / ".git").exists():
        if _git("status", "--porcelain", cwd=STABLE):
            raise SystemExit(f"В {STABLE} есть изменения — Stable не должен редактироваться напрямую. "
                             f"Разберитесь вручную (git -C .stable status).")
        _git("checkout", "--detach", ref, cwd=STABLE)
    else:
        _git("worktree", "add", "--detach", str(STABLE), ref)
    _link_tools(STABLE)
    print(f"Stable установлен: {ref} → {STABLE}")


def _spawn(main_py: Path, files, env):
    exe = _python(gui=True)
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([exe, str(main_py), *files], cwd=str(main_py.parent), env=env,
                         creationflags=flags, close_fds=True)
    else:
        subprocess.Popen([exe, str(main_py), *files], cwd=str(main_py.parent), env=env,
                         start_new_session=True)


def cmd_stable_run(a):
    env = dict(os.environ)
    env.pop("DKP_PROFILE_DIR", None)  # Stable всегда работает с обычным профилем пользователя
    env["DKP_CHANNEL"] = "Stable"      # канал установки — в «О программе» (S-28 §1)
    main_py = STABLE / "main.py" if (STABLE / "main.py").exists() else ROOT / "main.py"
    _spawn(main_py, a.files, env)


def cmd_dev_run(a):
    env = dict(os.environ)
    DEV_PROFILE.mkdir(parents=True, exist_ok=True)
    env["DKP_PROFILE_DIR"] = str(DEV_PROFILE)
    env["DKP_CHANNEL"] = "Development"
    _spawn(ROOT / "main.py", a.files, env)


def cmd_test(a):
    r = subprocess.run([_python(gui=False), "-m", "pytest", *a.pytest_args], cwd=ROOT)
    raise SystemExit(r.returncode)


def main(argv=None):
    p = argparse.ArgumentParser(description="Контуры DKP OS: Stable / Development / Testing")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    s = sub.add_parser("stable-install")
    s.add_argument("--ref", help="тег или коммит (по умолчанию последний v*)")
    s.set_defaults(fn=cmd_stable_install)
    for name, fn in (("stable-run", cmd_stable_run), ("dev-run", cmd_dev_run)):
        r = sub.add_parser(name)
        r.add_argument("files", nargs="*")
        r.set_defaults(fn=fn)
    t = sub.add_parser("test")
    t.add_argument("pytest_args", nargs=argparse.REMAINDER)
    t.set_defaults(fn=cmd_test)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
