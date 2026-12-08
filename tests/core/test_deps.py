# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Менеджер зависимостей (S-26): проверка, план с лицензиями и размером, защита версий Stable, согласие на крупные
группы, установка со снимком и откат. Без сети: отдельное временное окружение и локальные колёса пакетов."""
import base64
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.deps import DependencyManager


def make_wheel(dest: Path, name: str, version: str, license_: str = "MIT") -> Path:
    pkg = name.replace("-", "_")
    whl = dest / f"{pkg}-{version}-py3-none-any.whl"
    files = {f"{pkg}/__init__.py": f"VERSION = {version!r}\n".encode(),
             f"{pkg}-{version}.dist-info/METADATA": (f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                                                     f"License: {license_}\n").encode(),
             f"{pkg}-{version}.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: dkp-test\nRoot-Is-Purelib: true\n"
                                                b"Tag: py3-none-any\n"}
    record = []
    for path, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record.append(f"{path},sha256={digest},{len(data)}")
    record.append(f"{pkg}-{version}.dist-info/RECORD,,")
    files[f"{pkg}-{version}.dist-info/RECORD"] = ("\n".join(record) + "\n").encode()
    with zipfile.ZipFile(whl, "w") as z:
        for path, data in files.items():
            z.writestr(path, data)
    return whl


@pytest.fixture
def env(tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    py = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for v in ("1.0", "2.0"):
        make_wheel(wheels, "dkp-demo-a", v)
    make_wheel(wheels, "dkp-demo-b", "1.0")
    make_wheel(wheels, "dkp-demo-closed", "1.0", license_="Proprietary")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "req-a.txt").write_text("dkp-demo-a==2.0\ndkp-demo-b==1.0\n", encoding="utf-8")
    (root / "req-heavy.txt").write_text("dkp-demo-b==1.0\n", encoding="utf-8")
    (root / "req-closed.txt").write_text("dkp-demo-closed==1.0\n", encoding="utf-8")
    (root / "constraints.txt").write_text("", encoding="utf-8")
    (root / ".stable").mkdir()
    manifest = {"version": 1, "constraints": "constraints.txt", "protect": [".stable/constraints.txt"],
                "groups": [{"id": "base", "title": "Основа", "required": True, "file": "req-a.txt"},
                           {"id": "heavy", "title": "Крупная", "required": False, "consent": True,
                            "file": "req-heavy.txt"},
                           {"id": "closed", "title": "Закрытая", "required": False, "file": "req-closed.txt"}]}
    (root / "dependencies.json").write_text(json.dumps(manifest), encoding="utf-8")
    audit = AuditService(tmp_path / "audit", fsync=False)
    m = DependencyManager(root, python=str(py), audit=audit, state_dir=tmp_path / "deps",
                          extra_pip_args=["--no-index", "--find-links", str(wheels)])
    return m, root, py, audit


def ops(audit):
    return [(r.operation, r.decision) for r in audit.query()]


def test_status_plan_install_with_licenses_and_size(env):
    m, root, py, audit = env
    st = m.status("base")
    assert not st["satisfied"] and set(st["missing"]) == {"dkp-demo-a", "dkp-demo-b"}
    assert m.missing_required() == ["base"]
    plan = m.plan("base")
    assert plan["ok"], plan
    names = {i["name"]: i for i in plan["install"]}
    assert names["dkp-demo-a"]["version"] == "2.0" and names["dkp-demo-a"]["license_class"] == "compatible"
    assert plan["total_size"] > 0 and plan["unknown_sizes"] == 0
    res = m.install("base")
    assert res["ok"] and not res["rolled_back"]
    assert m.status("base")["satisfied"] and m.missing_required() == []
    assert ("deps.install", "done") in ops(audit)
    assert list((m.state_dir).glob("snapshot-*-base.json"))           # снимок до установки сохранён


def test_heavy_group_needs_consent(env):
    m, *_ = env
    with pytest.raises(ContractError) as e:
        m.install("heavy")
    assert e.value.code == "permission_denied"
    assert m.install("heavy", consent=True)["ok"]


def test_stable_pins_are_protected(env):
    m, root, py, audit = env
    (root / ".stable" / "constraints.txt").write_text("dkp-demo-a==1.0\n", encoding="utf-8")
    before = m.snapshot()
    plan = m.plan("base")
    assert not plan["ok"] and (plan["conflicts"] or plan["error"])
    with pytest.raises(ContractError):
        m.install("base")
    assert m.snapshot() == before and ("deps.install", "deny") in ops(audit)


def test_incompatible_license_is_refused_before_install(env):
    m, *_ = env
    plan = m.plan("closed")
    assert not plan["ok"] and plan["incompatible"]
    before = m.snapshot()
    with pytest.raises(ContractError):
        m.install("closed")
    assert m.snapshot() == before


def test_failed_post_install_check_rolls_back(env, monkeypatch):
    m, root, py, audit = env
    before = m.snapshot()
    real_status = m.status

    def broken(gid):
        st = real_status(gid)
        return dict(st, satisfied=False, missing=["dkp-demo-a"])
    monkeypatch.setattr(m, "status", broken)
    res = m.install("base")
    assert not res["ok"] and res["rolled_back"] and "не хватает" in res["error"]
    assert m.snapshot() == before
    assert ("deps.install", "failed") in ops(audit)


def test_rollback_restores_changed_versions(env):
    m, root, py, audit = env
    (root / "req-a.txt").write_text("dkp-demo-a==1.0\n", encoding="utf-8")
    assert m.install("base")["ok"]
    before = m.snapshot()
    (root / "req-a.txt").write_text("dkp-demo-a==2.0\ndkp-demo-b==1.0\n", encoding="utf-8")
    assert m.install("base")["ok"]
    rb = m.rollback(before)
    assert rb["ok"] and "dkp-demo-b" in rb["removed"] and "dkp-demo-a" in rb["restored"]
    assert m.snapshot() == before


def test_real_project_groups_are_consistent():
    """Манифест проекта: группы существуют, тяжёлое обучение — отдельная необязательная группа с согласием."""
    root = Path(__file__).resolve().parents[2]
    m = DependencyManager(root)
    groups = {g.id: g for g in m.groups()}
    assert groups["core"].required and not groups["core"].consent
    assert not groups["ace-learning"].required and groups["ace-learning"].consent
    assert any(n.lower() == "torch" for n, _ in m.requirements(groups["ace-learning"].file))
    assert not any(n.lower() == "torch" for n, _ in m.requirements(groups["core"].file))
    # версии Stable 1.5.0 под защитой: файлы требований Stable — в списке защиты; сама копия Stable (.stable/)
    # есть только на компьютере владельца (вне Git) — там закреплённые версии должны читаться
    protect = m.manifest.get("protect", [])
    assert any(rel.startswith(".stable/") and "requirements" in rel for rel in protect)
    if any((root / rel).exists() for rel in protect):
        assert m.protected()
