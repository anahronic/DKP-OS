# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Генераторы синтетических тестовых документов.

Все документы создаются программно во временной папке теста и не содержат реальных данных.
Исходные файлы по возможности создаются НЕЗАВИСИМО от писателей DKPReadEditor (python-docx,
ручной XML/RTF, zip), чтобы тест чтения не зависел от проверяемого кода записи.
"""
import os
import zipfile

# --- Эталонные строки -------------------------------------------------------
TITLE_RU = "Проверочный документ DKP"
SAMPLE_RU = "Съешь же ещё этих мягких французских булок, да выпей чаю. Ёлка, щука, объём."
SAMPLE_HE = "שלום עולם, זוהי בדיקת כיווניות"          # иврит, RTL
SAMPLE_MATH = "∑ xᵢ² ≤ ∫₀^∞ e^(−x) dx; α+β=γ; √2 ≈ 1.414; ∀ε>0 ∃δ; ℝ ∞"
SAMPLE_EMOJI = "Эмодзи вне BMP: 😀🚀"
SAMPLE_CJK = "中文 日本語 한국어"
SAMPLE_MIXED = "Русский и עברית в одной строке"
BOLD_RU = "Полужирный фрагмент"
CELL_RU = "Ячейка А1"
CELL_HE = "תא ב1"
CELL_MATH = "x² + y² = z²"

ALL_LINES = [SAMPLE_RU, SAMPLE_HE, SAMPLE_MATH, SAMPLE_EMOJI, SAMPLE_CJK, SAMPLE_MIXED]

AUTHOR = "Тестовый Автор"
BOOK_TITLE = "Тестовая книга"


# --- Простой текст ------------------------------------------------------------
def plain_text():
    return "\n".join([TITLE_RU] + ALL_LINES) + "\n"


def make_txt(path, encoding="utf-8", newline="\r\n", text=None):
    text = plain_text() if text is None else text
    data = text.replace("\n", newline).encode(encoding)
    with open(path, "wb") as f:
        f.write(data)
    return path


# --- DOCX (python-docx, независимо от писателя приложения) ----------------------
def make_docx(path, with_bidi=True, with_omml=False):
    import docx
    from docx.oxml import OxmlElement

    d = docx.Document()
    d.add_heading(TITLE_RU, level=1)
    p = d.add_paragraph()
    p.add_run(BOLD_RU).bold = True
    p.add_run(" — " + SAMPLE_RU)
    he = d.add_paragraph(SAMPLE_HE)
    if with_bidi:
        he._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
        for r in he.runs:
            r._r.get_or_add_rPr().append(OxmlElement("w:rtl"))
    for line in (SAMPLE_MATH, SAMPLE_EMOJI, SAMPLE_CJK, SAMPLE_MIXED):
        d.add_paragraph(line)
    if with_omml:
        from lxml import etree
        mp = d.add_paragraph("Формула: ")
        m = ("<m:oMath xmlns:m='http://schemas.openxmlformats.org/officeDocument/2006/math'>"
             "<m:r><m:t>E=mc2</m:t></m:r></m:oMath>")
        mp._p.append(etree.fromstring(m))
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = CELL_RU
    t.cell(0, 1).text = CELL_HE
    t.cell(1, 0).text = CELL_MATH
    t.cell(1, 1).text = "∀ε>0"
    d.save(path)
    return path


# --- HTML --------------------------------------------------------------------------
def make_html(path):
    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{TITLE_RU}</title></head>
<body>
<h1>{TITLE_RU}</h1>
<p><b>{BOLD_RU}</b> — {SAMPLE_RU}</p>
<p dir="rtl">{SAMPLE_HE}</p>
<p>{SAMPLE_MATH}</p>
<p>{SAMPLE_EMOJI}</p>
<p>{SAMPLE_CJK}</p>
<p>{SAMPLE_MIXED}</p>
<table border="1"><tr><td>{CELL_RU}</td><td>{CELL_HE}</td></tr>
<tr><td>{CELL_MATH}</td><td>∀ε&gt;0</td></tr></table>
</body></html>
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


# --- RTF (вручную, Unicode через \\uN) ------------------------------------------------
def _rtf_escape(s):
    out = []
    for ch in s:
        o = ord(ch)
        if ch in "\\{}":
            out.append("\\" + ch)
        elif o < 128:
            out.append(ch)
        elif o <= 0xFFFF:
            out.append(f"\\u{o if o < 32768 else o - 65536}?")
        else:  # вне BMP — суррогатная пара
            o -= 0x10000
            for u in (0xD800 + (o >> 10), 0xDC00 + (o & 0x3FF)):
                out.append(f"\\u{u - 65536}?")
    return "".join(out)


def make_rtf(path):
    body = [r"{\rtf1\ansi\ansicpg1251\deff0{\fonttbl{\f0 Arial;}}",
            r"\pard\b " + _rtf_escape(BOLD_RU) + r"\b0 \par"]
    for line in ALL_LINES:
        body.append(r"\pard " + _rtf_escape(line) + r"\par")
    body.append("}")
    with open(path, "w", encoding="ascii") as f:
        f.write("\n".join(body))
    return path


# --- ODT (минимальный пакет ODF вручную) -------------------------------------------------
def make_odt(path):
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    paras = "".join(f"<text:p>{esc(x)}</text:p>" for x in ALL_LINES)
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
 xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" office:version="1.2">
<office:automatic-styles>
 <style:style style:name="T1" style:family="text"><style:text-properties fo:font-weight="bold"/></style:style>
</office:automatic-styles>
<office:body><office:text>
<text:h text:outline-level="1">{esc(TITLE_RU)}</text:h>
<text:p><text:span text:style-name="T1">{esc(BOLD_RU)}</text:span> — {esc(SAMPLE_RU)}</text:p>
{paras}
<table:table table:name="T"><table:table-column table:number-columns-repeated="2"/>
<table:table-row><table:table-cell><text:p>{esc(CELL_RU)}</text:p></table:table-cell>
<table:table-cell><text:p>{esc(CELL_HE)}</text:p></table:table-cell></table:table-row>
<table:table-row><table:table-cell><text:p>{esc(CELL_MATH)}</text:p></table:table-cell>
<table:table-cell><text:p>∀ε&gt;0</text:p></table:table-cell></table:table-row>
</table:table>
</office:text></office:body></office:document-content>
"""
    manifest = """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">
 <manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>
 <manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
</manifest:manifest>
"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        z.writestr("META-INF/manifest.xml", manifest, zipfile.ZIP_DEFLATED)
        z.writestr("content.xml", content, zipfile.ZIP_DEFLATED)
    return path


# --- FB2 -----------------------------------------------------------------------------------
def make_fb2(path):
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    first, last = AUTHOR.split()
    paras = "".join(f"<p>{esc(x)}</p>" for x in ALL_LINES)
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
<description><title-info><genre>prose</genre>
<author><first-name>{first}</first-name><last-name>{last}</last-name></author>
<book-title>{esc(BOOK_TITLE)}</book-title><lang>ru</lang></title-info></description>
<body>
<section><title><p>Глава первая</p></title><p><strong>{esc(BOLD_RU)}</strong></p>{paras}</section>
<section><title><p>Глава вторая</p></title><p>{esc(SAMPLE_HE)}</p></section>
</body></FictionBook>
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(xml)
    return path


# --- EPUB 3 ----------------------------------------------------------------------------------
def make_epub(path):
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def chapter(title, body):
        return f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ru"><head><title>{esc(title)}</title></head>
<body><h1>{esc(title)}</h1>{body}</body></html>
"""
    ch1 = chapter("Глава первая", f"<p><b>{esc(BOLD_RU)}</b></p>" + "".join(f"<p>{esc(x)}</p>" for x in ALL_LINES))
    ch2 = chapter("Глава вторая", f'<p dir="rtl">{esc(SAMPLE_HE)}</p>')
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
 <dc:identifier id="uid">urn:uuid:00000000-0000-4000-8000-000000000001</dc:identifier>
 <dc:title>{esc(BOOK_TITLE)}</dc:title><dc:creator>{esc(AUTHOR)}</dc:creator><dc:language>ru</dc:language>
</metadata>
<manifest>
 <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
 <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
 <item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
</manifest>
<spine><itemref idref="c1"/><itemref idref="c2"/></spine>
</package>
"""
    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>nav</title></head>
<body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Глава первая</a></li>
<li><a href="ch2.xhtml">Глава вторая</a></li></ol></nav></body></html>
"""
    container = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", container, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", ch1, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch2.xhtml", ch2, zipfile.ZIP_DEFLATED)
    return path


# --- PDF (PyMuPDF; шрифт с кириллицей из системы) ----------------------------------------------
def make_pdf(path, pages=3):
    import pymupdf as fitz
    from dkpreadeditor.utils import FONT_FILE

    doc = fitz.open()
    for k in range(pages):
        page = doc.new_page(width=595, height=842)
        kw = {"fontfile": FONT_FILE, "fontname": "F0"} if FONT_FILE else {}
        page.insert_text((72, 72), f"Страница {k + 1}", fontsize=14, **kw)
        page.insert_text((72, 100), SAMPLE_RU, fontsize=10, **kw)
        page.insert_text((72, 120), "Searchable English line", fontsize=10, **kw)
    doc.set_metadata({"title": TITLE_RU, "author": AUTHOR})
    doc.save(path)
    doc.close()
    return path


# --- LaTeX -------------------------------------------------------------------------------------
TEX_SOURCE = r"""\documentclass{article}
\begin{document}
\section{Test}
Hello DKP. Inline math $E = mc^2$ and display:
\[ \sum_{i=1}^{n} i = \frac{n(n+1)}{2} \]
% Русский комментарий: ёжик, עברית
\end{document}
"""


def make_tex(path, source=TEX_SOURCE):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(source)
    return path


MAKERS = {
    ".txt": make_txt, ".docx": make_docx, ".html": make_html, ".rtf": make_rtf, ".odt": make_odt,
    ".fb2": make_fb2, ".epub": make_epub, ".pdf": make_pdf, ".tex": make_tex,
}


def make(tmp_dir, ext, name="sample"):
    path = os.path.join(str(tmp_dir), name + ext)
    return MAKERS[ext](path)
