# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-INFRA-004 — резервное копирование и проверка восстановления (MASTER_ROADMAP_GPT §8)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import backup as B  # noqa: E402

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
    (r / "a.txt").write_text("один\n", encoding="utf-8")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "one")
    git(r, "tag", "-a", "v0.1.0", "-m", "t")
    git(r, "checkout", "-q", "-b", "phase-x")
    (r / "a.txt").write_text("два\n", encoding="utf-8")
    git(r, "commit", "-qam", "two")
    return r


def test_create_verify_and_restore(repo, tmp_path):
    (repo / "a.txt").write_text("незакоммиченная правка\n", encoding="utf-8")
    (repo / "private-notes.txt").write_text("личное содержимое\n", encoding="utf-8")
    m = B.create(repo, tmp_path / "backups")
    d = tmp_path / "backups"
    bundle = d / m["bundle"]
    assert bundle.exists() and (d / (m["bundle"] + ".sha256")).exists()
    assert set(m["refs"]) == {"refs/heads/main", "refs/heads/phase-x", "refs/tags/v0.1.0"}
    assert m["uncommitted_patch"] and "незакоммиченная" in (d / m["uncommitted_patch"]).read_text(encoding="utf-8")
    assert m["untracked_files_names_only"] == ["private-notes.txt"]
    assert "личное" not in (d / f"{m['name']}.manifest.json").read_text(encoding="utf-8")
    assert B.verify(bundle)["sha256"] == m["bundle_sha256"]
    res = B.restore_test(bundle, tmp_path / "restore")
    assert res["fsck"] == "ok" and res["refs_match"] is True
    restored = Path(res["restored"])
    assert git(restored, "rev-parse", "phase-x").strip() == m["refs"]["refs/heads/phase-x"]


def test_tampered_bundle_is_detected(repo, tmp_path):
    m = B.create(repo, tmp_path / "b")
    bundle = tmp_path / "b" / m["bundle"]
    with open(bundle, "ab") as f:
        f.write(b"tamper")
    with pytest.raises(B.Fail, match="SHA-256"):
        B.verify(bundle)


def test_destination_inside_repo_is_refused(repo):
    with pytest.raises(B.Fail, match="вне репозитория"):
        B.create(repo, repo / "backups")


def test_restore_refuses_existing_target(repo, tmp_path):
    m = B.create(repo, tmp_path / "b")
    bundle = tmp_path / "b" / m["bundle"]
    B.restore_test(bundle, tmp_path / "r")
    with pytest.raises(B.Fail, match="новый каталог"):
        B.restore_test(bundle, tmp_path / "r")


def test_cli_exit_codes(repo, tmp_path):
    ok = subprocess.run([sys.executable, str(ROOT / "tools" / "backup.py"), "--root", str(repo), "create", "--dest",
                         str(tmp_path / "c")], capture_output=True, text=True, encoding="utf-8")
    assert ok.returncode == 0 and "РЕЗЕРВ СОЗДАН" in ok.stdout
    bad = subprocess.run([sys.executable, str(ROOT / "tools" / "backup.py"), "verify", str(tmp_path / "missing.bundle")],
                         capture_output=True, text=True, encoding="utf-8")
    assert bad.returncode != 0
