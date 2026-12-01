# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.10 — слой платформы (KL-009)."""
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from dkpreadeditor.core import platform as P


def test_os_name():
    assert P.os_name("win32") == "windows" and P.os_name("darwin") == "macos"
    assert P.os_name("linux") == "linux" and P.os_name("freebsd13") == "other"


def test_user_data_root_per_os(tmp_path):
    home = tmp_path / "home"
    assert P.user_data_root("win32", {"APPDATA": "C:/AppData"}, home) == Path("C:/AppData")
    assert P.user_data_root("win32", {}, home) == home / "AppData" / "Roaming"
    assert P.user_data_root("darwin", {}, home) == home / "Library" / "Application Support"
    assert P.user_data_root("linux", {}, home) == home / ".local" / "share"
    assert P.user_data_root("linux", {"XDG_DATA_HOME": "/x"}, home) == Path("/x")


def test_find_font_prefers_order_and_searches_subdirs(tmp_path):
    (tmp_path / "truetype" / "dejavu").mkdir(parents=True)
    (tmp_path / "truetype" / "dejavu" / "DejaVuSans.ttf").write_bytes(b"x")
    (tmp_path / "LiberationSans-Regular.ttf").write_bytes(b"x")
    assert P.find_font(["arial.ttf", "DejaVuSans.ttf"], [tmp_path]).endswith("DejaVuSans.ttf")
    assert P.find_font(["nothing.ttf"], [tmp_path]) is None
    assert P.find_font() is not None  # на машине теста есть шрифт с кириллицей


def test_executable_name():
    assert P.executable_name("tectonic", "win32") == "tectonic.exe"
    assert P.executable_name("tectonic", "linux") == "tectonic"


@pytest.mark.parametrize("plat,machine,target,kind", [
    ("win32", "AMD64", "x86_64-pc-windows-msvc", "zip"),
    ("linux", "x86_64", "x86_64-unknown-linux-gnu", "tar.gz"),
    ("linux", "aarch64", "aarch64-unknown-linux-musl", "tar.gz"),
    ("darwin", "arm64", "aarch64-apple-darwin", "tar.gz"),
])
def test_tectonic_asset(plat, machine, target, kind):
    url, k = P.tectonic_asset(plat, machine)
    assert k == kind and url.endswith(f"tectonic-0.17.0-{target}.{kind}") and "tectonic%400.17.0" in url


def test_tectonic_asset_unsupported():
    assert P.tectonic_asset("win32", "arm64") is None
    assert P.tectonic_asset("freebsd13", "x86_64") is None


def test_extract_archive_zip_and_tar(tmp_path):
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("tectonic.exe", b"bin")
    P.extract_archive(z, "zip", tmp_path / "out1")
    assert (tmp_path / "out1" / "tectonic.exe").read_bytes() == b"bin"
    t = tmp_path / "a.tar.gz"
    with tarfile.open(t, "w:gz") as tf:
        info = tarfile.TarInfo("tectonic")
        info.size = 3
        tf.addfile(info, io.BytesIO(b"bin"))
    P.extract_archive(t, "tar.gz", tmp_path / "out2")
    assert (tmp_path / "out2" / "tectonic").read_bytes() == b"bin"


def test_extract_rejects_path_traversal(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../evil.txt", b"x")
    with pytest.raises(ValueError):
        P.extract_archive(z, "zip", tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_no_windows_specific_calls_outside_platform_layer():
    """KL-009: обращения к windll/APPDATA/WINDIR — только в core/platform.py."""
    import re
    pkg = Path(__file__).resolve().parents[2] / "dkpreadeditor"
    offenders = []
    for py in pkg.rglob("*.py"):
        if py.name == "platform.py" and py.parent.name == "core":
            continue
        text = py.read_text(encoding="utf-8")
        if re.search(r"windll|\"APPDATA\"|'APPDATA'|\"WINDIR\"|'WINDIR'", text):
            offenders.append(py.name)
    assert offenders == []
