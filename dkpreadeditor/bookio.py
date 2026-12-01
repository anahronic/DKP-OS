# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Электронные книги для редактора: чтение FB2/EPUB (и любых книг MuPDF — MOBI и т.п.) в
QTextDocument и запись QTextDocument в EPUB 3 / FB2.

Главы в редакторе разделяются пустым абзацем с разрывом страницы перед ним; при записи по ним
(и по заголовкам 1-го уровня) книга снова делится на главы.

Метаданные книги: {"title", "authors": [..], "lang", "annotation", "genre", "cover": bytes}.
"""
import base64
import datetime
import html as _html
import os
import posixpath
import re
import uuid
import zipfile

from PySide6.QtCore import QUrl, QByteArray
from PySide6.QtGui import QTextDocument, QTextFormat, QTextListFormat, QImage

from . import officeio
from .officeio import _iter_frame, _fragments, _fmt_props, _align, image_bytes, BULLET_STYLES
from .i18n import _t

BOOK_EXTS = {".epub", ".fb2", ".fbz", ".mobi", ".azw", ".azw3", ".prc", ".pdb", ".cbz"}
EDITABLE_BOOK_EXTS = {".epub", ".fb2", ".fbz"}
FB = "http://www.gribuser.ru/xml/fictionbook/2.0"
XL = "http://www.w3.org/1999/xlink"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
MAX_IMG_W = 600
CHAPTER_BREAK = '<p style="page-break-before:always"></p>'
HTML5_BLOCKS = {"section", "article", "aside", "header", "footer", "nav", "figure", "figcaption",
                "main", "hgroup", "details", "summary"}


def book_ext(path):
    p = (path or "").lower()
    if p.endswith(".fb2.zip"):
        return ".fbz"
    return os.path.splitext(p)[1]


def is_book(path):
    return book_ext(path) in BOOK_EXTS


def _esc(s):
    return _html.escape(s or "", quote=True)


def _ln(el):
    t = el.tag
    return t.rsplit("}", 1)[-1] if isinstance(t, str) else ""


class _Images:
    """Картинки, найденные в книге: имя ресурса -> байты."""

    def __init__(self):
        self.items = {}

    def tag(self, data, alt=""):
        img = QImage.fromData(data)
        if img.isNull():
            return ""
        name = f"image-{uuid.uuid4().hex[:12]}"
        self.items[name] = data
        w, h = img.width(), img.height()
        if w > MAX_IMG_W:
            w, h = MAX_IMG_W, int(h * MAX_IMG_W / w)
        return f'<img src="{name}" width="{w}" height="{h}" alt="{_esc(alt)}"/>'


def set_html(doc: QTextDocument, html, images):
    undo = doc.isUndoRedoEnabled()
    doc.setUndoRedoEnabled(False)
    doc.clear()
    for name, data in images.items():
        doc.addResource(QTextDocument.ImageResource, QUrl(name), QByteArray(data))
    doc.setHtml(html)
    for name, data in images.items():  # setHtml() очищает ресурсы
        doc.addResource(QTextDocument.ImageResource, QUrl(name), QByteArray(data))
    doc.markContentsDirty(0, doc.characterCount())
    doc.setUndoRedoEnabled(undo)
    doc.setModified(False)


# ====================================================================== FB2 -> HTML
def _fb2_bytes(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".fb2")] or z.namelist()
            return z.read(names[0])
    with open(path, "rb") as f:
        return f.read()


def _href(el):
    for k, v in el.attrib.items():
        if k.endswith("href"):
            return v
    return ""


class _Fb2Html:
    def __init__(self, binaries):
        self.bin = binaries
        self.images = _Images()

    def img(self, el):
        data = self.bin.get(_href(el).lstrip("#"))
        return self.images.tag(data, el.get("alt", "")) if data else ""

    def inline(self, el):
        out = [_esc(el.text)]
        for ch in el:
            t = _ln(ch)
            inner = self.inline(ch)
            if t == "strong":
                out.append(f"<b>{inner}</b>")
            elif t == "emphasis":
                out.append(f"<i>{inner}</i>")
            elif t == "strikethrough":
                out.append(f"<s>{inner}</s>")
            elif t in ("sub", "sup"):
                out.append(f"<{t}>{inner}</{t}>")
            elif t == "code":
                out.append(f"<code>{inner}</code>")
            elif t == "a":
                href = _href(ch)
                if ch.get("type") == "note" or href.startswith("#"):
                    out.append(f"<sup>{inner}</sup>")
                else:
                    out.append(f'<a href="{_esc(href)}">{inner}</a>')
            elif t == "image":
                out.append(self.img(ch))
            else:
                out.append(inner)
            out.append(_esc(ch.tail))
        return "".join(out)

    def blocks(self, el, depth):
        out = []
        for ch in el:
            out.append(self.block(ch, depth))
        return "".join(out)

    def block(self, el, depth):
        t = _ln(el)
        if t == "p":
            return f"<p>{self.inline(el)}</p>"
        if t == "empty-line":
            return "<p><br/></p>"
        if t == "title":
            lines = [self.inline(p) for p in el if _ln(p) == "p"]
            lvl = min(max(depth, 1), 6)
            return f"<h{lvl}>{'<br/>'.join(lines)}</h{lvl}>"
        if t == "subtitle":
            return f'<p align="center"><b>{self.inline(el)}</b></p>'
        if t == "section":
            return self.blocks(el, depth + 1)
        if t == "epigraph":
            return "".join(f'<p align="right"><i>{self.inline(p)}</i></p>' for p in el.iter()
                           if _ln(p) in ("p", "v", "text-author"))
        if t in ("cite", "annotation"):
            return f"<blockquote>{self.blocks(el, depth)}</blockquote>"
        if t == "poem":
            parts = []
            for ch in el:
                c = _ln(ch)
                if c == "title":
                    parts.append("".join(f"<p><b>{self.inline(p)}</b></p>" for p in ch if _ln(p) == "p"))
                elif c == "stanza":
                    parts.append("".join(f"<p>{self.inline(v)}</p>" for v in ch if _ln(v) == "v") + "<p><br/></p>")
                elif c in ("text-author", "date"):
                    parts.append(f'<p align="right"><i>{self.inline(ch)}</i></p>')
                elif c == "epigraph":
                    parts.append(self.block(ch, depth))
            return f"<blockquote>{''.join(parts)}</blockquote>"
        if t == "text-author":
            return f'<p align="right"><i>{self.inline(el)}</i></p>'
        if t == "image":
            return f'<p align="center">{self.img(el)}</p>'
        if t == "table":
            rows = []
            for tr in el:
                if _ln(tr) != "tr":
                    continue
                cells = []
                for td in tr:
                    tag = "th" if _ln(td) == "th" else "td"
                    span = "".join(f' {a}="{td.get(a)}"' for a in ("colspan", "rowspan") if td.get(a))
                    cells.append(f"<{tag}{span}>{self.inline(td)}</{tag}>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            return f'<table border="1" cellspacing="0" cellpadding="4">{"".join(rows)}</table>'
        return self.blocks(el, depth)


def read_fb2(path):
    from lxml import etree
    root = etree.fromstring(_fb2_bytes(path), etree.XMLParser(recover=True, huge_tree=True))
    binaries = {}
    for b in root.iter():
        if _ln(b) == "binary" and b.get("id"):
            try:
                binaries[b.get("id")] = base64.b64decode(re.sub(r"\s", "", b.text or ""))
            except ValueError:
                pass
    meta = {"title": "", "authors": [], "lang": "ru", "annotation": "", "genre": "", "cover": None}
    ti = next((e for e in root.iter() if _ln(e) == "title-info"), None)
    if ti is not None:
        for ch in ti:
            t = _ln(ch)
            if t == "book-title":
                meta["title"] = "".join(ch.itertext()).strip()
            elif t == "author":
                parts = {(_ln(x)): "".join(x.itertext()).strip() for x in ch}
                name = " ".join(p for p in (parts.get("first-name"), parts.get("middle-name"),
                                            parts.get("last-name")) if p) or parts.get("nickname", "")
                if name:
                    meta["authors"].append(name)
            elif t == "lang":
                meta["lang"] = (ch.text or "ru").strip()
            elif t == "genre" and not meta["genre"]:
                meta["genre"] = (ch.text or "").strip()
            elif t == "annotation":
                meta["annotation"] = "\n".join(" ".join("".join(p.itertext()).split()) for p in ch)
            elif t == "coverpage":
                for im in ch:
                    meta["cover"] = binaries.get(_href(im).lstrip("#"))
    conv = _Fb2Html(binaries)
    parts = []
    bodies = [b for b in root if _ln(b) == "body"]
    for bi, body in enumerate(bodies):
        sections = [s for s in body if _ln(s) == "section"]
        if bi > 0:
            parts.append(CHAPTER_BREAK)
            name = body.get("name", "")
            parts.append(_t(f"<h1>{'Примечания' if name in ('notes', 'comments', '') else _esc(name)}</h1>"))
            for s in sections:
                parts.append(conv.blocks(s, 2))
            continue
        for k, ch in enumerate(body):
            t = _ln(ch)
            if t == "title":
                continue  # заголовок книги — из метаданных
            if t == "section":
                if parts:
                    parts.append(CHAPTER_BREAK)
                parts.append(conv.blocks(ch, 1))
            else:
                parts.append(conv.block(ch, 1))
    return "<html><body>" + "".join(parts) + "</body></html>", conv.images.items, meta


# ====================================================================== EPUB -> HTML
def _xml(data):
    from lxml import etree
    return etree.fromstring(data, etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False))


def _epub_paths(z):
    cont = _xml(z.read("META-INF/container.xml"))
    rf = next(e for e in cont.iter() if _ln(e) == "rootfile")
    return rf.get("full-path")


def read_epub(path):
    from lxml import etree
    z = zipfile.ZipFile(path)
    opf_path = _epub_paths(z)
    opf_dir = posixpath.dirname(opf_path)
    opf = _xml(z.read(opf_path))
    meta = {"title": "", "authors": [], "lang": "ru", "annotation": "", "genre": "", "cover": None}
    manifest, cover_id = {}, None
    for el in opf.iter():
        t = _ln(el)
        if t == "title" and not meta["title"]:
            meta["title"] = (el.text or "").strip()
        elif t == "creator" and (el.text or "").strip():
            meta["authors"].append(el.text.strip())
        elif t == "language" and el.text:
            meta["lang"] = el.text.strip()
        elif t == "description" and el.text:
            meta["annotation"] = re.sub(r"<[^>]+>", "", _html.unescape(el.text)).strip()
        elif t == "subject" and el.text and not meta["genre"]:
            meta["genre"] = el.text.strip()
        elif t == "meta" and el.get("name") == "cover":
            cover_id = el.get("content")
        elif t == "item":
            manifest[el.get("id")] = (posixpath.normpath(posixpath.join(opf_dir, el.get("href", ""))),
                                      el.get("media-type", ""), el.get("properties", ""))
    cover_path = None
    for iid, (href, mt, props) in manifest.items():
        if "cover-image" in props or (cover_id and iid == cover_id):
            cover_path = href
    if cover_path:
        try:
            meta["cover"] = z.read(cover_path)
        except KeyError:
            pass
    spine = [manifest[i.get("idref")][0] for i in opf.iter() if _ln(i) == "itemref" and i.get("idref") in manifest]
    images = _Images()
    parts = []
    for ci, chap in enumerate(spine):
        try:
            root = _xml(z.read(chap))
        except Exception:
            continue
        if root is None:
            continue
        body = next((e for e in root.iter() if _ln(e) == "body"), None)
        if body is None:
            continue
        html = _clean_chapter(body, posixpath.dirname(chap), z, images, cover_path)
        text = re.sub(r"<[^>]+>", "", html).strip()
        if ci == 0 and not text and ("cover" in chap.lower() or "<img" in html):
            continue  # страница-обложка: обложка хранится в метаданных
        if parts:
            parts.append(CHAPTER_BREAK)
        parts.append(html)
    return "<html><body>" + "".join(parts) + "</body></html>", images.items, meta


def _clean_chapter(body, base, z, images, cover_path):
    from lxml import etree
    for el in list(body.iter()):
        if not isinstance(el.tag, str):
            continue
        el.tag = _ln(el)
        for k in list(el.attrib):
            if k.startswith("{"):
                v = el.attrib.pop(k)
                if k.endswith("}href"):
                    el.set("href", v)
    for el in list(body.iter("script", "style", "link", "meta")):
        el.getparent().remove(el)
    for el in list(body.iter()):
        t = el.tag if isinstance(el.tag, str) else ""
        if t in HTML5_BLOCKS:
            el.tag = "div"
        elif t == "svg":
            ims = [i for i in el.iter() if i.tag == "image"]
            new = etree.Element("img")
            if ims:
                new.set("src", ims[0].get("href", ""))
            new.tail = el.tail
            el.getparent().replace(el, new)
        elif t == "a":
            href = el.get("href", "")
            if not re.match(r"(https?|mailto|ftp):", href):
                el.attrib.pop("href", None)
        if t in ("p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "li", "blockquote"):
            el.attrib.pop("class", None)
    for img in list(body.iter("img")):
        src = img.get("src", "")
        path = posixpath.normpath(posixpath.join(base, src.split("#")[0])) if src else ""
        data = None
        if src.startswith("data:"):
            try:
                data = base64.b64decode(src.split(",", 1)[1])
            except (ValueError, IndexError):
                pass
        elif path:
            try:
                data = z.read(path)
            except KeyError:
                pass
        tag = images.tag(data, img.get("alt", "")) if data else ""
        if not tag:
            img.getparent().remove(img) if img.getparent() is not None else None
            continue
        new = etree.fromstring(tag)
        new.tail = img.tail
        img.getparent().replace(img, new)
    out = [_esc(body.text)] if body.text else []
    for ch in body:
        out.append(etree.tostring(ch, method="html", encoding="unicode"))
    return "".join(out)


# ====================================================================== прочие книги через MuPDF (MOBI и т.п.)
def read_with_mupdf(path):
    from .pdfengine import fitz
    from lxml import etree, html as lhtml
    d = fitz.open(path)
    if d.is_reflowable:
        d.layout(width=480, height=20000, fontsize=11)
    md = d.metadata or {}
    meta = {"title": md.get("title") or os.path.splitext(os.path.basename(path))[0],
            "authors": [a.strip() for a in (md.get("author") or "").split(",") if a.strip()],
            "lang": "ru", "annotation": "", "genre": "", "cover": None}
    images = _Images()
    parts, last_ch = [], None
    for i in range(len(d)):
        loc = d.location_from_page_number(i) if d.is_reflowable else (i, 0)
        frag = d[i].get_text("xhtml")
        root = lhtml.fromstring(f"<div>{frag}</div>")
        for img in list(root.iter("img")):
            src = img.get("src", "")
            data = None
            if src.startswith("data:"):
                try:
                    data = base64.b64decode(src.split(",", 1)[1])
                except (ValueError, IndexError):
                    data = None
            tag = images.tag(data) if data else ""
            if tag:
                new = etree.fromstring(tag)
                new.tail = img.tail
                img.getparent().replace(img, new)
            else:
                img.drop_tree()
        html = "".join(etree.tostring(ch, method="html", encoding="unicode") for ch in root)
        if parts and loc[0] != last_ch:
            parts.append(CHAPTER_BREAK)
        last_ch = loc[0]
        parts.append(html)
    d.close()
    return "<html><body>" + "".join(parts) + "</body></html>", images.items, meta


def load_book(path, doc: QTextDocument):
    ext = book_ext(path)
    if ext in (".fb2", ".fbz"):
        html, images, meta = read_fb2(path)
    elif ext == ".epub":
        html, images, meta = read_epub(path)
    else:
        html, images, meta = read_with_mupdf(path)
    if not meta.get("title"):
        meta["title"] = os.path.splitext(os.path.basename(path))[0]
    set_html(doc, html, images)
    return meta


# ====================================================================== QTextDocument -> главы
def _is_break(block):
    return bool(block.blockFormat().pageBreakPolicy() & QTextFormat.PageBreak_AlwaysBefore)


def _block_empty(block):
    return not block.text().replace("￼", "").strip() and not any(
        f.charFormat().isImageFormat() for f in _fragments(block))


def chapters(qdoc):
    """-> [ {"title": str, "items": [("block", QTextBlock) | ("table", QTextTable)]} ]"""
    out = [{"title": "", "items": []}]
    for kind, obj in _iter_frame(qdoc.rootFrame().begin()):
        cur = out[-1]
        if kind == "block":
            level = obj.blockFormat().headingLevel()
            starts = _is_break(obj) or level == 1
            has_content = any(k == "table" or not _block_empty(o) for k, o in cur["items"])
            if starts and has_content:
                cur = {"title": "", "items": []}
                out.append(cur)
            if _is_break(obj) and _block_empty(obj):
                continue
            if level and not cur["title"] and obj.text().strip():
                cur["title"] = obj.text().replace(" ", " ").strip()
            cur["items"].append(("block", obj))
        elif kind == "table":
            cur["items"].append(("table", obj))
    out = [c for c in out if any(k == "table" or not _block_empty(o) for k, o in c["items"])]
    for k, c in enumerate(out):
        if not c["title"]:
            first = next((o.text().strip() for kk, o in c["items"] if kk == "block" and o.text().strip()), "")
            c["title"] = first[:60] if k == 0 and len(out) == 1 else _t(f"Глава {k + 1}")
    return out


def default_meta(qdoc, path, meta=None):
    m = {"title": "", "authors": [], "lang": "ru", "annotation": "", "genre": "", "cover": None}
    m.update({k: v for k, v in (meta or {}).items() if v})
    if not m["title"]:
        b = qdoc.begin()
        while b.isValid():
            if b.blockFormat().headingLevel() and b.text().strip():
                m["title"] = b.text().strip()
                break
            b = b.next()
        m["title"] = m["title"] or os.path.splitext(os.path.basename(path))[0]
    return m


def _img_mime(data):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    if data[:3] == b"GIF":
        return "image/gif", "gif"
    return "image/png", "png"


def _png_or_jpeg(data, img):
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"GIF":
        return data
    from PySide6.QtCore import QBuffer, QIODevice
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


# ====================================================================== запись EPUB
EPUB_CSS = """body { font-family: serif; line-height: 1.4; margin: 0 0.5em; }
h1, h2, h3, h4, h5, h6 { font-family: sans-serif; line-height: 1.2; margin: 1.2em 0 0.6em; }
h1 { font-size: 1.6em; text-align: center; } h2 { font-size: 1.35em; } h3 { font-size: 1.15em; }
p { margin: 0 0 0.4em; text-indent: 0; }
img { max-width: 100%; height: auto; }
table { border-collapse: collapse; margin: 0.6em 0; } td, th { border: 1px solid #888; padding: 0.2em 0.4em; }
blockquote { margin: 0.5em 2em; }
"""


class _HtmlOut:
    """Сериализация блоков QTextDocument в чистый XHTML."""

    def __init__(self, qdoc, add_image):
        self.qdoc = qdoc
        self.add_image = add_image  # (QTextImageFormat) -> src

    def inline(self, block):
        out = []
        for fr in _fragments(block):
            fmt = fr.charFormat()
            if fmt.isImageFormat():
                src = self.add_image(fmt.toImageFormat())
                if src:
                    out.append(src)
                continue
            text = fr.text().replace("￼", "")
            if not text:
                continue
            p = _fmt_props(fmt)
            t = _esc(text).replace(" ", "<br/>").replace("\n", "<br/>")
            style = []
            if p.get("color") and p["color"] not in ("#000000",):
                style.append(f"color:{p['color']}")
            if p.get("bg"):
                style.append(f"background-color:{p['bg']}")
            if p.get("u"):
                style.append("text-decoration:underline")
            if style:
                t = f'<span style="{";".join(style)}">{t}</span>'
            for key, tag in (("s", "s"), ("i", "em"), ("b", "strong")):
                if p.get(key):
                    t = f"<{tag}>{t}</{tag}>"
            if p.get("va") in ("super", "sub"):
                tag = "sup" if p["va"] == "super" else "sub"
                t = f"<{tag}>{t}</{tag}>"
            if p.get("href"):
                t = f'<a href="{_esc(p["href"])}">{t}</a>'
            out.append(t)
        return "".join(out)

    def block(self, block):
        bf = block.blockFormat()
        level = bf.headingLevel()
        tag = f"h{min(level, 6)}" if level else "p"
        al = _align(bf)
        style = f' style="text-align:{al}"' if al else ""
        if not level and bf.leftMargin() + bf.indent() * self.qdoc.indentWidth() > 20:
            style = f' style="margin-left:2em{";text-align:" + al if al else ""}"'
        inner = self.inline(block) or "<br/>"
        return f"<{tag}{style}>{inner}</{tag}>"

    def table(self, qt):
        rows = []
        for r in range(qt.rows()):
            cells = []
            for c in range(qt.columns()):
                cell = qt.cellAt(r, c)
                if cell.row() != r or cell.column() != c:
                    continue
                span = ""
                if cell.columnSpan() > 1:
                    span += f' colspan="{cell.columnSpan()}"'
                if cell.rowSpan() > 1:
                    span += f' rowspan="{cell.rowSpan()}"'
                inner = self.items(list(_iter_frame(cell.begin())))
                cells.append(f"<td{span}>{inner}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        return "<table>" + "".join(rows) + "</table>"

    def items(self, items):
        out = []
        open_list = None  # (objectIndex, tag)
        for kind, obj in items:
            ql = obj.textList() if kind == "block" else None
            key = ql.objectIndex() if ql is not None else None
            if open_list and open_list[0] != key:
                out.append(f"</{open_list[1]}>")
                open_list = None
            if kind == "table":
                out.append(self.table(obj))
            elif kind == "frame":
                out.append(self.items(list(_iter_frame(obj.begin()))))
            elif ql is not None:
                if open_list is None:
                    tag = "ul" if ql.format().style() in BULLET_STYLES else "ol"
                    indent = ql.format().indent()
                    st = f' style="margin-left:{indent * 1.5:.1f}em"' if indent > 1 else ""
                    out.append(f"<{tag}{st}>")
                    open_list = (key, tag)
                out.append(f"<li>{self.inline(obj)}</li>")
            else:
                out.append(self.block(obj))
        if open_list:
            out.append(f"</{open_list[1]}>")
        return "".join(out)


def write_epub(qdoc, path, meta):
    meta = default_meta(qdoc, path, meta)
    pictures = {}  # путь в архиве -> байты
    seen = {}

    def add_image(fmt):
        name = fmt.name()
        if name not in seen:
            data, img = image_bytes(qdoc, name)
            if not data:
                return ""
            data = _png_or_jpeg(data, img)
            _, ext = _img_mime(data)
            fn = f"images/img{len(pictures) + 1}.{ext}"
            pictures[fn] = data
            seen[name] = fn
        w = fmt.width()
        st = f' style="width:{min(100, w / 6.4):.0f}%"' if w and w < 600 else ""
        return f'<img src="{seen[name]}" alt=""{st}/>'

    out = _HtmlOut(qdoc, add_image)
    chaps = chapters(qdoc)
    lang = meta.get("lang") or "ru"
    files = []
    for k, ch in enumerate(chaps):
        body = out.items(ch["items"])
        files.append((f"chapter{k + 1:03d}.xhtml", ch["title"], _xhtml(ch["title"], body, lang)))
    cover = meta.get("cover")
    cover_fn = None
    if cover:
        img = QImage.fromData(cover)
        if not img.isNull():
            cover = _png_or_jpeg(cover, img)
            cover_fn = "images/cover." + _img_mime(cover)[1]
    uid = "urn:uuid:" + str(uuid.uuid4())
    title = _esc(meta["title"])
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
                '<item id="css" href="style.css" media-type="text/css"/>']
    spine = []
    if cover_fn:
        manifest.append(f'<item id="cover-image" href="{cover_fn}" media-type="{_img_mime(cover)[0]}" '
                        f'properties="cover-image"/>')
        manifest.append('<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="cover" linear="no"/>')
    for k, (fn, _, _) in enumerate(files):
        manifest.append(f'<item id="c{k + 1}" href="{fn}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="c{k + 1}"/>')
    for k, fn in enumerate(pictures):
        manifest.append(f'<item id="i{k + 1}" href="{fn}" media-type="{_img_mime(pictures[fn])[0]}"/>')
    creators = "".join(f"<dc:creator>{_esc(a)}</dc:creator>" for a in meta.get("authors") or [])
    desc = f"<dc:description>{_esc(meta['annotation'])}</dc:description>" if meta.get("annotation") else ""
    subj = f"<dc:subject>{_esc(meta['genre'])}</dc:subject>" if meta.get("genre") else ""
    opf = (f'<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="{OPF}" version="3.0" unique-identifier="bookid" '
           f'xml:lang="{lang}"><metadata xmlns:dc="{DC}"><dc:identifier id="bookid">{uid}</dc:identifier>'
           f'<dc:title>{title}</dc:title>{creators}<dc:language>{_esc(lang)}</dc:language>{desc}{subj}'
           f'<meta property="dcterms:modified">{now}</meta>'
           + ('<meta name="cover" content="cover-image"/>' if cover_fn else "") +
           f'</metadata><manifest>{"".join(manifest)}</manifest><spine toc="ncx">{"".join(spine)}</spine></package>')
    nav_items = "".join(f'<li><a href="{fn}">{_esc(t)}</a></li>' for fn, t, _ in files)
    nav = _xhtml(_t("Содержание"), _t(f'<nav xmlns:epub="http://www.idpf.org/2007/ops" epub:type="toc" id="toc">'
                               f'<h1>Содержание</h1><ol>{nav_items}</ol></nav>'), lang)
    ncx_points = "".join(f'<navPoint id="n{k + 1}" playOrder="{k + 1}"><navLabel><text>{_esc(t)}</text></navLabel>'
                         f'<content src="{fn}"/></navPoint>' for k, (fn, t, _) in enumerate(files))
    ncx = (f'<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
           f'<head><meta name="dtb:uid" content="{uid}"/></head><docTitle><text>{title}</text></docTitle>'
           f'<navMap>{ncx_points}</navMap></ncx>')

    def w(tmp):
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            z.writestr("META-INF/container.xml",
                       '<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" '
                       'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                       '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                       '</rootfiles></container>')
            z.writestr("OEBPS/content.opf", opf)
            z.writestr("OEBPS/nav.xhtml", nav)
            z.writestr("OEBPS/toc.ncx", ncx)
            z.writestr("OEBPS/style.css", EPUB_CSS)
            if cover_fn:
                z.writestr("OEBPS/" + cover_fn, cover)
                z.writestr("OEBPS/cover.xhtml", _xhtml(meta["title"], f'<div style="text-align:center">'
                                                                     f'<img src="{cover_fn}" alt=""/></div>', lang))
            for fn, _, data in files:
                z.writestr("OEBPS/" + fn, data)
            for fn, data in pictures.items():
                z.writestr("OEBPS/" + fn, data)
    officeio._atomic(path, w)


def _xhtml(title, body, lang):
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" '
            f'xml:lang="{lang}" lang="{lang}"><head><meta charset="utf-8"/><title>{_esc(title)}</title>'
            f'<link rel="stylesheet" type="text/css" href="style.css"/></head><body>{body}</body></html>')


# ====================================================================== запись FB2
class _Fb2Out:
    def __init__(self, qdoc):
        self.qdoc = qdoc
        self.binaries = {}  # id -> (mime, bytes)
        self.seen = {}

    def image_id(self, name):
        if name not in self.seen:
            data, img = image_bytes(self.qdoc, name)
            if not data:
                return None
            data = _png_or_jpeg(data, img)
            if data[:3] == b"GIF":
                from PySide6.QtCore import QBuffer, QIODevice
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                img.save(buf, "PNG")
                data = bytes(buf.data())
            mime, ext = _img_mime(data)
            iid = f"img{len(self.binaries) + 1}.{ext}"
            self.binaries[iid] = (mime, data)
            self.seen[name] = iid
        return self.seen[name]

    def inline(self, block):
        out = []
        for fr in _fragments(block):
            fmt = fr.charFormat()
            if fmt.isImageFormat():
                iid = self.image_id(fmt.toImageFormat().name())
                if iid:
                    out.append(f'<image l:href="#{iid}"/>')
                continue
            text = fr.text().replace("￼", "")
            if not text:
                continue
            p = _fmt_props(fmt)
            t = _esc(text).replace(" ", " ").replace("\t", " ")
            for key, tag in (("s", "strikethrough"), ("i", "emphasis"), ("b", "strong")):
                if p.get(key):
                    t = f"<{tag}>{t}</{tag}>"
            if p.get("va") in ("super", "sub"):
                tag = "sup" if p["va"] == "super" else "sub"
                t = f"<{tag}>{t}</{tag}>"
            if p.get("href"):
                t = f'<a l:href="{_esc(p["href"])}">{t}</a>'
            out.append(t)
        return "".join(out)

    def only_image(self, block):
        frs = [f for f in _fragments(block) if f.text().replace("￼", "").strip() or f.charFormat().isImageFormat()]
        return len(frs) == 1 and frs[0].charFormat().isImageFormat()

    def paragraph(self, block):
        if _block_empty(block):
            return "<empty-line/>"
        if self.only_image(block):
            fr = next(f for f in _fragments(block) if f.charFormat().isImageFormat())
            iid = self.image_id(fr.charFormat().toImageFormat().name())
            return f'<image l:href="#{iid}"/>' if iid else "<empty-line/>"
        prefix = ""
        ql = block.textList()
        if ql is not None:
            prefix = "• " if ql.format().style() in BULLET_STYLES else (ql.itemText(block) + " ")
            prefix = " " * 2 * max(0, ql.format().indent() - 1) + prefix
        return f"<p>{_esc(prefix)}{self.inline(block)}</p>"

    def table(self, qt):
        rows = []
        for r in range(qt.rows()):
            cells = []
            for c in range(qt.columns()):
                cell = qt.cellAt(r, c)
                if cell.row() != r or cell.column() != c:
                    continue
                span = ""
                if cell.columnSpan() > 1:
                    span += f' colspan="{cell.columnSpan()}"'
                if cell.rowSpan() > 1:
                    span += f' rowspan="{cell.rowSpan()}"'
                texts = [self.inline(b) for k, b in _iter_frame(cell.begin()) if k == "block"]
                cells.append(f"<td{span}>{' '.join(t for t in texts if t)}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        return "<table>" + "".join(rows) + "</table>"

    def body(self):
        out = []
        stack = []  # уровни открытых секций

        def open_section(level):
            while stack and stack[-1] >= level:
                out.append("</section>")
                stack.pop()
            out.append("<section>")
            stack.append(level)

        for ci, ch in enumerate(chapters(self.qdoc)):
            while stack:
                out.append("</section>")
                stack.pop()
            first = True
            for kind, obj in ch["items"]:
                if kind == "table":
                    if not stack:
                        open_section(1)
                    out.append(self.table(obj))
                    continue
                level = obj.blockFormat().headingLevel()
                if level and obj.text().strip():
                    open_section(level if not first else 1)
                    lines = [_esc(x.strip()) for x in obj.text().split(" ") if x.strip()]
                    out.append("<title>" + "".join(f"<p>{x}</p>" for x in lines) + "</title>")
                else:
                    if not stack:
                        open_section(1)
                    out.append(self.paragraph(obj))
                first = False
        while stack:
            out.append("</section>")
            stack.pop()
        return "".join(out)


def _fb2_author(name):
    parts = name.split()
    if len(parts) == 1:
        return f"<author><nickname>{_esc(parts[0])}</nickname></author>"
    if len(parts) == 2:
        return f"<author><first-name>{_esc(parts[0])}</first-name><last-name>{_esc(parts[1])}</last-name></author>"
    return (f"<author><first-name>{_esc(parts[0])}</first-name><middle-name>{_esc(' '.join(parts[1:-1]))}"
            f"</middle-name><last-name>{_esc(parts[-1])}</last-name></author>")


def write_fb2(qdoc, path, meta):
    meta = default_meta(qdoc, path, meta)
    w = _Fb2Out(qdoc)
    body = w.body()
    cover = ""
    if meta.get("cover"):
        img = QImage.fromData(meta["cover"])
        if not img.isNull():
            data = _png_or_jpeg(meta["cover"], img)
            mime, ext = _img_mime(data)
            w.binaries["cover." + ext] = (mime, data)
            cover = f'<coverpage><image l:href="#cover.{ext}"/></coverpage>'
    authors = meta.get("authors") or []
    ann = "".join(f"<p>{_esc(x)}</p>" for x in (meta.get("annotation") or "").split("\n") if x.strip())
    today = datetime.date.today().isoformat()
    title_lines = "".join(f"<p>{_esc(a)}</p>" for a in authors) + f"<p>{_esc(meta['title'])}</p>"
    xml = (f'<?xml version="1.0" encoding="utf-8"?>\n<FictionBook xmlns="{FB}" xmlns:l="{XL}">'
           f'<description><title-info><genre>{_esc(meta.get("genre") or "prose")}</genre>'
           + ("".join(_fb2_author(a) for a in authors) or _t("<author><nickname>Неизвестен</nickname></author>")) +
           f'<book-title>{_esc(meta["title"])}</book-title>'
           + (f"<annotation>{ann}</annotation>" if ann else "") + cover +
           f'<lang>{_esc(meta.get("lang") or "ru")}</lang></title-info>'
           f'<document-info><author><nickname>DKPReadEditor</nickname></author>'
           f'<program-used>DKPReadEditor</program-used><date value="{today}">{today}</date>'
           f'<id>{uuid.uuid4()}</id><version>1.0</version></document-info></description>'
           f'<body><title>{title_lines}</title>{body}</body>'
           + "".join(f'<binary id="{iid}" content-type="{mime}">{base64.b64encode(data).decode()}</binary>'
                     for iid, (mime, data) in w.binaries.items()) +
           "</FictionBook>")
    data = xml.encode("utf-8")
    if book_ext(path) == ".fbz":
        def wz(tmp):
            name = re.sub(r"(\.fb2)?\.(zip|fbz)$", "", os.path.basename(path), flags=re.I) + ".fb2"
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(name, data)
        officeio._atomic(path, wz)
    else:
        officeio._atomic_bytes(path, data)
