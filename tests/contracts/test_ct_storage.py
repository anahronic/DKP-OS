# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 10 «Storage Service» (A2): CT-STO-001…004."""
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.storage import StorageService

ROOT = Path(__file__).resolve().parents[2]


def test_ct_sto_001_stable_and_development_get_different_dirs(tmp_path):
    """Каталог данных определяется профилем: изолированный профиль (Development, тесты) и профиль по
    умолчанию (Stable) различаются, и пространства имён лежат внутри своего профиля."""
    code = ("import sys; sys.stdout.reconfigure(encoding='utf-8'); from dkpreadeditor import utils; "
            "from dkpreadeditor.core.storage import StorageService; "
            "print(StorageService(utils.data_dir()).data_dir('ce'))")
    env = dict(os.environ)
    out = {}
    for name in ("dev", "dev2"):
        env["DKP_PROFILE_DIR"] = str(tmp_path / name)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, cwd=ROOT, timeout=60)
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
        out[name] = Path(r.stdout.decode("utf-8").strip())
    assert out["dev"] != out["dev2"]
    assert (tmp_path / "dev") in out["dev"].parents and out["dev"].name == "ce"
    # профиль Stable (без DKP_PROFILE_DIR) — вне изолированных профилей; проверяется без создания каталогов
    from dkpreadeditor.core import platform as P
    stable_root = P.user_data_root() / "DKPReadEditor"
    assert stable_root not in out["dev"].parents


def test_ct_sto_002_write_outside_namespace_is_rejected(tmp_path):
    st = StorageService(tmp_path / "data")
    ce = st.scoped("ce")
    p = ce.write_atomic("sub/file.bin", b"x")
    assert Path(p).read_bytes() == b"x" and Path(st.data_dir("ce")) in Path(p).parents
    for bad in ("../agents/x", "..", "/etc/passwd", "C:/Windows/x", "sub/../../x", "", "a.txt:stream"):
        with pytest.raises(ContractError) as e:
            ce.write_atomic(bad, b"y")
        assert e.value.code in ("permission_denied", "invalid_params")
    with pytest.raises(ContractError) as e:
        ce.data_dir("agents")
    assert e.value.code == "permission_denied"
    with pytest.raises(ContractError):
        st.scoped("Bad Name")


def test_ct_sto_002_symlink_escape_is_rejected(tmp_path):
    st = StorageService(tmp_path / "data")
    ce = st.scoped("ce")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = Path(ce.data_dir()) / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError as e:
        pytest.skip(f"PLATFORM: символические ссылки недоступны: {e}")
    with pytest.raises(ContractError) as err:
        ce.write_atomic("link/x.txt", b"z")
    assert err.value.code == "permission_denied" and not (outside / "x.txt").exists()


def test_ct_sto_002_junction_or_hardlink_variant(tmp_path):
    """Вариант без прав на символические ссылки: жёсткая ссылка внутри пространства не даёт писать в
    чужой файл — запись атомарно заменяет имя, а не содержимое общего файла."""
    st = StorageService(tmp_path / "data")
    ce = st.scoped("ce")
    victim = Path(st.data_dir("agents")) / "victim.txt"
    victim.write_bytes(b"host")
    os.link(victim, Path(ce.data_dir()) / "h.txt")
    ce.write_atomic("h.txt", b"plugin")
    assert victim.read_bytes() == b"host"
    assert (Path(ce.data_dir()) / "h.txt").read_bytes() == b"plugin"


def test_ct_sto_003_export_and_erase(tmp_path):
    st = StorageService(tmp_path / "data")
    ce = st.scoped("ce")
    ce.write_atomic("a.txt", b"1")
    ce.settings().set("hub", {"url": "https://example.org", "n": 3})
    assert ce.settings().get("hub") == {"url": "https://example.org", "n": 3}
    with pytest.raises(ContractError):
        ce.settings().set("x", object())
    ce.register_export(lambda: {"items": 1})
    erased = []
    ce.register_eraser(lambda: erased.append(True))
    host_file = Path(st.data_dir("agents")) / "keep.txt"
    host_file.write_text("host")
    assert st.export("ce") == {"items": 1}
    st.erase("ce")
    assert erased == [True] and not (tmp_path / "data" / "ce").exists() and host_file.read_text() == "host"
    with pytest.raises(ContractError):
        st.erase("agents")   # пространство хоста так не удаляется


def test_every_core_namespace_is_reserved_for_the_host(tmp_path):
    """DKP-BUG-015: пространство, которое ядро открывает через ``data_dir("…")``, модуль своим объявить не может.
    Иначе модуль получил бы каталог хоста: гранты модулей (``modules/state.json``), доверенных издателей
    (``signing``) — и выдал бы права себе сам."""
    import re
    from dkpreadeditor.core.plugins import check_manifest
    from dkpreadeditor.core.storage import HOST_NAMESPACES
    used = set()
    for path in (ROOT / "dkpreadeditor").rglob("*.py"):
        used |= set(re.findall(r"""data_dir\(\s*["']([a-z][a-z0-9_-]*)["']\s*\)""", path.read_text(encoding="utf-8")))
    assert {"audit", "modules", "signing", "sandbox", "deps", "secrets", "tasks", "workspaces"} <= used
    assert used <= HOST_NAMESPACES, sorted(used - HOST_NAMESPACES)
    manifest = json.loads((ROOT / "modules" / "dkp-ce" / "dkp-plugin.json").read_text(encoding="utf-8"))
    for ns in sorted(used):
        problems = check_manifest(dict(manifest, namespaces={"commands": "community", "events": "ce", "data": ns}))
        assert any("занято" in p for p in problems), ns
    st = StorageService(tmp_path / "data")
    for ns in ("modules", "signing"):
        with pytest.raises(ContractError):
            st.erase(ns)


def test_ct_sto_004_backup_includes_subsystem_namespaces(tmp_path):
    st = StorageService(tmp_path / "data")
    st.scoped("ce").write_atomic("x/y.txt", b"ce-data")
    Path(st.data_dir("agents"), "j.jsonl").write_text("{}\n")
    paths = st.backup_paths()
    assert str(tmp_path / "data" / "ce") in paths and str(tmp_path / "data" / "agents") in paths
    dest = tmp_path / "backup.zip"
    counts = st.export_backup(dest)
    assert counts["ce"] == 1 and counts["agents"] == 1
    with zipfile.ZipFile(dest) as zf:
        assert zf.read("ce/x/y.txt") == b"ce-data"
    with pytest.raises(FileExistsError):
        st.export_backup(dest)   # не перезаписывает существующую копию


def test_ce_v020_default_location_is_not_used(tmp_path):
    """CE v0.2.0 по умолчанию пишет в ~/.dkp-ce; под хостом — только в своё пространство профиля."""
    st = StorageService(tmp_path / "data")
    d = Path(st.scoped("ce").data_dir())
    assert d == tmp_path / "data" / "ce" and ".dkp-ce" not in str(d)
