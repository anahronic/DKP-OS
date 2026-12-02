# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сборщик пакетов передачи и аудита: содержимое из коммита, проверка содержимого (DKP-INFRA-005)."""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import make_handoff_package as mhp  # noqa: E402

sys.path.pop(0)


def git(repo, *args):
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "test@example.com")
    git(r, "config", "user.name", "test")
    (r / "docs").mkdir()
    (r / "docs" / "a.md").write_text("версия из коммита\n", encoding="utf-8")
    (r / "README.md").write_text("readme\n", encoding="utf-8")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    return r


def test_package_takes_content_from_commit_not_working_dir(repo, tmp_path):
    sha = git(repo, "rev-parse", "HEAD").strip()
    (repo / "docs" / "a.md").write_text("НЕЗАКОММИЧЕННАЯ правка\n", encoding="utf-8")
    target, m = mhp.build("DKP-TEST-001", ["README.md"], ["docs"], out_dir=tmp_path / "dist", root=repo)
    with zipfile.ZipFile(target) as z:
        assert z.read("docs/a.md").decode("utf-8") == "версия из коммита\n"
        manifest = json.loads(z.read("FILE_MANIFEST.json"))
    assert manifest["commit"] == sha and manifest["source"].startswith("git commit")
    assert {f["path"] for f in manifest["files"]} == {"README.md", "docs/a.md"}
    assert all(len(f["sha256"]) == 64 for f in manifest["files"])


def test_package_for_older_commit(repo, tmp_path):
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "docs" / "a.md").write_text("вторая версия\n", encoding="utf-8")
    git(repo, "commit", "-qam", "second")
    target, m = mhp.build("DKP-TEST-002", [], ["docs"], out_dir=tmp_path / "d", commit=first, root=repo)
    with zipfile.ZipFile(target) as z:
        assert z.read("docs/a.md").decode("utf-8") == "версия из коммита\n"
    assert m["commit"] == first


def test_untracked_file_is_rejected(repo, tmp_path):
    (repo / "local.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="не отслеживается"):
        mhp.build("X", ["local.txt"], [], out_dir=tmp_path / "d", root=repo)


def test_secret_like_names_are_rejected(repo, tmp_path):
    (repo / "signing.pfx").write_bytes(b"x")
    git(repo, "add", "signing.pfx")
    git(repo, "commit", "-qm", "pfx")
    with pytest.raises(SystemExit, match="секрет"):
        mhp.build("X", ["signing.pfx"], [], out_dir=tmp_path / "d", root=repo)


def test_secret_content_in_tracked_file_is_rejected(repo, tmp_path):
    """Наличие файла в Git не гарантирует отсутствие секретов: проверяется содержимое."""
    fake = "ghp_" + "A1b2C3d4" * 5          # собрано из частей, чтобы не храниться в репозитории целиком
    (repo / "docs" / "notes.md").write_text(f"token: {fake}\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "oops")
    with pytest.raises(SystemExit, match="секреты"):
        mhp.build("X", [], ["docs"], out_dir=tmp_path / "d", root=repo)
