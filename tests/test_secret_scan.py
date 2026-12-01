# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сканер содержимого на секреты и личные данные (DKP-INFRA-005)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import secret_scan as ss  # noqa: E402

sys.path.pop(0)

# «секреты» собираются из частей, чтобы в репозитории не было ни одной строки, похожей на настоящий ключ
FAKES = {
    "private-key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "github-token": "ghp_" + "Ab3D" * 9,
    "anthropic-key": "sk-" + "ant-" + "x9" * 15,
    "openai-key": "sk-" + "proj-" + "Q7" * 20,
    "aws-key": "AKIA" + "ABCDEFGHIJKLMNOP",
    "google-key": "AIza" + "S" * 35,
    "slack-token": "xox" + "b-" + "1234567890-abc",
    "credential-assignment": "password = '" + "Very$ecret" + "Value1'",
    "user-path": "C:" + "\\Users\\" + "ivanov\\Documents\\x.pdf",
    "email": "ivan.petrov" + "@" + "gmail.com",
}


@pytest.mark.parametrize("kind", sorted(FAKES))
def test_detects(kind):
    found = ss.scan_text(f"line one\n{FAKES[kind]}\n", "f.txt")
    assert (("f.txt", 2, kind)) in found, found


@pytest.mark.parametrize("text", [
    "author: 51797067+anahronic" + "@" + "users.noreply.github.com",
    "noreply" + "@" + "anthropic.com",
    "C:" + "\\Users\\" + "runneradmin\\AppData",
    "%APPDATA%\\DKPReadEditor and C:\\Users\\<user>\\x",
    "user_pw=\"пароль1\"",
    "token = CancelToken()",
    'code = "import pytest\\n\\n@pytest.mark.xfail(strict=False)"',   # декоратор после \n в строке кода
])
def test_allowed_or_harmless(text):
    assert ss.scan_text(text) == []


def test_allow_marker():
    assert ss.scan_text(FAKES["email"] + "  # dkp-scan: allow (пример в документации)") == []


def test_binary_is_skipped():
    assert ss.scan_bytes(b"\x00\x01" + FAKES["aws-key"].encode()) == []


def test_repository_content_is_clean():
    """Все отслеживаемые файлы проекта проходят сканирование содержимого."""
    found = ss.scan_paths(ss.tracked_files(ROOT), ROOT)
    assert found == [], found


def _zip(files):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_scans_inside_archives():
    """Архив публикуется вместе с содержимым: секрет внутри zip (и вложенного zip) — находка."""
    inner = _zip({"notes.txt": "ok\n" + FAKES["github-token"] + "\n"})
    outer = _zip({"README.md": "clean\n", "nested.zip": inner, "img.bin": b"\x00\x01binary"})
    found = ss.scan_bytes(outer, "pkg.zip")
    assert found == [("pkg.zip!nested.zip!notes.txt", 2, "github-token")]
    assert ss.scan_bytes(_zip({"a.txt": "clean"}), "c.zip") == []
    assert ss.scan_bytes(b"PK\x03\x04broken", "bad.zip") == [("bad.zip", 0, "unreadable-archive")]
