# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Аудит DKP-DEV-011-R1, замечание 13: кольцевые файлы потоков звука, оставшиеся после аварийного завершения DKP OS
(до ~49 МБ каждый), удаляются при следующем запуске модуля; ничего другого в его каталоге служба не трогает и по
ссылкам, которые мог положить модуль, не переходит."""
import os
import sys
import uuid

import pytest

from dkpreadeditor.core.audio_broker import AudioService


def test_stale_rings_are_removed_when_the_module_starts(tmp_path):
    audio = tmp_path / "state" / "audio"
    audio.mkdir(parents=True)
    stale = [audio / f"{uuid.uuid4().hex}.ring" for _ in range(3)]
    for p in stale:
        p.write_bytes(b"\0" * 65536)
    keep = [audio / "notes.ring.txt", audio / "x.ring", audio / "readme"]
    for p in keep:
        p.write_bytes(b"keep")
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"user data")
    os.link(victim, audio / f"{uuid.uuid4().hex}.ring")      # a hard link: only this name goes, the file stays
    (audio / f"{uuid.uuid4().hex}.ring").mkdir()               # a folder with a ring name: not touched
    svc = AudioService("dkp-as", "module:dkp-as", [], tmp_path / "state")
    assert svc.swept == 4
    assert not any(p.exists() for p in stale) and all(p.exists() for p in keep)
    assert victim.read_bytes() == b"user data"


@pytest.mark.skipif(sys.platform == "win32", reason="PLATFORM: symbolic links need developer rights on Windows")
def test_a_link_with_a_ring_name_is_not_followed(tmp_path):
    audio = tmp_path / "state" / "audio"
    audio.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"user data")
    os.symlink(victim, audio / f"{uuid.uuid4().hex}.ring")
    AudioService("dkp-as", "module:dkp-as", [], tmp_path / "state")
    assert victim.read_bytes() == b"user data"


def test_no_audio_folder_is_fine(tmp_path):
    assert AudioService("dkp-as", "module:dkp-as", [], tmp_path / "none").swept == 0
