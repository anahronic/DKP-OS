# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Механизм контуров Stable / Development / Testing (tools/contours.py, ADR 0005)."""
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "contours.py"


def test_contours_does_not_import_application():
    """Внешний механизм восстановления не должен зависеть от кода приложения."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert "dkpreadeditor" not in modules
    assert "PySide6" not in modules
    assert modules <= set(sys.stdlib_module_names), modules - set(sys.stdlib_module_names)


def test_status_runs():
    r = subprocess.run([sys.executable, str(SCRIPT), "status"], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    assert "Development" in r.stdout and "Stable" in r.stdout


def test_latest_stable_tag_is_tag_or_baseline():
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import contours
        tag = contours.latest_stable_tag()
    finally:
        sys.path.pop(0)
    assert tag == "baseline-1.4" or tag.startswith("v")


def test_release_candidates_never_become_stable():
    """ADR-0011: Stable — только принятые версии vX.Y.Z; кандидаты vX.Y.Z-rc.N не выбираются."""
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import contours
    finally:
        sys.path.pop(0)
    assert contours.pick_stable(["v1.5.0-rc.2", "v1.5.0-rc.1", "v1.4.1", "v1.4.0"]) == "v1.4.1"
    assert contours.pick_stable(["v2.0.0-rc.1"]) == "baseline-1.4"
    assert contours.pick_stable([]) == "baseline-1.4"


def test_dev_and_stable_runs_keep_separate_profiles(monkeypatch):
    """S-28 §1: Development — отдельный профиль .dkp-profile/dev и канал Development; Stable — обычный профиль
    пользователя (переменной профиля нет): пробный запуск Development не трогает данные Stable."""
    import importlib.util
    import types
    spec = importlib.util.spec_from_file_location("contours_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls = []
    monkeypatch.setattr(mod, "_spawn", lambda main_py, files, env: calls.append((Path(main_py), env)))
    monkeypatch.setenv("DKP_PROFILE_DIR", "should-not-leak")
    mod.cmd_dev_run(types.SimpleNamespace(files=[]))
    mod.cmd_stable_run(types.SimpleNamespace(files=[]))
    (dev_main, dev_env), (_stable_main, stable_env) = calls
    assert Path(dev_env["DKP_PROFILE_DIR"]) == mod.DEV_PROFILE and dev_env["DKP_CHANNEL"] == "Development"
    assert dev_main == ROOT / "main.py"
    assert "DKP_PROFILE_DIR" not in stable_env and stable_env["DKP_CHANNEL"] == "Stable"
