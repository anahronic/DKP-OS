# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AS4-02 / AS5-06, audit R1-12: the pinned third-party sources of the native build (tools/build_native.py).

An offline re-run from a verified cache works without the network; a tampered dependency is refused, never
compiled: a download with a different SHA-256 is rejected and not kept; a changed cached archive is not used (it
would be fetched again — here the network is off, so the build stops); a file changed, added or re-linked in an
unpacked tree is detected by comparing the tree with the members of the verified archive on every build (a record
kept next to the tree is not trusted — rewriting it does not help) and the tree is unpacked again. Works on a copy
of the local cache in a short temporary folder (no network, the real cache is not touched); skipped where the native
build has never fetched its sources."""
import importlib.util
import io
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path

import pytest

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bn():
    spec = importlib.util.spec_from_file_location("build_native_t", os.path.join(MODULE, "tools", "build_native.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def cache(monkeypatch):
    bn = _bn()
    src = bn.cache_dir()
    missing = [n for n in bn.PINS if not (src / n).is_file()]
    if missing:
        pytest.skip(f"PLATFORM: third-party cache not fetched here ({missing[0]})")
    dest = Path(tempfile.mkdtemp(prefix="dkb"))          # short: the SDK has deep paths (Windows MAX_PATH)
    for n in bn.PINS:
        shutil.copy2(src / n, dest / n)

    def offline(*_a, **_k):
        raise OSError("network disabled by the test")
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    yield bn, dest
    shutil.rmtree(dest, ignore_errors=True)


def test_offline_rerun_from_a_verified_cache(cache):
    bn, dest = cache
    assert bn.fetch(dest) == dest                                   # no network used
    for name, sub in bn.EXTRACT.items():
        assert bn.tree_ok(dest / sub, dest / name)
    assert (dest / "vst3sdk" / "pluginterfaces" / "base" / "funknown.h").is_file()
    assert bn.fetch(dest) == dest                                   # the second run only verifies


def test_a_changed_unpacked_file_is_detected_and_restored(cache):
    bn, dest = cache
    bn.fetch(dest)
    base = "vst3_base-v3.8.1_build_84.tar.gz"
    f = dest / "vst3sdk" / "base" / "source" / "fobject.cpp"
    good = f.read_bytes()
    f.write_bytes(good + b"/* injected */ void evil() {}")
    assert not bn.tree_ok(dest / "vst3sdk" / "base", dest / base)
    # audit R1-12: rewriting the record next to the tree does not help — the archive is the reference
    (dest / "vst3sdk" / "base" / bn.MARKER).write_text('{"archive_sha256": "x", "files": {}}', encoding="utf-8")
    assert not bn.tree_ok(dest / "vst3sdk" / "base", dest / base)
    extra = dest / "clap" / "include" / "clap" / "planted.h"
    extra.write_text("#error planted", encoding="utf-8")
    assert not bn.tree_ok(dest / "clap", dest / "clap-1.2.11.tar.gz")
    bn.fetch(dest)
    assert f.read_bytes() == good and not extra.exists()


def test_a_retargeted_symbolic_link_is_detected(cache):
    """audit R1-12: links are compared with their targets, not only as "a link"."""
    bn, dest = cache
    bn.fetch(dest)
    tree = dest / "clap"
    probe = tree / "include" / "clap" / "probe-link"
    try:
        os.symlink("clap.h", probe)
    except OSError:
        pytest.skip("PLATFORM: symbolic links need developer mode on Windows (WinError 1314)")
    assert bn.tree_hashes(tree)["include/clap/probe-link"] == "link:clap.h"
    os.remove(probe)
    os.symlink("version.h", probe)
    assert bn.tree_hashes(tree)["include/clap/probe-link"] == "link:version.h"
    assert not bn.tree_ok(tree, dest / "clap-1.2.11.tar.gz")       # an added link is not in the archive
    bn.fetch(dest)
    assert not os.path.lexists(probe) and bn.tree_ok(tree, dest / "clap-1.2.11.tar.gz")


def test_a_tampered_cached_archive_is_not_used(cache):
    bn, dest = cache
    name = "clap-1.2.11.tar.gz"
    data = bytearray((dest / name).read_bytes())
    data[len(data) // 2] ^= 0xFF
    (dest / name).write_bytes(bytes(data))
    with pytest.raises(OSError):                                    # it would be downloaded again: network is off
        bn.fetch(dest)
    assert not (dest / "clap").exists()                             # nothing was unpacked from it


def test_a_download_with_another_hash_is_refused(cache, monkeypatch):
    bn, dest = cache
    name = "clap-1.2.11.tar.gz"
    (dest / name).unlink()

    class Fake(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Fake(b"not the pinned archive"))
    with pytest.raises(SystemExit) as e:
        bn.fetch(dest)
    assert "SHA-256" in str(e.value)
    assert not (dest / name).exists() and not (dest / (name + ".part")).exists()


def test_an_added_hard_link_is_detected(cache):
    """The same check with a hard link (works without privileges on every platform)."""
    bn, dest = cache
    bn.fetch(dest)
    tree = dest / "clap"
    os.link(tree / "include" / "clap" / "clap.h", tree / "include" / "clap" / "hard.h")
    assert not bn.tree_ok(tree, dest / "clap-1.2.11.tar.gz")
    bn.fetch(dest)
    assert not (tree / "include" / "clap" / "hard.h").exists() and bn.tree_ok(tree, dest / "clap-1.2.11.tar.gz")
