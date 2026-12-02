# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.03 — реестр форматов и распознавание по сигнатурам."""
import io
import shutil
import zipfile

import pytest

import samples as S
from dkpreadeditor.core.formats import CAPABILITIES, REGISTRY, Cap, FormatInfo, FormatRegistry


@pytest.mark.parametrize("ext,fmt,method", [
    (".pdf", "pdf", "signature"), (".docx", "docx", "signature"), (".odt", "odt", "signature"),
    (".epub", "epub", "signature"), (".rtf", "rtf", "extension"), (".html", "html", "extension"),
    (".fb2", "fb2", "extension"), (".tex", "latex", "extension"), (".txt", "text", "extension"),
])
def test_detect_samples_with_correct_extension(tmp_path, ext, fmt, method):
    d = REGISTRY.detect(S.make(tmp_path, ext))
    assert (d.format.id, d.method, d.extension_mismatch) == (fmt, method, False)


@pytest.mark.parametrize("ext,fmt", [
    (".pdf", "pdf"), (".docx", "docx"), (".odt", "odt"), (".epub", "epub"),
    (".rtf", "rtf"), (".html", "html"), (".fb2", "fb2"), (".tex", "latex"),
])
def test_detect_without_extension(tmp_path, ext, fmt):
    src = S.make(tmp_path, ext)
    bare = tmp_path / "noext"
    shutil.copy(src, bare)
    assert REGISTRY.detect(str(bare)).format.id == fmt


@pytest.mark.parametrize("ext,fmt", [(".pdf", "pdf"), (".docx", "docx"), (".epub", "epub")])
def test_binary_signature_beats_wrong_extension(tmp_path, ext, fmt):
    src = S.make(tmp_path, ext)
    wrong = tmp_path / "wrong.txt"
    shutil.copy(src, wrong)
    d = REGISTRY.detect(str(wrong))
    assert d.format.id == fmt and d.method == "signature" and d.extension_mismatch


def test_textual_signature_does_not_override_known_extension(tmp_path):
    """.txt с HTML внутри открывается как текст — как в 1.4."""
    src = S.make(tmp_path, ".html")
    as_txt = tmp_path / "page.txt"
    shutil.copy(src, as_txt)
    assert REGISTRY.detect(str(as_txt)).format.id == "text"


@pytest.mark.parametrize("pil_fmt,ext,fmt", [
    ("PNG", ".png", "png"), ("JPEG", ".jpg", "jpeg"), ("GIF", ".gif", "gif"), ("BMP", ".bmp", "bmp"),
    ("TIFF", ".tif", "tiff"), ("WEBP", ".webp", "webp"),
])
def test_detect_images(tmp_path, pil_fmt, ext, fmt):
    from PIL import Image
    p = tmp_path / ("img" + ext)
    Image.new("RGB", (30, 20), "blue").save(p, pil_fmt)
    assert REGISTRY.detect(str(p)).format.id == fmt
    bare = tmp_path / "img_noext"
    shutil.copy(p, bare)
    assert REGISTRY.detect(str(bare)).format.id == fmt


def test_detect_cbz_fbz_and_generic_zip(tmp_path):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "PNG")
    cbz = tmp_path / "comic.zip"
    with zipfile.ZipFile(cbz, "w") as z:
        z.writestr("01.png", buf.getvalue())
    fbz = tmp_path / "book.zip"
    with zipfile.ZipFile(fbz, "w") as z:
        z.write(S.make(tmp_path, ".fb2"), "book.fb2")
    plain = tmp_path / "data.zip"
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("readme.txt", "x")
    # .zip с изображениями остаётся zip (в 1.4 он открывался через MuPDF), .cbz и без расширения — cbz
    assert REGISTRY.detect(str(cbz)).format.id == "zip"
    for name in ("comic.cbz", "comic_noext"):
        shutil.copy(cbz, tmp_path / name)
        assert REGISTRY.detect(str(tmp_path / name)).format.id == "cbz"
    assert REGISTRY.detect(str(fbz)).format.id == "fbz"
    assert REGISTRY.detect(str(plain)).format.id == "zip"


def test_compound_extension_fb2_zip():
    assert REGISTRY.for_path("Книга.fb2.zip").id == "fbz"
    assert REGISTRY.for_path("x.FB2").id == "fb2"


def test_doc_ole_signature(tmp_path):
    p = tmp_path / "legacy"
    p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 500 + "WordDocument".encode("utf-16-le"))
    assert REGISTRY.detect(str(p)).format.id == "doc"


def test_mobi_signature(tmp_path):
    p = tmp_path / "book.bin"
    p.write_bytes(b"\x00" * 60 + b"BOOKMOBI" + b"\x00" * 100)
    assert REGISTRY.detect(str(p)).format.id == "mobi"


def test_svg_and_latex_content_detection(tmp_path):
    svg = tmp_path / "pic"
    svg.write_text('<?xml version="1.0"?>\n<!-- c -->\n<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    tex = tmp_path / "paper"
    tex.write_text("% comment\n\\documentclass{article}\n", encoding="utf-8")
    assert REGISTRY.detect(str(svg)).format.id == "svg"
    assert REGISTRY.detect(str(tex)).format.id == "latex"


def test_unknown_binary_and_unknown_text(tmp_path):
    b = tmp_path / "blob.xyz"
    b.write_bytes(bytes(range(256)) * 4)
    t = tmp_path / "notes.xyz"
    t.write_text("просто текст\n", encoding="utf-8")
    assert REGISTRY.detect(str(b)) is None
    d = REGISTRY.detect(str(t))
    assert d.format.id == "text" and d.method == "content"
    assert REGISTRY.detect(str(tmp_path / "missing.pdf")) is None


def test_every_format_declares_all_capabilities_and_no_detect_only_claims():
    for f in REGISTRY.all():
        assert set(f.caps) == set(CAPABILITIES)
        assert f.caps["detect"].status != "none", f.id


def test_registry_is_extensible_without_core_changes(tmp_path):
    reg = FormatRegistry()
    reg.register(FormatInfo("dkpproto", "Протокол DKP", "document", (".dkpp",),
                            caps={"detect": "tested", "read": Cap("implemented")},
                            sniff=lambda p: p.head.startswith(b"DKPP1"), priority=99))
    f = tmp_path / "x.bin"
    f.write_bytes(b"DKPP1 data")
    assert reg.detect(str(f)).format.id == "dkpproto"
    with pytest.raises(ValueError, match="уже принадлежит"):
        reg.register(FormatInfo("dup", "Dup", "document", (".dkpp",)))
    with pytest.raises(ValueError):
        FormatInfo("Bad Id", "x", "y")
    with pytest.raises(ValueError):
        FormatInfo("x", "x", "y", caps={"fly": "tested"})


def test_extensions_match_application_routing():
    """Реестр покрывает все расширения, которые 1.4 открывает по спискам officeio/bookio/latextab."""
    from dkpreadeditor import bookio, officeio
    from dkpreadeditor.latextab import LATEX_EXTS
    for e in officeio.RICH_EXTS | officeio.PLAIN_EXTS | bookio.BOOK_EXTS | LATEX_EXTS:
        assert REGISTRY.by_extension(e) is not None, e


def test_format_registry_doc_is_generated():
    from pathlib import Path
    doc = Path(__file__).resolve().parents[2] / "docs" / "FORMAT_REGISTRY.md"
    assert doc.read_text(encoding="utf-8") == REGISTRY.render_markdown(), \
        "docs/FORMAT_REGISTRY.md устарел: python tools/gen_docs.py"
