# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Оригиналы технических заданий (docs/specifications, решение основателя 2026-12-01 §4):
каждый указан в INDEX.md, не изменён (SHA-256) и не продублирован в другом месте репозитория."""
import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "docs" / "specifications"
INDEX = SPECS / "INDEX.md"


def recorded_hashes():
    text = INDEX.read_text(encoding="utf-8")
    return dict(re.findall(r"^\| ([^|`]+?\.md) \| `([0-9a-f]{64})` \|$", text, re.M))


def originals():
    return sorted(p for p in SPECS.iterdir() if p.is_file() and p.name != "INDEX.md")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_every_original_is_indexed_and_unchanged():
    hashes = recorded_hashes()
    names = [p.name for p in originals()]
    assert sorted(hashes) == names, "INDEX.md и содержимое каталога расходятся"
    changed = [p.name for p in originals() if sha(p) != hashes[p.name]]
    assert changed == [], f"оригиналы изменены: {changed}"


def test_index_links_resolve():
    text = INDEX.read_text(encoding="utf-8")
    for target in re.findall(r"\]\(([^)#]+)\)", text):
        assert (SPECS / target).resolve().exists(), target


def test_no_duplicate_copies_elsewhere():
    r = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    tracked = [ROOT / p for p in r.stdout.decode("utf-8").split("\0") if p]
    own = {sha(p) for p in originals()}
    dups = [p.relative_to(ROOT).as_posix() for p in tracked
            if p.is_file() and p.parent != SPECS and p.stat().st_size < 4_000_000 and sha(p) in own]
    assert dups == [], f"копии оригиналов вне docs/specifications: {dups}"


def test_old_root_paths_not_linked():
    """Ссылки на прежние пути (до переноса) в действующих документах не остаются."""
    old = ("](DKP%20OS.md", "](MASTER_ROADMAP%20GPT.md", "](../../MASTER_ROADMAP%20GPT.md", "](TASK.md)")
    bad = []
    for md in ROOT.rglob("*.md"):
        if any(part in (".venv", ".stable", ".testing", ".git", "dist") for part in md.parts):
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        bad += [f"{md.relative_to(ROOT).as_posix()}: {o}" for o in old if o in text]
    assert bad == [], bad
