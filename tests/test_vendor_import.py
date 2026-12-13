# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""tools/vendor_import.py: безопасный импорт поставок (DKP-DEV-011 §2, U01, red-team §9.1)."""
import hashlib
import importlib.util
import json
import stat
import struct
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vendor_import", ROOT / "tools" / "vendor_import.py")
vi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vi)


def _elf(e_type):
    head = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8) + struct.pack("<H", e_type) + struct.pack("<H", 62)
    return head + bytes(64)


def make_zip(path, entries, *, symlink=None, compress=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, "w", compress) as zf:
        for name, data in entries:
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "../../etc/passwd")
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_good_archive_keeps_native_core_sources_and_drops_dumps(tmp_path):
    z = tmp_path / "good.zip"
    sha = make_zip(z, [("DKP-AS/native/core/engine.cpp", b"int main(){}"),
                       ("DKP-AS/native/core/CMakeLists.txt", b"project(x)"),
                       ("DKP-AS/core", _elf(4)),                         # дамп памяти
                       ("DKP-AS/tools/helper", _elf(2)),                 # исполняемый ELF
                       ("DKP-AS/bin/x.exe", b"MZ" + bytes(100)),
                       ("DKP-AS/src/pkg/__pycache__/m.cpython-312.pyc", b"\x00" * 20),
                       ("DKP-AS/src/pkg/m.py", b"x = 1\n"),
                       ("DKP-AS/build/libdkpas.so", b"junk"),
                       ("DKP-AS/.venv/lib/site.py", b"y"),
                       ("DKP-AS/.git/HEAD", b"ref: x")])
    rep = vi.inspect(z, sha)
    reasons = {i["path"]: i["excluded"] for i in rep["items"]}
    assert reasons["DKP-AS/native/core/engine.cpp"] is None
    assert "ET_CORE" in reasons["DKP-AS/core"]
    assert "elf" in reasons["DKP-AS/tools/helper"] and "pe" in reasons["DKP-AS/bin/x.exe"]
    out = vi.extract(z, tmp_path / "out", sha, strip="DKP-AS")
    kept = sorted(i["path"] for i in out["included"])
    assert kept == ["native/core/CMakeLists.txt", "native/core/engine.cpp", "src/pkg/m.py"]
    assert (tmp_path / "out" / "native" / "core" / "engine.cpp").read_bytes() == b"int main(){}"
    assert not (tmp_path / "out" / "core").exists()
    assert len(out["excluded"]) == 7 and all(e["sha256"] for e in out["excluded"])


@pytest.mark.parametrize("name", ["../evil.txt", "/abs/evil.txt", "a/../../evil.txt", "C:/x.txt", "a\\..\\b.txt",
                                  "file.txt:stream", "NUL", "dir/con.txt", "dir/COM1", "trail. ", "x\x01y"])
def test_dangerous_paths_are_rejected(tmp_path, name):
    z = tmp_path / "bad.zip"
    with zipfile.ZipFile(z, "w") as zf:
        info = zipfile.ZipInfo("placeholder")
        info.filename = name                   # ZipInfo нормализует имя; записываем как есть
        zf.writestr(info, b"x")
    sha = hashlib.sha256(z.read_bytes()).hexdigest()
    with pytest.raises(vi.ArchiveRejected):
        vi.inspect(z, sha)
    assert not (tmp_path / "evil.txt").exists()


def test_wrong_hash_duplicate_case_collision_and_symlink_rejected(tmp_path):
    z = tmp_path / "a.zip"
    sha = make_zip(z, [("a.txt", b"1")])
    with pytest.raises(vi.ArchiveRejected, match="SHA-256"):
        vi.inspect(z, "0" * 64)
    d = tmp_path / "dup.zip"
    with pytest.warns(UserWarning):
        sha = make_zip(d, [("a.txt", b"1"), ("a.txt", b"2")])
    with pytest.raises(vi.ArchiveRejected, match="повторяющаяся"):
        vi.inspect(d, sha)
    c = tmp_path / "case.zip"
    sha = make_zip(c, [("Readme.md", b"1"), ("README.md", b"2")])
    with pytest.raises(vi.ArchiveRejected, match="регистром"):
        vi.inspect(c, sha)
    rep = vi.inspect(c, sha, case_conflicts="exclude")      # оба исключаются, решение — вручную
    assert all("регистра" in (i["excluded"] or "") for i in rep["items"])
    out = vi.extract(c, tmp_path / "case_out", sha, case_conflicts="exclude")
    assert out["included"] == [] and len(out["excluded"]) == 2
    s = tmp_path / "link.zip"
    sha = make_zip(s, [("ok.txt", b"1")], symlink="link")
    with pytest.raises(vi.ArchiveRejected, match="символическая"):
        vi.inspect(s, sha)


def test_decompression_bomb_and_corrupted_crc_rejected(tmp_path, monkeypatch):
    z = tmp_path / "bomb.zip"
    sha = make_zip(z, [("zeros.bin", bytes(8 * 1024 * 1024))])
    with pytest.raises(vi.ArchiveRejected, match="сжатия"):
        vi.inspect(z, sha)
    monkeypatch.setattr(vi, "MAX_TOTAL", 1000)
    t = tmp_path / "big.zip"
    sha = make_zip(t, [("a.bin", bytes(600)), ("b.bin", bytes(600))], compress=zipfile.ZIP_STORED)
    with pytest.raises(vi.ArchiveRejected, match="объём"):
        vi.inspect(t, sha)
    monkeypatch.undo()
    k = tmp_path / "crc.zip"
    make_zip(k, [("data.txt", b"hello world " * 100)], compress=zipfile.ZIP_STORED)
    raw = bytearray(k.read_bytes())
    pos = raw.find(b"hello world")
    raw[pos] ^= 0xFF                                # данные изменены, CRC в заголовке прежний
    k.write_bytes(bytes(raw))
    sha = hashlib.sha256(bytes(raw)).hexdigest()
    with pytest.raises(vi.ArchiveRejected, match="повреждённая"):
        vi.inspect(k, sha)


def test_utf8_name_without_flag_is_decoded(tmp_path):
    """Имя в UTF-8 без флага (бит 11) — частый случай архиваторов: не превращается в «╨ÿ╨¥…»."""
    z = tmp_path / "u.zip"
    utf8 = "ИНСТРУКЦИИ_R1.md".encode("utf-8")
    placeholder = b"A" * len(utf8)
    with zipfile.ZipFile(z, "w") as zf:              # ASCII-имя той же длины: флаг 0x800 не ставится
        zf.writestr(placeholder.decode("ascii"), b"text")
    raw = z.read_bytes()
    assert raw.count(placeholder) == 2               # локальный заголовок и центральный каталог
    raw = raw.replace(placeholder, utf8)
    z.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    rep = vi.inspect(z, sha)
    assert [i["path"] for i in rep["items"]] == ["ИНСТРУКЦИИ_R1.md"]
    out = vi.extract(z, tmp_path / "o", sha)
    assert (tmp_path / "o" / "ИНСТРУКЦИИ_R1.md").read_bytes() == b"text"
    assert out["included"][0]["path"] == "ИНСТРУКЦИИ_R1.md"


def test_extract_refuses_non_empty_destination_and_cli_reports(tmp_path, capsys):
    z = tmp_path / "a.zip"
    sha = make_zip(z, [("p/a.txt", b"1")])
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "keep").write_text("old")
    with pytest.raises(vi.ArchiveRejected, match="не пуст"):
        vi.extract(z, dest, sha)
    assert (dest / "keep").read_text() == "old"
    man = tmp_path / "m.json"
    assert vi.main(["extract", str(z), str(tmp_path / "d2"), "--sha", sha, "--strip", "p", "--manifest", str(man)]) == 0
    data = json.loads(man.read_text(encoding="utf-8"))
    assert data["included"] == [{"path": "a.txt", "size": 1, "sha256": hashlib.sha256(b"1").hexdigest()}]
    assert vi.main(["inspect", str(z), "--sha", "1" * 64]) == 2
    assert "ОТКАЗ" in capsys.readouterr().err
