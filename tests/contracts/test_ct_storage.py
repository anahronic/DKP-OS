# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 10 «Storage Service» (A2): CT-STO-001…005."""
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


# ------------------------------------------------------------------ CT-STO-005: восстановление из копии (storage 1.1)
def _files(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _populate(st: StorageService, tag: str) -> None:
    for rel, data in {"ce/db.sqlite": f"ce-{tag}", "court/cases/a.json": f"court-{tag}", "recovery/d.txt": f"draft-{tag}",
                      "modules/state.json": f"grants-{tag}", "signing/trusted_publishers.json": f"trust-{tag}",
                      "audit/day.jsonl": f"audit-{tag}", "sandbox/s1/f.txt": f"tmp-{tag}"}.items():
        p = st.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")


def test_ct_sto_005_backup_holds_no_key_files(tmp_path):
    """S-28 §5: секретов в копии нет — файл ключа дел DKP Court (режим без хранилища секретов) в неё не входит;
    метка «ключи в хранилище секретов» входит: на другом компьютере Court откажет, а не создаст новый ключ."""
    st = StorageService(tmp_path / "data")
    court = Path(st.data_dir("court"))
    (court / ".master_key").write_bytes(b"DKPK1" + bytes(33))
    (court / ".key_store").write_text("dkp-secrets\n", encoding="utf-8")
    (court / "cases.db").write_bytes(b"encrypted")
    st.export_backup(tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        names = zf.namelist()
    assert "court/cases.db" in names and "court/.key_store" in names
    assert not any(n.endswith(".master_key") for n in names)


def test_ct_sto_005_backup_restore_roundtrip_only_user_data(tmp_path):
    from dkpreadeditor.core.storage import BACKUP_MANIFEST
    st = StorageService(tmp_path / "data")
    _populate(st, "old")
    dest = tmp_path / "backup.zip"
    counts = st.export_backup(dest)
    assert "sandbox" not in counts and counts["ce"] == 1 and counts["court"] == 1   # временные сеансы не копируются
    with zipfile.ZipFile(dest) as zf:
        manifest = json.loads(zf.read(BACKUP_MANIFEST))
    assert {f["path"] for f in manifest["files"]} >= {"ce/db.sqlite", "modules/state.json", "audit/day.jsonl"}
    assert all(len(f["sha256"]) == 64 for f in manifest["files"])

    _populate(st, "new")
    (st.root / "ce" / "extra.txt").write_text("после копии", encoding="utf-8")
    plan = st.stage_restore(dest)
    assert plan["namespaces"] == {"ce": 1, "court": 1, "recovery": 1}
    assert {"audit", "modules", "signing"} <= set(plan["skipped"])          # права, доверие, журнал — не из копии
    assert st.pending_restore()["namespaces"] == plan["namespaces"]
    assert (st.root / "ce" / "db.sqlite").read_text(encoding="utf-8") == "ce-new"   # до перезапуска ничего не меняется

    result = StorageService(tmp_path / "data").apply_pending_restore()           # «следующий запуск»
    assert result["applied"] and result["namespaces"] == ["ce", "court", "recovery"]
    now = _files(st.root)
    assert now["ce/db.sqlite"] == b"ce-old" and "ce/extra.txt" not in now
    assert now["court/cases/a.json"] == b"court-old" and now["recovery/d.txt"] == b"draft-old"
    assert now["modules/state.json"] == b"grants-new" and now["signing/trusted_publishers.json"] == b"trust-new"
    assert now["audit/day.jsonl"] == b"audit-new"
    previous = Path(result["previous"])
    assert (previous / "ce" / "db.sqlite").read_text(encoding="utf-8") == "ce-new"   # прежние данные сохранены
    assert (previous / "ce" / "extra.txt").is_file()
    assert st.pending_restore() is None and st.apply_pending_restore() is None
    assert "previous" not in st.namespaces() and all(n[0] != "." for n in st.namespaces())


def _zip(path: Path, files: dict, *, manifest=None, tweak=None, raw=()):
    import hashlib
    entries = [{"path": k, "size": len(v), "sha256": hashlib.sha256(v).hexdigest()} for k, v in files.items()]
    m = {"format": "dkp-os-data-backup/1", "created_at": "t", "namespaces": {}, "files": entries}
    if tweak:
        tweak(m)
    with zipfile.ZipFile(path, "w") as zf:
        for k, v in files.items():
            zf.writestr(k, v)
        for info, data in raw:
            zf.writestr(info, data)
        if manifest is not False:
            zf.writestr("dkp-os-backup.json", json.dumps(manifest or m))
    return path


def _symlink_entry():
    info = zipfile.ZipInfo("ce/link")
    info.external_attr = (0o120777 << 16)
    return info


UNSAFE = {
    "no_manifest": dict(files={"ce/a": b"1"}, manifest=False),
    "format": dict(files={"ce/a": b"1"}, tweak=lambda m: m.update(format="other/1")),
    "traversal": dict(files={"ce/../../evil": b"1"}),
    "absolute": dict(files={"/etc/evil": b"1"}),
    "drive": dict(files={"C:/evil": b"1"}),
    "backslash": dict(files={"ce\\..\\evil": b"1"}),
    "device": dict(files={"ce/NUL": b"1"}),
    "device_ext": dict(files={"ce/con.txt": b"1"}),
    "trailing_dot": dict(files={"ce/a.": b"1"}),
    "bad_namespace": dict(files={"Ce/a": b"1"}),
    "undeclared": dict(files={"ce/a": b"1"}, tweak=lambda m: m["files"].pop()),
    "missing": dict(files={"ce/a": b"1"}, tweak=lambda m: m["files"].append(dict(m["files"][0], path="ce/b"))),
    "size": dict(files={"ce/a": b"1"}, tweak=lambda m: m["files"][0].update(size=5)),
    "sha256": dict(files={"ce/a": b"1"}, tweak=lambda m: m["files"][0].update(sha256="0" * 64)),
    "symlink": dict(files={}, raw=[(_symlink_entry(), b"/etc/passwd")],
                    tweak=lambda m: m["files"].append({"path": "ce/link", "size": 11, "sha256": "0" * 64})),
}


@pytest.mark.parametrize("case", sorted(UNSAFE))
def test_ct_sto_005_untrusted_archive_is_rejected_without_traces(tmp_path, case):
    st = StorageService(tmp_path / "data")
    _populate(st, "cur")
    before = _files(st.root)
    src = _zip(tmp_path / "evil.zip", **UNSAFE[case])
    with pytest.raises(ContractError):
        st.stage_restore(src)
    assert st.pending_restore() is None and not (st.root / ".restore-pending").exists()
    assert _files(st.root) == before and not (tmp_path / "evil").exists()


def test_ct_sto_005_not_a_zip_and_no_space(tmp_path):
    import types
    st = StorageService(tmp_path / "data")
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    with pytest.raises(ContractError):
        st.stage_restore(junk)
    st.scoped("ce").write_atomic("a.txt", b"x" * 1000)
    dest = tmp_path / "b.zip"
    st.export_backup(dest)
    with pytest.raises(ContractError) as err:
        st.stage_restore(dest, free_space=lambda p: types.SimpleNamespace(free=10))
    assert err.value.code == "unavailable" and st.pending_restore() is None


def test_ct_sto_005_failed_apply_rolls_back_and_keeps_the_prepared_copy(tmp_path, monkeypatch):
    from dkpreadeditor.core import safefile
    st = StorageService(tmp_path / "data")
    _populate(st, "old")
    dest = tmp_path / "backup.zip"
    st.export_backup(dest)
    _populate(st, "new")
    st.stage_restore(dest)
    current = {k: v for k, v in _files(st.root).items() if not k.startswith(".")}
    real, calls = safefile.move_dir, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 3:                    # сбой посреди замены (например, файл занят другим процессом)
            raise PermissionError("занято")
        real(src, dst)
    monkeypatch.setattr(safefile, "move_dir", flaky)
    result = st.apply_pending_restore()
    assert result["applied"] is False and "занято" in result["error"]
    assert {k: v for k, v in _files(st.root).items() if not k.startswith(".")} == current   # всё на месте
    assert st.pending_restore() is not None                                           # копия ждёт
    assert not [p for p in st.root.iterdir() if p.name.startswith(".before-restore-")]
    monkeypatch.setattr(safefile, "move_dir", real)
    assert st.apply_pending_restore()["applied"]
    assert (st.root / "ce" / "db.sqlite").read_text(encoding="utf-8") == "ce-old"
