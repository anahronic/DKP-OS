# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сканирование СОДЕРЖИМОГО публикуемых материалов на секреты и личные данные (DKP-INFRA-005).

Наличие файла в Git не гарантирует отсутствия конфиденциальных данных, поэтому проверяется текст,
а не только имена файлов. Ищутся:
* закрытые ключи;
* токены (GitHub, Anthropic, OpenAI, AWS, Google, Slack);
* присваивания паролей и ключей с длинными литералами;
* адреса e-mail вне разрешённых доменов;
* личные пути Windows (``C:\\Users\\<имя>``).

Ложное срабатывание на конкретной строке подавляется пометкой ``dkp-scan: allow`` в этой же строке
(с объяснением в коде или в ревью). Только стандартная библиотека.

    python tools/secret_scan.py [пути…]        по умолчанию — все отслеживаемые git файлы рабочей копии
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW_MARK = "dkp-scan: allow"
ALLOWED_EMAIL_DOMAINS = ("users.noreply.github.com", "noreply.github.com", "example.com", "example.org",
                         "example.net", "anthropic.com")
MAX_BYTES = 5 * 1024 * 1024

PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}")),
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("credential-assignment", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d|pwd)\b\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']")),
    ("user-path", re.compile(r"\b[A-Za-z]:[\\/]+Users[\\/]+(?!<|%|\{|\$|runneradmin\b|Public\b|USERNAME\b|user\b)"
                             r"[^\\/\s\"'<>]+", re.I)),
]
# адрес начинается с границы токена и не сразу после «\» (иначе "\n@pytest.mark.xfail" в коде — «адрес»)
EMAIL = re.compile(r"(?<![\\A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24})\b")


def scan_text(text: str, name: str = "") -> list[tuple[str, int, str]]:
    """[(имя, номер строки, тип находки)]"""
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if ALLOW_MARK in line:
            continue
        for kind, rx in PATTERNS:
            if rx.search(line):
                found.append((name, n, kind))
        for m in EMAIL.finditer(line):
            domain = m.group(1).lower()
            if not any(domain == d or domain.endswith("." + d) for d in ALLOWED_EMAIL_DOMAINS):
                found.append((name, n, "email"))
    return found


def scan_bytes(data: bytes, name: str = "", _depth: int = 0) -> list[tuple[str, int, str]]:
    if data[:4] == b"PK\x03\x04" and _depth < 3:
        return scan_zip(data, name, _depth)  # содержимое архивов тоже публикуется — проверяем его
    if b"\x00" in data[:8192] or len(data) > MAX_BYTES:
        return []  # двоичные и очень большие файлы — не текст
    return scan_text(data.decode("utf-8", "replace"), name)


def scan_zip(data: bytes, name: str, depth: int = 0) -> list[tuple[str, int, str]]:
    """Проверить текстовые файлы внутри zip (в том числе вложенных). Повреждённый архив — находка."""
    import io
    import zipfile
    found = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                if info.is_dir() or info.file_size > MAX_BYTES:
                    continue
                found += scan_bytes(z.read(info), f"{name}!{info.filename}", depth + 1)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
        found.append((name, 0, "unreadable-archive"))
    return found


def tracked_files(root: Path = ROOT) -> list[str]:
    r = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True)
    if r.returncode != 0:
        raise SystemExit("git ls-files: " + r.stderr.decode("utf-8", "replace"))
    return [p for p in r.stdout.decode("utf-8").split("\0") if p]


def scan_paths(paths, root: Path = ROOT):
    found = []
    for p in paths:
        f = root / p
        if f.is_file():
            found += scan_bytes(f.read_bytes(), p)
    return found


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    found = scan_paths(argv or tracked_files())
    for name, line, kind in found:
        print(f"{name}:{line}: {kind}")
    print(f"находок: {len(found)}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
