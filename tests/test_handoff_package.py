"""Сборщик пакетов передачи и аудита (tools/make_handoff_package.py)."""
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import make_handoff_package as mhp  # noqa: E402

sys.path.pop(0)


def test_package_contains_manifest_with_hashes(tmp_path):
    target, manifest = mhp.build("DKP-TEST-000", ["AGENTS.md", "MANIFESTO.md"], [], out_dir=tmp_path,
                                 require_clean=False)
    with zipfile.ZipFile(target) as z:
        names = set(z.namelist())
        assert {"AGENTS.md", "MANIFESTO.md", "FILE_MANIFEST.json"} <= names
        m = json.loads(z.read("FILE_MANIFEST.json"))
    assert m["task"] == "DKP-TEST-000"
    assert len(m["commit"]) == 40
    assert all(len(f["sha256"]) == 64 for f in m["files"])


def test_untracked_file_is_rejected(tmp_path):
    with pytest.raises(SystemExit, match="не отслеживается"):
        mhp.build("X", [".venv/pyvenv.cfg"], [], out_dir=tmp_path)


def test_secret_like_names_are_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(mhp, "git", lambda *a: "keys/signing.pfx\n" if a[0] == "ls-files" else "")
    with pytest.raises(SystemExit, match="секрет"):
        mhp.collect(["keys/signing.pfx"], [])


def test_dirty_files_are_rejected(monkeypatch):
    def fake_git(*a):
        if a[0] == "ls-files":
            return "AGENTS.md"
        if a[0] == "status":
            return " M AGENTS.md"
        return ""
    monkeypatch.setattr(mhp, "git", fake_git)
    with pytest.raises(SystemExit, match="незакоммиченные"):
        mhp.collect(["AGENTS.md"], [])
