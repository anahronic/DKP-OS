# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-LIC-001 — лицензия проекта AGPL-3.0-or-later (решение основателя 2026-12-01, ADR-0006)."""
import hashlib
import subprocess
import tomllib
from pathlib import Path

from dkpreadeditor import utils

ROOT = Path(__file__).resolve().parents[1]
SPDX = "SPDX-License-Identifier: AGPL-3.0-or-later"
# SHA-256 файла https://www.gnu.org/licenses/agpl-3.0.txt (получен 2026-12-01; текст пословно сверен
# с независимой копией из материалов DKP-RD-001)
OFFICIAL_AGPL_SHA256 = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"


def test_license_file_is_official_agpl_text():
    data = (ROOT / "LICENSE").read_bytes()
    assert hashlib.sha256(data).hexdigest() == OFFICIAL_AGPL_SHA256
    assert data.startswith(b"                    GNU AFFERO GENERAL PUBLIC LICENSE")


def test_own_source_files_carry_spdx_header():
    files = subprocess.run(["git", "ls-files", "*.py", "*.ps1", "*.bat", ".githooks/*", "*.yml", "*.toml"],
                           cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    files += [str(p.relative_to(ROOT)) for p in (ROOT / "tests").rglob("test_*.py")]  # и ещё не добавленные
    missing = sorted({f for f in files if SPDX not in (ROOT / f).read_text(encoding="utf-8-sig")[:600]})
    assert missing == [], missing


def test_metadata_consistent():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert meta["license"] == utils.APP_LICENSE == "AGPL-3.0-or-later"
    assert meta["version"] == utils.APP_VERSION
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert SPDX in notice and "WITHOUT ANY WARRANTY" in notice


def test_about_dialog_shows_legal_notices(app):
    """GPLv3 §5d: интерактивная программа показывает уведомления: лицензия, отсутствие гарантий,
    где взять текст лицензии и исходный код."""
    html = utils.license_notice_html()
    for part in ("AGPL-3.0-or-later", "GNU Affero General Public License", utils.SOURCE_URL, utils.LICENSE_URL):
        assert part in html, part
