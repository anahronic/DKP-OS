# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Чтение и запись текстовых документов: DOCX, DOC (только текст), ODT, RTF, HTML и простой текст.

Все «богатые» форматы читаются в промежуточную модель (список абзацев и таблиц), из которой
строится QTextDocument редактора. Запись идёт из QTextDocument обратно в нужный формат.

Модель:
  абзац   {"type": "p", "runs": [(текст, свойства)], "align", "left", "first", "before",
           "after", "line", "heading", "list": (ключ, вид, уровень), "page_break"}
  таблица {"type": "table", "rows": [[{"blocks": [...], "span", "rowspan", "skip", "bg"}]],
           "widths": [...]}
  свойства фрагмента: b, i, u, s, font, size (pt), color, bg ("#rrggbb"), va ("super"/"sub"),
           href; картинка — ("\ufffc", {"image": bytes, "w": px, "h": px}).
"""
import base64
import io
import os
import re
import struct
import unicodedata
import uuid
import zipfile

from PySide6.QtCore import Qt, QUrl, QByteArray, QBuffer, QIODevice
from PySide6.QtGui import (QTextDocument, QTextCursor, QTextCharFormat, QTextBlockFormat,
                           QTextListFormat, QTextTableFormat, QTextImageFormat, QTextLength,
                           QTextFormat, QTextDocumentWriter, QTextTable, QColor, QFont, QImage,
                           QBrush)
from .i18n import _t
from .core import safefile

PX = 96 / 72  # пункты -> пиксели
MM = 72 / 25.4  # миллиметры -> пункты
# лист: размер и поля в пунктах — {"w", "h", "l", "r", "t", "b"}; по умолчанию A4, поля 2 см
DEFAULT_PAGE = {"w": 210 * MM, "h": 297 * MM, "l": 20 * MM, "r": 20 * MM, "t": 20 * MM, "b": 20 * MM}
PAPER_SIZES = [("A3", 297, 420), ("A4", 210, 297), ("A5", 148, 210), ("B5", 176, 250),
               ("Letter", 215.9, 279.4), ("Legal", 215.9, 355.6)]  # мм, книжная ориентация
HEADING_SIZES = {1: 20, 2: 16, 3: 14, 4: 13, 5: 12, 6: 11}

RICH_EXTS = {".docx", ".doc", ".odt", ".rtf", ".htm", ".html"}
RICH_WRITE_EXTS = {".docx", ".odt", ".rtf", ".htm", ".html"}
PLAIN_EXTS = {
    ".txt", ".text", ".md", ".markdown", ".log", ".csv", ".tsv", ".ini", ".cfg", ".conf", ".json",
    ".xml", ".yaml", ".yml", ".toml", ".properties", ".reg", ".nfo", ".srt", ".sub", ".tex",
    ".bat", ".cmd", ".ps1", ".sh", ".vbs", ".py", ".pyw", ".js", ".ts", ".css", ".scss", ".php",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".java", ".kt", ".go", ".rs", ".sql", ".lua", ".pl",
    ".rb", ".swift", ".m3u", ".cue", ".env", ".gitignore", ".diff", ".patch", ".rst", ".asc"}

LIST_STYLES = {
    "bullet": QTextListFormat.ListDisc, "decimal": QTextListFormat.ListDecimal,
    "lowerLetter": QTextListFormat.ListLowerAlpha, "upperLetter": QTextListFormat.ListUpperAlpha,
    "lowerRoman": QTextListFormat.ListLowerRoman, "upperRoman": QTextListFormat.ListUpperRoman}
BULLET_STYLES = (QTextListFormat.ListDisc, QTextListFormat.ListCircle, QTextListFormat.ListSquare)


def ext_of(path):
    return os.path.splitext(path or "")[1].lower()


def is_rich(path):
    return ext_of(path) in RICH_EXTS


def is_document(path):
    e = ext_of(path)
    return e in RICH_EXTS or e in PLAIN_EXTS


def can_write(path):
    return ext_of(path) != ".doc"


def looks_like_text(path):
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
    except OSError:
        return False
    if head.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return True
    if b"\x00" in head:
        return False
    bad = sum(1 for b in head if b < 9 or 13 < b < 32)
    return bad <= len(head) // 200


# ====================================================================== простой текст
_C0 = frozenset(range(0x20)) - {0x09, 0x0A, 0x0D}


def _plausible_text(text: str) -> bool:
    if not text:
        return False
    ok = sum(1 for c in text if c.isprintable() or c in "\t\n\r")
    return ok / len(text) >= 0.97


def guess_utf16(data: bytes):
    """UTF-16 без BOM (KL-003). Старшие байты символов одного алфавита — управляющие коды C0
    (латиница 0x00, греческий 0x03, кириллица 0x04, иврит 0x05…), которых почти нет в 8-битном
    тексте. Решение принимается только при строгом декодировании без ошибок и правдоподобном тексте;
    иначе None — тогда пользователь выбирает кодировку вручную («Перечитать в кодировке…»)."""
    sample = data[:4096]
    if len(sample) < 8:
        return None
    sample = sample[:len(sample) - len(sample) % 2]
    for enc, hi, lo in (("utf-16-le", sample[1::2], sample[0::2]), ("utf-16-be", sample[0::2], sample[1::2])):
        ctrl_hi = sum(b in _C0 for b in hi) / len(hi)
        ctrl_lo = sum(b in _C0 for b in lo) / len(lo)
        if ctrl_hi < 0.5 or ctrl_hi < 3 * ctrl_lo:
            continue
        try:
            text = data[:len(data) - len(data) % 2].decode(enc)
        except UnicodeDecodeError:
            continue
        if len(data) % 2 == 0 and _plausible_text(text):
            return enc
    return None


def decode_text(data: bytes):
    """-> (текст, кодировка, перевод строки)."""
    if data.startswith(b"\xef\xbb\xbf"):
        enc = "utf-8-sig"
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        enc = "utf-16"
    else:
        enc = guess_utf16(data)
        if enc is None:
            try:
                data.decode("utf-8")
                enc = "utf-8"
            except UnicodeDecodeError:
                enc = "cp1251"
    text = data.decode(enc, errors="replace")
    newline = "\r\n" if "\r\n" in text else ("\r" if "\r" in text and "\n" not in text else "\n")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, enc, newline


def read_text(path):
    with open(path, "rb") as f:
        return decode_text(f.read())


def write_text(path, text, encoding="utf-8", newline="\r\n"):
    data = text.replace("\r\n", "\n").replace("\n", newline).encode(encoding, errors="replace")
    _atomic_bytes(path, data)


def _atomic_bytes(path, data):
    """Атомарная безопасная запись байтов (core.safefile, QA-001-001)."""
    safefile.write_bytes(path, data)


def _atomic(path, write_fn):
    """Атомарная безопасная запись через писателя ``write_fn(tmp_path)`` (core.safefile, QA-001-001)."""
    safefile.write_atomic(path, write_fn)


def save_pdf_atomic(doc, path, **kw):
    """Сохранить документ PyMuPDF через временный файл и замену (DKP-DEV-001.18):
    сбой посреди записи не портит существующий файл и не оставляет временных файлов."""
    _atomic(path, lambda tmp: doc.save(tmp, **kw))


def write_text_native(path, text):
    """Текст с переводами строк платформы (как open(path, "w")), но атомарно."""
    safefile.write_text(path, text, encoding="utf-8", newline=None)


# ====================================================================== построение QTextDocument
def _char_format(p):
    f = QTextCharFormat()
    if p.get("b"):
        f.setFontWeight(QFont.Bold)
    if p.get("i"):
        f.setFontItalic(True)
    if p.get("u"):
        f.setFontUnderline(True)
    if p.get("s"):
        f.setFontStrikeOut(True)
    if p.get("font"):
        f.setFontFamilies([p["font"]])
    if p.get("size"):
        f.setFontPointSize(float(p["size"]))
    if p.get("color"):
        f.setForeground(QColor(p["color"]))
    if p.get("bg"):
        f.setBackground(QColor(p["bg"]))
    if p.get("va") == "super":
        f.setVerticalAlignment(QTextCharFormat.AlignSuperScript)
    elif p.get("va") == "sub":
        f.setVerticalAlignment(QTextCharFormat.AlignSubScript)
    if p.get("href"):
        f.setAnchor(True)
        f.setAnchorHref(p["href"])
        if not p.get("color"):
            f.setForeground(QColor("#0563c1"))
        f.setFontUnderline(True)
    return f


def _block_format(b):
    bf = QTextBlockFormat()
    al = {"center": Qt.AlignHCenter, "right": Qt.AlignRight, "justify": Qt.AlignJustify,
          "left": Qt.AlignLeft}.get(b.get("align"))
    if al is not None:
        bf.setAlignment(al)
    if not b.get("list"):
        if b.get("left"):
            bf.setLeftMargin(max(0.0, b["left"] * PX))
        if b.get("first"):
            bf.setTextIndent(b["first"] * PX)
    if b.get("right"):
        bf.setRightMargin(max(0.0, b["right"] * PX))
    if b.get("before") is not None:
        bf.setTopMargin(max(0.0, b["before"] * PX))
    if b.get("after") is not None:
        bf.setBottomMargin(max(0.0, b["after"] * PX))
    if b.get("line") and abs(b["line"] - 100) > 1:
        bf.setLineHeight(float(b["line"]), QTextBlockFormat.ProportionalHeight.value
                         if hasattr(QTextBlockFormat.ProportionalHeight, "value")
                         else int(QTextBlockFormat.ProportionalHeight))
    if b.get("heading"):
        bf.setHeadingLevel(int(b["heading"]))
    if b.get("page_break"):
        bf.setPageBreakPolicy(QTextFormat.PageBreak_AlwaysBefore)
    if b.get("rtl"):  # абзац справа налево (иврит, арабский) — KL-001
        bf.setLayoutDirection(Qt.RightToLeft)
    return bf


def _is_rtl(bf: QTextBlockFormat) -> bool:
    return bf.hasProperty(QTextFormat.LayoutDirection) and bf.layoutDirection() == Qt.RightToLeft


def add_image_resource(doc: QTextDocument, data: bytes):
    """Кладёт картинку в ресурсы документа (как исходные байты), возвращает (имя, QImage)."""
    img = QImage.fromData(data)
    if img.isNull():
        return None, None
    name = f"image-{uuid.uuid4().hex[:12]}"
    doc.addResource(QTextDocument.ImageResource, QUrl(name), QByteArray(data))
    return name, img


class _Builder:
    def __init__(self, doc: QTextDocument):
        self.doc = doc
        self.lists = {}

    def emit(self, cur, items):
        fresh = True
        for it in items:
            if it.get("type") == "table":
                if not it.get("rows"):
                    continue
                cur = self.table(cur, it)
                fresh = True
            else:
                self.para(cur, it, fresh)
                fresh = False
        return cur

    def para(self, cur, b, fresh):
        bf = _block_format(b)
        if fresh:
            cur.setBlockFormat(bf)
            cur.setBlockCharFormat(QTextCharFormat())
        else:
            cur.insertBlock(bf, QTextCharFormat())
        lst = b.get("list")
        if lst:
            key, kind, level = lst
            k = (key, level)
            ql = self.lists.get(k)
            if ql is None:
                lf = QTextListFormat()
                lf.setStyle(LIST_STYLES.get(kind, QTextListFormat.ListDisc))
                lf.setIndent(int(level) + 1)
                self.lists[k] = cur.createList(lf)
            else:
                ql.add(cur.block())
        heading = b.get("heading") or 0
        for text, p in b.get("runs", []):
            if "image" in p:
                self.image(cur, p)
                continue
            if not text:
                continue
            if heading:
                p = dict(p)
                p.setdefault("size", HEADING_SIZES.get(heading, 12))
                if p.get("b") is None:
                    p["b"] = True
            cur.insertText(text.replace("\r", "").replace("\n", "\u2028"), _char_format(p))

    def image(self, cur, p):
        name, img = add_image_resource(self.doc, p["image"])
        if not name:
            return
        f = QTextImageFormat()
        f.setName(name)
        w, h = p.get("w"), p.get("h")
        if w and h:
            f.setWidth(float(w))
            f.setHeight(float(h))
        else:
            f.setWidth(img.width())
            f.setHeight(img.height())
        cur.insertImage(f)

    def table(self, cur, t):
        rows = t["rows"]
        nr = len(rows)
        nc = max(1, max(sum(c.get("span", 1) for c in r) for r in rows))
        tf = QTextTableFormat()
        tf.setBorder(1)
        tf.setBorderBrush(QBrush(QColor("#7f7f7f")))
        tf.setCellPadding(4)
        tf.setCellSpacing(0)
        try:
            tf.setBorderCollapse(True)
        except AttributeError:
            pass
        tf.setWidth(QTextLength(QTextLength.PercentageLength, 100))
        widths = t.get("widths") or []
        if len(widths) == nc and sum(widths) > 0:
            total = float(sum(widths))
            tf.setColumnWidthConstraints([QTextLength(QTextLength.PercentageLength, w * 100 / total)
                                          for w in widths])
        table = cur.insertTable(nr, nc, tf)
        merges = []
        for r, row in enumerate(rows):
            c = 0
            for cell in row:
                span = max(1, cell.get("span", 1))
                if c >= nc:
                    break
                if not cell.get("skip"):
                    tc = table.cellAt(r, c)
                    self.emit(tc.firstCursorPosition(), cell.get("blocks", []))
                    if cell.get("bg"):
                        cf = tc.format()
                        cf.setBackground(QColor(cell["bg"]))
                        tc.setFormat(cf)
                    rs = max(1, cell.get("rowspan", 1))
                    if span > 1 or rs > 1:
                        merges.append((r, c, min(rs, nr - r), min(span, nc - c)))
                c += span
        for r, c, rs, cs in merges:
            table.mergeCells(r, c, rs, cs)
        after = table.lastCursorPosition()
        after.movePosition(QTextCursor.NextBlock)
        return after


def build(doc: QTextDocument, items, meta=None):
    meta = meta or {}
    undo = doc.isUndoRedoEnabled()
    doc.setUndoRedoEnabled(False)
    doc.clear()
    if meta.get("font"):
        fam, size = meta["font"]
        f = QFont(fam or doc.defaultFont().family())
        f.setPointSizeF(float(size or 11))
        doc.setDefaultFont(f)
    _Builder(doc).emit(QTextCursor(doc), items)
    doc.setUndoRedoEnabled(undo)
    doc.setModified(False)


# ====================================================================== DOCX: чтение
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
V_NS = "urn:schemas-microsoft-com:vml"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _m(tag):
    return f"{{{M_NS}}}{tag}"


def _grp(s: str) -> str:
    return s if len(s) <= 1 or (s.startswith("(") and s.endswith(")")) else f"({s})"


def omml_to_text(el) -> str:
    """Формула Word (OMML) → линейная запись (KL-002): дроби (a)/(b), степени x^2, индексы x_i, корни √,
    скобки, суммы и интегралы. Структура формулы теряется, содержимое — нет."""
    tag = el.tag

    def part(name):
        c = el.find(_m(name))
        return omml_to_text(c) if c is not None else ""

    def chr_of(pr_name, child, default):
        pr = el.find(_m(pr_name))
        c = pr.find(_m(child)) if pr is not None else None
        v = c.get(_m("val")) if c is not None else None
        return default if v is None else v

    if tag == _m("t"):
        return el.text or ""
    if tag in (_m("rPr"), _m("ctrlPr"), _m("fPr"), _m("dPr"), _m("naryPr"), _m("radPr"), _m("sSupPr"),
               _m("sSubPr"), _m("sSubSupPr"), _m("funcPr"), _m("oMathParaPr")):
        return ""
    if tag == _m("f"):
        return f"{_grp(part('num'))}/{_grp(part('den'))}"
    if tag == _m("sSup"):
        return f"{part('e')}^{_grp(part('sup'))}"
    if tag == _m("sSub"):
        return f"{part('e')}_{_grp(part('sub'))}"
    if tag == _m("sSubSup"):
        return f"{part('e')}_{_grp(part('sub'))}^{_grp(part('sup'))}"
    if tag == _m("rad"):
        deg = part("deg")
        return (f"root{_grp(deg)}" if deg else "√") + _grp(part("e"))
    if tag == _m("d"):
        beg, end = chr_of("dPr", "begChr", "("), chr_of("dPr", "endChr", ")")
        sep = chr_of("dPr", "sepChr", ",")
        return beg + sep.join(omml_to_text(e) for e in el.findall(_m("e"))) + end
    if tag == _m("nary"):
        op = chr_of("naryPr", "chr", "∫")
        sub, sup = part("sub"), part("sup")
        return op + (f"_{_grp(sub)}" if sub else "") + (f"^{_grp(sup)}" if sup else "") + " " + part("e")
    if tag == _m("func"):
        return f"{part('fName')}{_grp(part('e'))}"
    return "".join(omml_to_text(c) for c in el)


def _w(tag):
    return f"{{{W}}}{tag}"


def _wv(el, attr="val"):
    return None if el is None else el.get(_w(attr))


def _on(el):
    return _wv(el) not in ("0", "false", "off", "none")


HIGHLIGHT = {"yellow": "#ffff00", "green": "#00ff00", "cyan": "#00ffff", "magenta": "#ff00ff",
             "blue": "#0000ff", "red": "#ff0000", "darkBlue": "#000080", "darkCyan": "#008080",
             "darkGreen": "#008000", "darkMagenta": "#800080", "darkRed": "#800000",
             "darkYellow": "#808000", "darkGray": "#808080", "lightGray": "#c0c0c0",
             "black": "#000000", "white": "#ffffff"}
JC = {"left": "left", "start": "left", "center": "center", "right": "right", "end": "right",
      "both": "justify", "distribute": "justify"}


def _tw(v):
    try:
        return int(float(v)) / 20.0
    except (TypeError, ValueError):
        return None


class _DocxReader:
    def __init__(self, path):
        from docx import Document
        self.d = Document(path)
        self.part = self.d.part
        self.styles = {}
        self.default_pstyle = None
        st_el = self.d.styles.element
        for s in st_el.findall(_w("style")):
            sid = s.get(_w("styleId"))
            self.styles[sid] = s
            if s.get(_w("type")) == "paragraph" and s.get(_w("default")) in ("1", "true"):
                self.default_pstyle = sid
        dd = st_el.find(_w("docDefaults"))
        self.theme = self._theme_fonts()
        self.def_rpr = self._rpr(dd.find(f"{_w('rPrDefault')}/{_w('rPr')}")) if dd is not None else {}
        self.def_ppr = self._ppr(dd.find(f"{_w('pPrDefault')}/{_w('pPr')}")) if dd is not None else {}
        self._srpr, self._sppr = {}, {}
        self.nums, self.abstract = {}, {}
        self.omml_count = 0  # формулы Word, переведённые в текст (KL-002)
        try:
            from docx.opc.constants import RELATIONSHIP_TYPE as RT
            np_ = self.part.part_related_by(RT.NUMBERING)
            for a in np_.element.findall(_w("abstractNum")):
                self.abstract[a.get(_w("abstractNumId"))] = a
            for n in np_.element.findall(_w("num")):
                self.nums[n.get(_w("numId"))] = self.abstract.get(_wv(n.find(_w("abstractNumId"))))
        except Exception:
            pass

    def _theme_fonts(self):
        fonts = {"minor": "Calibri", "major": "Calibri Light"}
        try:
            from docx.opc.constants import RELATIONSHIP_TYPE as RT
            from lxml import etree
            th = etree.fromstring(self.part.part_related_by(RT.THEME).blob)
            for key, tag in (("minor", "minorFont"), ("major", "majorFont")):
                el = th.find(f".//{{{A_NS}}}{tag}/{{{A_NS}}}latin")
                if el is not None and el.get("typeface"):
                    fonts[key] = el.get("typeface")
        except Exception:
            pass
        return fonts

    # ------------------------------------------------ свойства
    def _rpr(self, rpr):
        p = {}
        if rpr is None:
            return p
        for tag, key in (("b", "b"), ("i", "i"), ("strike", "s"), ("dstrike", "s"), ("vanish", "hidden")):
            e = rpr.find(_w(tag))
            if e is not None:
                p[key] = _on(e)
        u = rpr.find(_w("u"))
        if u is not None:
            p["u"] = _wv(u) not in (None, "none")
        f = rpr.find(_w("rFonts"))
        if f is not None:
            name = f.get(_w("ascii")) or f.get(_w("hAnsi")) or f.get(_w("cs"))
            theme = f.get(_w("asciiTheme")) or f.get(_w("hAnsiTheme"))
            if name:
                p["font"] = name
            elif theme:
                p["font"] = self.theme["major" if theme.startswith("major") else "minor"]
        sz = rpr.find(_w("sz"))
        if sz is not None and _wv(sz):
            try:
                p["size"] = int(_wv(sz)) / 2
            except ValueError:
                pass
        c = rpr.find(_w("color"))
        if c is not None and _wv(c) and _wv(c) != "auto":
            p["color"] = "#" + _wv(c)
        shd = rpr.find(_w("shd"))
        if shd is not None and shd.get(_w("fill")) not in (None, "auto"):
            p["bg"] = "#" + shd.get(_w("fill"))
        hl = rpr.find(_w("highlight"))
        if hl is not None:
            if _wv(hl) in HIGHLIGHT:
                p["bg"] = HIGHLIGHT[_wv(hl)]
            elif _wv(hl) == "none":
                p["bg"] = None
        va = rpr.find(_w("vertAlign"))
        if va is not None:
            p["va"] = {"superscript": "super", "subscript": "sub"}.get(_wv(va))
        return p

    @staticmethod
    def _ppr(ppr):
        p = {}
        if ppr is None:
            return p
        jc = ppr.find(_w("jc"))
        if jc is not None and _wv(jc) in JC:
            p["align"] = JC[_wv(jc)]
        bidi = ppr.find(_w("bidi"))
        if bidi is not None:
            p["rtl"] = _on(bidi)
        ind = ppr.find(_w("ind"))
        if ind is not None:
            left = ind.get(_w("left")) or ind.get(_w("start"))
            if left is not None:
                p["left"] = _tw(left)
            right = ind.get(_w("right")) or ind.get(_w("end"))
            if right is not None:
                p["right"] = _tw(right)
            if ind.get(_w("firstLine")) is not None:
                p["first"] = _tw(ind.get(_w("firstLine")))
            if ind.get(_w("hanging")) is not None:
                p["first"] = -(_tw(ind.get(_w("hanging"))) or 0)
        sp = ppr.find(_w("spacing"))
        if sp is not None:
            if sp.get(_w("before")) is not None:
                p["before"] = _tw(sp.get(_w("before")))
            if sp.get(_w("after")) is not None:
                p["after"] = _tw(sp.get(_w("after")))
            if sp.get(_w("line")) is not None and sp.get(_w("lineRule")) in (None, "auto"):
                try:
                    p["line"] = int(sp.get(_w("line"))) / 240 * 100
                except ValueError:
                    pass
        num = ppr.find(_w("numPr"))
        if num is not None:
            if num.find(_w("numId")) is not None:
                p["numId"] = _wv(num.find(_w("numId")))
            if num.find(_w("ilvl")) is not None:
                p["ilvl"] = int(_wv(num.find(_w("ilvl"))) or 0)
        ol = ppr.find(_w("outlineLvl"))
        if ol is not None:
            try:
                p["outline"] = int(_wv(ol))
            except (TypeError, ValueError):
                pass
        pb = ppr.find(_w("pageBreakBefore"))
        if pb is not None:
            p["page_break"] = _on(pb)
        return p

    def _chain(self, sid):
        chain, seen = [], set()
        while sid and sid in self.styles and sid not in seen:
            seen.add(sid)
            chain.append(self.styles[sid])
            sid = _wv(self.styles[sid].find(_w("basedOn")))
        return list(reversed(chain))

    def style_rpr(self, sid):
        if sid not in self._srpr:
            p = {}
            for s in self._chain(sid):
                p.update(self._rpr(s.find(_w("rPr"))))
            self._srpr[sid] = p
        return self._srpr[sid]

    def style_ppr(self, sid):
        if sid not in self._sppr:
            p = {}
            for s in self._chain(sid):
                p.update(self._ppr(s.find(_w("pPr"))))
            self._sppr[sid] = p
        return self._sppr[sid]

    def heading_of(self, sid):
        for s in reversed(self._chain(sid)):
            name = (_wv(s.find(_w("name"))) or "").lower()
            m = re.fullmatch(r"(heading|заголовок)\s*(\d)", name)
            if m:
                return int(m.group(2))
        return 0

    def list_kind(self, num_id, ilvl):
        a = self.nums.get(num_id)
        if a is None:
            return None
        for lvl in a.findall(_w("lvl")):
            if lvl.get(_w("ilvl")) == str(ilvl):
                fmt = _wv(lvl.find(_w("numFmt")))
                if fmt == "none":
                    return None
                return fmt if fmt in LIST_STYLES else ("bullet" if fmt == "bullet" else "decimal")
        return "bullet"

    # ------------------------------------------------ структура
    def read(self):
        items = self.blocks(self.d.element.body)
        base = dict(self.def_rpr)
        base.update(self.style_rpr(self.default_pstyle))
        meta = {"font": (base.get("font") or self.theme["minor"], base.get("size") or 11)}
        if self.omml_count:
            meta["omml_formulas"] = self.omml_count
        sect = self.d.element.body.find(_w("sectPr"))
        if sect is not None:
            page = dict(DEFAULT_PAGE)
            for el, keys in ((sect.find(_w("pgSz")), (("w", "w"), ("h", "h"))),
                             (sect.find(_w("pgMar")), (("left", "l"), ("right", "r"), ("top", "t"), ("bottom", "b")))):
                if el is None:
                    continue
                for attr, k in keys:
                    try:
                        page[k] = abs(float(el.get(_w(attr)))) / 20
                    except (TypeError, ValueError):
                        pass
            meta["page"] = page
            meta["text_width_pt"] = page["w"] - page["l"] - page["r"]
        return items, meta

    def blocks(self, parent):
        out = []
        for el in parent.iterchildren():
            tag = el.tag
            if tag == _w("p"):
                out.append(self.para(el))
            elif tag == _w("tbl"):
                out.append(self.table(el))
            elif tag == _w("sdt"):
                c = el.find(_w("sdtContent"))
                if c is not None:
                    out.extend(self.blocks(c))
            elif tag in (_w("ins"), _w("customXml"), _w("smartTag")):
                out.extend(self.blocks(el))
        return out

    def para(self, p):
        ppr = p.find(_w("pPr"))
        sid = _wv(ppr.find(_w("pStyle"))) if ppr is not None else None
        sid = sid or self.default_pstyle
        pp = dict(self.def_ppr)
        pp.update(self.style_ppr(sid))
        pp.update(self._ppr(ppr))
        base = dict(self.def_rpr)
        base.update(self.style_rpr(sid))
        runs = []
        self.runs(p, base, runs, None)
        blk = {"type": "p", "runs": runs}
        for k in ("align", "left", "right", "first", "before", "after", "line", "page_break", "rtl"):
            if pp.get(k) is not None:
                blk[k] = pp[k]
        heading = self.heading_of(sid)
        if not heading and pp.get("outline") is not None and pp["outline"] < 9:
            heading = pp["outline"] + 1
        if heading:
            blk["heading"] = heading
        num_id = pp.get("numId")
        if num_id and num_id != "0":
            ilvl = pp.get("ilvl", 0)
            kind = self.list_kind(num_id, ilvl)
            if kind:
                blk["list"] = (num_id, kind, ilvl)
        return blk

    def runs(self, el, base, out, href):
        for ch in el.iterchildren():
            t = ch.tag
            if t == _w("r"):
                self.run(ch, base, out, href)
            elif t == _w("hyperlink"):
                url = href
                rid = ch.get(f"{{{R_NS}}}id")
                if rid:
                    try:
                        url = self.part.rels[rid].target_ref
                    except KeyError:
                        pass
                elif ch.get(_w("anchor")):
                    url = "#" + ch.get(_w("anchor"))
                self.runs(ch, base, out, url)
            elif t in (_w("ins"), _w("smartTag"), _w("customXml"), _w("fldSimple"), _w("bdo"), _w("dir")):
                self.runs(ch, base, out, href)
            elif t == _w("sdt"):
                c = ch.find(_w("sdtContent"))
                if c is not None:
                    self.runs(c, base, out, href)
            elif t in (_m("oMath"), _m("oMathPara")):
                # KL-002: формула Word не пропадает молча — её содержимое показывается линейным текстом,
                # а документ помечается, чтобы предупредить пользователя перед перезаписью DOCX
                n = 1 if t == _m("oMath") else max(1, len(ch.findall(_m("oMath"))))
                self.omml_count += n
                text = omml_to_text(ch)
                if text:
                    out.append((text, dict({k: v for k, v in base.items() if v not in (None, False)}, italic=True)))

    def run(self, r, base, out, href):
        props = dict(base)
        rpr = r.find(_w("rPr"))
        if rpr is not None:
            rs = rpr.find(_w("rStyle"))
            if rs is not None:
                props.update(self.style_rpr(_wv(rs)))
            props.update(self._rpr(rpr))
        if props.pop("hidden", False):
            return
        props = {k: v for k, v in props.items() if v not in (None, False)}
        if href:
            props["href"] = href
        buf = []

        def flush():
            if buf:
                out.append(("".join(buf), props))
                buf.clear()

        for ch in r.iterchildren():
            t = ch.tag
            if t == _w("t"):
                buf.append(ch.text or "")
            elif t == _w("tab"):
                buf.append("\t")
            elif t in (_w("br"), _w("cr")):
                buf.append("\n")
            elif t == _w("noBreakHyphen"):
                buf.append("\u2011")
            elif t == _w("sym"):
                try:
                    code = int(ch.get(_w("char")), 16)
                    buf.append(chr(code - 0xF000 if code >= 0xF000 else code))
                except (TypeError, ValueError):
                    pass
            elif t in (_w("drawing"), _w("pict"), _w("object")) or t.endswith("}AlternateContent"):
                img = self.image(ch)
                if img:
                    flush()
                    out.append(("\ufffc", img))
        flush()

    def image(self, el):
        rid = None
        for b in el.iter(f"{{{A_NS}}}blip"):
            rid = b.get(f"{{{R_NS}}}embed")
            break
        if rid is None:
            for b in el.iter(f"{{{V_NS}}}imagedata"):
                rid = b.get(f"{{{R_NS}}}id")
                break
        if not rid:
            return None
        try:
            blob = self.part.related_parts[rid].blob
        except KeyError:
            return None
        img = {"image": blob}
        for ext in el.iter(f"{{{WP_NS}}}extent"):
            try:
                img["w"] = int(ext.get("cx")) / 9525
                img["h"] = int(ext.get("cy")) / 9525
            except (TypeError, ValueError):
                pass
            break
        return img

    def table(self, tbl):
        grid = []
        for g in tbl.findall(f"{_w('tblGrid')}/{_w('gridCol')}"):
            try:
                grid.append(int(g.get(_w("w")) or 0))
            except ValueError:
                grid.append(0)
        rows, origin = [], {}
        for tr in tbl.findall(_w("tr")):
            row, col = [], 0
            gb = tr.find(f"{_w('trPr')}/{_w('gridBefore')}")
            if gb is not None:
                n = int(_wv(gb) or 0)
                if n:
                    row.append({"blocks": [], "span": n})
                    col += n
            for tc in tr.findall(_w("tc")):
                pr = tc.find(_w("tcPr"))
                span, vm, bg = 1, None, None
                if pr is not None:
                    gs = pr.find(_w("gridSpan"))
                    if gs is not None:
                        span = max(1, int(_wv(gs) or 1))
                    v = pr.find(_w("vMerge"))
                    if v is not None:
                        vm = _wv(v) or "continue"
                    shd = pr.find(_w("shd"))
                    if shd is not None and shd.get(_w("fill")) not in (None, "auto"):
                        bg = "#" + shd.get(_w("fill"))
                if vm == "continue" and col in origin:
                    origin[col]["rowspan"] = origin[col].get("rowspan", 1) + 1
                    cell = {"blocks": [], "span": span, "skip": True}
                else:
                    cell = {"blocks": self.blocks(tc), "span": span, "bg": bg}
                    if vm == "restart":
                        origin[col] = cell
                    else:
                        origin.pop(col, None)
                row.append(cell)
                col += span
            rows.append(row)
        return {"type": "table", "rows": rows, "widths": grid}


def read_docx(path):
    return _DocxReader(path).read()


# ====================================================================== DOC (Word 97-2003): только текст
def read_doc(path):
    import olefile
    ole = olefile.OleFileIO(path)
    try:
        wd = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", wd, 0x0A)[0]
        if flags & 0x0100:
            raise ValueError(_t("Документ зашифрован (защищён паролем)."))
        tname = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(tname):
            raise ValueError(_t("Повреждённый или неподдерживаемый файл DOC."))
        tbl = ole.openstream(tname).read()
    finally:
        ole.close()
    ccp_text = struct.unpack_from("<i", wd, 0x4C)[0]
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x01A2)
    i = fc_clx
    while i < fc_clx + lcb_clx and tbl[i] == 1:
        i += 3 + struct.unpack_from("<H", tbl, i + 1)[0]
    if tbl[i] != 2:
        raise ValueError(_t("Не удалось прочитать структуру документа DOC."))
    lcb = struct.unpack_from("<I", tbl, i + 1)[0]
    plc = tbl[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}i", plc, 0)
    parts = []
    total = 0
    for k in range(n):
        fc = struct.unpack_from("<I", plc, 4 * (n + 1) + 8 * k + 2)[0]
        length = cps[k + 1] - cps[k]
        if fc & 0x40000000:
            off = (fc & 0x3FFFFFFF) // 2
            parts.append(wd[off:off + length].decode("cp1252", errors="replace"))
        else:
            parts.append(wd[fc:fc + 2 * length].decode("utf-16-le", errors="replace"))
        total += length
        if total >= ccp_text:
            break
    text = "".join(parts)[:ccp_text]
    # поля: \x13 код \x14 результат \x15 — оставляем только результат
    out, depth_skip = [], []
    for ch in text:
        if ch == "\x13":
            depth_skip.append(True)
        elif ch == "\x14":
            if depth_skip:
                depth_skip[-1] = False
        elif ch == "\x15":
            if depth_skip:
                depth_skip.pop()
        elif depth_skip and depth_skip[-1]:
            continue
        else:
            out.append(ch)
    text = "".join(out)
    table = {"\x07": "\t", "\x0b": "\n", "\x0c": "\r", "\x1e": "\u2011", "\x1f": "", "\x01": "",
             "\x08": "", "\x02": "", "\x05": "", "\xa0": "\xa0"}
    text = "".join(table.get(c, c) for c in text)
    items = [{"type": "p", "runs": [(line.rstrip("\t") if line.endswith("\t\t") else line, {})]}
             for line in text.split("\r")]
    if items and not items[-1]["runs"][0][0]:
        items.pop()
    return items, {"font": ("Times New Roman", 12)}


# ====================================================================== ODT: чтение
NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
}


def _o(prefix, tag):
    return f"{{{NS[prefix]}}}{tag}"


def _len_pt(s):
    m = re.match(r"\s*(-?[\d.]+)\s*(cm|mm|in|pt|pc|px)?", s or "")
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    return v * {"cm": 28.3465, "mm": 2.83465, "in": 72, "pt": 1, "pc": 12, "px": 0.75}[m.group(2) or "pt"]


ODF_NUM = {"1": "decimal", "a": "lowerLetter", "A": "upperLetter", "i": "lowerRoman", "I": "upperRoman"}
_WS = re.compile(r"[ \t\r\n]+")


class _OdtReader:
    def __init__(self, path):
        from lxml import etree
        self.z = zipfile.ZipFile(path)
        names = set(self.z.namelist())
        self.content = etree.fromstring(self.z.read("content.xml"))
        self.stylesdoc = etree.fromstring(self.z.read("styles.xml")) if "styles.xml" in names else None
        self.styles, self.defaults, self.list_styles = {}, {}, {}
        self.col_widths = {}
        for root in (self.stylesdoc, self.content):
            if root is None:
                continue
            for s in root.iter(_o("style", "style")):
                self.styles[(s.get(_o("style", "family")), s.get(_o("style", "name")))] = s
                cp = s.find(_o("style", "table-column-properties"))
                if cp is not None:
                    self.col_widths[s.get(_o("style", "name"))] = _len_pt(cp.get(_o("style", "column-width")))
            for s in root.iter(_o("style", "default-style")):
                self.defaults[s.get(_o("style", "family"))] = s
            for ls in root.iter(_o("text", "list-style")):
                levels = {}
                for lv in ls:
                    try:
                        n = int(lv.get(_o("text", "level"), "1")) - 1
                    except ValueError:
                        continue
                    if lv.tag == _o("text", "list-level-style-bullet"):
                        levels[n] = "bullet"
                    elif lv.tag == _o("text", "list-level-style-number"):
                        levels[n] = ODF_NUM.get(lv.get(_o("style", "num-format"), "1"))
                self.list_styles[ls.get(_o("style", "name"))] = levels
        self._cache = {}
        self.list_counter = 0

    @staticmethod
    def _text_props(tp):
        p = {}
        if tp is None:
            return p
        fw = tp.get(_o("fo", "font-weight"))
        if fw:
            p["b"] = fw == "bold" or (fw.isdigit() and int(fw) >= 600)
        fs = tp.get(_o("fo", "font-style"))
        if fs:
            p["i"] = fs in ("italic", "oblique")
        ul = tp.get(_o("style", "text-underline-style"))
        if ul:
            p["u"] = ul != "none"
        lt = tp.get(_o("style", "text-line-through-style"))
        if lt:
            p["s"] = lt != "none"
        size = tp.get(_o("fo", "font-size"))
        if size and not size.endswith("%"):
            p["size"] = _len_pt(size)
        fn = tp.get(_o("style", "font-name")) or tp.get(_o("fo", "font-family"))
        if fn:
            p["font"] = fn.strip("'\"")
        c = tp.get(_o("fo", "color"))
        if c:
            p["color"] = c
        bg = tp.get(_o("fo", "background-color"))
        if bg:
            p["bg"] = None if bg == "transparent" else bg
        pos = tp.get(_o("style", "text-position"))
        if pos:
            if pos.startswith("super") or (pos[0].isdigit() and not pos.startswith("0%")):
                p["va"] = "super"
            elif pos.startswith("sub") or pos.startswith("-"):
                p["va"] = "sub"
        return p

    @staticmethod
    def _para_props(pp):
        p = {}
        if pp is None:
            return p
        al = pp.get(_o("fo", "text-align"))
        if al:
            p["align"] = {"start": "left", "left": "left", "center": "center", "end": "right",
                          "right": "right", "justify": "justify"}.get(al)
        wm = pp.get(_o("style", "writing-mode"))
        if wm in ("rl-tb", "rl"):
            p["rtl"] = True
        for attr, key in (("margin-left", "left"), ("margin-right", "right"), ("text-indent", "first"),
                          ("margin-top", "before"), ("margin-bottom", "after")):
            v = pp.get(_o("fo", attr))
            if v:
                p[key] = _len_pt(v)
        lh = pp.get(_o("fo", "line-height"))
        if lh and lh.endswith("%"):
            try:
                p["line"] = float(lh[:-1])
            except ValueError:
                pass
        return p

    def resolve(self, family, name):
        key = (family, name)
        if key in self._cache:
            return self._cache[key]
        chain, seen, n = [], set(), name
        while n and (family, n) in self.styles and n not in seen:
            seen.add(n)
            s = self.styles[(family, n)]
            chain.append(s)
            n = s.get(_o("style", "parent-style-name"))
        chain.reverse()
        d = self.defaults.get(family)
        if d is not None:
            chain.insert(0, d)
        pp, tp, extra = {}, {}, {}
        for s in chain:
            pp.update(self._para_props(s.find(_o("style", "paragraph-properties"))))
            tp.update(self._text_props(s.find(_o("style", "text-properties"))))
            if s.get(_o("style", "list-style-name")):
                extra["list_style"] = s.get(_o("style", "list-style-name"))
            if s.get(_o("style", "default-outline-level")):
                extra["outline"] = s.get(_o("style", "default-outline-level"))
            tcp = s.find(_o("style", "table-cell-properties"))
            if tcp is not None and tcp.get(_o("fo", "background-color")) not in (None, "transparent"):
                extra["bg"] = tcp.get(_o("fo", "background-color"))
        self._cache[key] = (pp, tp, extra)
        return self._cache[key]

    def read(self):
        body = self.content.find(f"{_o('office', 'body')}/{_o('office', 'text')}")
        items = self.blocks(body, None) if body is not None else []
        _, tp, _ = self.resolve("paragraph", "Standard")
        meta = {"font": (tp.get("font") or "Liberation Serif", tp.get("size") or 12)}
        page = self.page_layout()
        if page:
            meta["page"] = page
        return items, meta

    def page_layout(self):
        """Размер листа и поля из макета страницы основного стиля страницы."""
        root = self.stylesdoc
        if root is None:
            return None
        mp = next(root.iter(_o("style", "master-page")), None)
        name = mp.get(_o("style", "page-layout-name")) if mp is not None else None
        for pl in root.iter(_o("style", "page-layout")):
            if name is not None and pl.get(_o("style", "name")) != name:
                continue
            pr = pl.find(_o("style", "page-layout-properties"))
            if pr is None:
                return None
            page = dict(DEFAULT_PAGE)
            m = _len_pt(pr.get(_o("fo", "margin")))
            if m is not None:
                page.update(l=m, r=m, t=m, b=m)
            for attr, k in (("page-width", "w"), ("page-height", "h"), ("margin-left", "l"),
                            ("margin-right", "r"), ("margin-top", "t"), ("margin-bottom", "b")):
                v = _len_pt(pr.get(_o("fo", attr)))
                if v is not None:
                    page[k] = abs(v)
            return page
        return None

    def blocks(self, parent, list_ctx):
        out = []
        first = True
        for el in parent:
            tag = el.tag
            if tag in (_o("text", "p"), _o("text", "h")):
                out.append(self.para(el, list_ctx if first else None))
                first = False
            elif tag == _o("text", "list"):
                style = el.get(_o("text", "style-name")) or (list_ctx or {}).get("style")
                if list_ctx:
                    ctx = {"style": style, "level": list_ctx["level"] + 1, "key": list_ctx["key"]}
                else:
                    self.list_counter += 1
                    ctx = {"style": style, "level": 0, "key": f"odt{self.list_counter}"}
                for item in el:
                    if item.tag in (_o("text", "list-item"), _o("text", "list-header")):
                        out.extend(self.blocks(item, ctx if item.tag == _o("text", "list-item") else None))
                first = False
            elif tag == _o("table", "table"):
                out.append(self.table(el))
                first = False
            elif tag in (_o("text", "section"), _o("text", "index-body"), _o("text", "table-of-content"),
                         _o("text", "alphabetical-index"), _o("text", "illustration-index"),
                         _o("text", "user-index"), _o("text", "table-index"), _o("text", "object-index"),
                         _o("text", "bibliography")):
                out.extend(self.blocks(el, None))
        return out

    def para(self, el, list_ctx):
        pp, tp, extra = self.resolve("paragraph", el.get(_o("text", "style-name")))
        blk = {"type": "p", "runs": []}
        blk.update({k: v for k, v in pp.items() if v is not None})
        if el.tag == _o("text", "h"):
            try:
                blk["heading"] = int(el.get(_o("text", "outline-level")) or extra.get("outline") or 1)
            except ValueError:
                blk["heading"] = 1
        if list_ctx:
            levels = self.list_styles.get(list_ctx["style"]) or self.list_styles.get(extra.get("list_style")) or {}
            kind = levels.get(list_ctx["level"], "bullet")
            if kind:
                blk["list"] = (list_ctx["key"], kind, list_ctx["level"])
        self.inline(el, dict(tp), blk["runs"], None)
        return blk

    def _txt(self, s):
        return _WS.sub(" ", s) if s else ""

    def inline(self, el, props, out, href):
        def add(text, p):
            if text:
                q = {k: v for k, v in p.items() if v not in (None, False)}
                if href:
                    q["href"] = href
                out.append((text, q))

        add(self._txt(el.text), props)
        for ch in el:
            tag = ch.tag
            if tag == _o("text", "span"):
                p2 = dict(props)
                p2.update(self.resolve("text", ch.get(_o("text", "style-name")))[1])
                sub = []
                self.inline(ch, p2, sub, href)
                out.extend(sub)
            elif tag == _o("text", "a"):
                sub = []
                self.inline(ch, props, sub, ch.get(_o("xlink", "href")))
                out.extend(sub)
            elif tag == _o("text", "s"):
                add(" " * int(ch.get(_o("text", "c"), "1") or 1), props)
            elif tag == _o("text", "tab"):
                add("\t", props)
            elif tag == _o("text", "line-break"):
                add("\n", props)
            elif tag == _o("draw", "frame"):
                img = self.frame_image(ch)
                if img:
                    out.append(("\ufffc", img))
            elif tag in (_o("text", "note"), _o("office", "annotation"), _o("text", "bookmark"),
                         _o("text", "bookmark-start"), _o("text", "bookmark-end"),
                         _o("text", "soft-page-break"), _o("office", "annotation-end")):
                pass
            else:
                sub = []
                self.inline(ch, props, sub, href)
                out.extend(sub)
            add(self._txt(ch.tail), props)

    def frame_image(self, fr):
        im = fr.find(_o("draw", "image"))
        if im is None:
            return None
        href = im.get(_o("xlink", "href"))
        try:
            data = self.z.read(href)
        except (KeyError, TypeError):
            return None
        img = {"image": data}
        w, h = _len_pt(fr.get(_o("svg", "width"))), _len_pt(fr.get(_o("svg", "height")))
        if w and h:
            img["w"], img["h"] = w * PX, h * PX
        return img

    def table(self, el):
        widths = []
        for col in el.iter(_o("table", "table-column")):
            rep = min(int(col.get(_o("table", "number-columns-repeated"), "1")), 256)
            widths += [self.col_widths.get(col.get(_o("table", "style-name"))) or 0] * rep

        def rows_of(e):
            for c in e:
                if c.tag == _o("table", "table-row"):
                    yield c
                elif c.tag in (_o("table", "table-header-rows"), _o("table", "table-rows"),
                               _o("table", "table-row-group")):
                    yield from rows_of(c)

        rows = []
        for tr in rows_of(el):
            row, pending = [], 0
            for tc in tr:
                rep = min(int(tc.get(_o("table", "number-columns-repeated"), "1")), 64)
                if tc.tag == _o("table", "table-cell"):
                    span = int(tc.get(_o("table", "number-columns-spanned"), "1"))
                    rs = int(tc.get(_o("table", "number-rows-spanned"), "1"))
                    bg = self.resolve("table-cell", tc.get(_o("table", "style-name")))[2].get("bg")
                    for _ in range(rep):
                        row.append({"blocks": self.blocks(tc, None), "span": span, "rowspan": rs, "bg": bg})
                    pending = span - 1
                elif tc.tag == _o("table", "covered-table-cell"):
                    for _ in range(rep):
                        if pending > 0:
                            pending -= 1
                        else:
                            row.append({"blocks": [], "span": 1, "skip": True})
            rows.append(row)
        if widths and not any(widths):
            widths = []
        return {"type": "table", "rows": rows, "widths": widths}


def read_odt(path):
    return _OdtReader(path).read()


# ====================================================================== RTF: чтение
_RTF_TOKEN = re.compile(r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}\r\n]+)|[\r\n]+",
                        re.S)
CHARSET_CP = {0: None, 1: None, 2: "cp1252", 77: "mac_roman", 128: "cp932", 129: "cp949",
              134: "cp936", 136: "cp950", 161: "cp1253", 162: "cp1254", 163: "cp1258",
              177: "cp1255", 178: "cp1256", 186: "cp1257", 204: "cp1251", 222: "cp874",
              238: "cp1250", 255: "cp437"}
RTF_SKIP = {"stylesheet", "info", "header", "footer", "headerl", "headerr", "headerf", "footerl",
            "footerr", "footerf", "footnote", "annotation", "listtable", "listoverridetable",
            "rsidtbl", "generator", "xmlnstbl", "themedata", "colorschememapping", "datastore",
            "latentstyles", "object", "nonshppict", "revtbl", "filetbl", "pgdsctbl", "template",
            "comment", "atnid", "atnauthor", "userprops", "docvar", "objdata", "shpinst",
            "mmathPr", "fldinst", "pnseclvl", "bkmkstart", "bkmkend", "xe", "tc", "txe"}
RTF_SYMBOLS = {"emdash": "—", "endash": "–", "bullet": "•", "lquote": "‘", "rquote": "’",
               "ldblquote": "“", "rdblquote": "”", "tab": "\t", "line": "\n", "emspace": "\u2003",
               "enspace": "\u2002", "qmspace": "\u2005"}


class _RtfReader:
    def __init__(self, data: bytes):
        self.src = data.decode("latin-1")
        self.fonts, self.colors = {}, []
        self.ansi_cp = "cp1252"
        self.deff = 0
        self.items = []
        self.runs = []
        self.cell, self.row, self.rows = [], [], []
        self.row_cellx, self.widths = [], None
        self.next_page_break = False

    def _cp(self, st):
        f = self.fonts.get(st.get("f", self.deff))
        cp = CHARSET_CP.get(f[1]) if f else None
        return cp or self.ansi_cp

    def _props(self, st):
        p = {}
        for k in ("b", "i", "u", "s"):
            if st.get(k):
                p[k] = True
        f = self.fonts.get(st.get("f", self.deff))
        if f and f[0]:
            p["font"] = f[0]
        if st.get("fs"):
            p["size"] = st["fs"] / 2
        for key, k in (("cf", "color"), ("bg", "bg")):
            idx = st.get(key)
            if idx and 0 < idx < len(self.colors) and self.colors[idx]:
                p[k] = self.colors[idx]
        if st.get("va"):
            p["va"] = st["va"]
        if st.get("href"):
            p["href"] = st["href"]
        return p

    def _text(self, st, text):
        if not text or st.get("skip"):
            return
        dest = st.get("dest")
        if dest == "fonttbl":
            st["fname"] = st.get("fname", "") + text
            if ";" in st["fname"]:
                name = st["fname"].split(";")[0].strip()
                self.fonts[st.get("fnum", 0)] = (name, st.get("fcharset", 0))
                st["fname"] = ""
            return
        if dest == "colortbl":
            for _ in range(text.count(";")):
                if "red" in st or "green" in st or "blue" in st:
                    self.colors.append("#%02x%02x%02x" % (st.get("red", 0), st.get("green", 0), st.get("blue", 0)))
                else:
                    self.colors.append(None)
                for k in ("red", "green", "blue"):
                    st.pop(k, None)
            return
        if dest == "pict":
            st["hex"].append(text)
            return
        if dest == "fldinst":
            st["inst"].append(text)
            return
        if st.get("hidden"):
            return
        p = self._props(st)
        if self.runs and self.runs[-1][1] == p and "image" not in p:
            self.runs[-1] = (self.runs[-1][0] + text, p)
        else:
            self.runs.append((text, p))

    def _finish_para(self, st, in_cell=False):
        blk = {"type": "p", "runs": self.runs}
        for k in ("align", "left", "first", "before", "after", "heading", "rtl"):
            if st["para"].get(k) is not None:
                blk[k] = st["para"][k]
        if self.next_page_break:
            blk["page_break"] = True
            self.next_page_break = False
        self.runs = []
        if st["para"].get("intbl") or in_cell:
            self.cell.append(blk)
        else:
            self._close_table()
            self.items.append(blk)

    def _close_table(self):
        if self.row:
            self.rows.append(self.row)
            self.row = []
        if self.rows:
            self.items.append({"type": "table", "rows": self.rows, "widths": self.widths or []})
        self.rows, self.widths = [], None

    def read(self):
        st = {"uc": 1, "para": {}}
        stack = []
        pending = bytearray()
        skip_chars = 0
        new_group = False

        def flush_bytes():
            nonlocal pending
            if pending:
                self._text(st, pending.decode(self._cp(st), errors="replace"))
                pending = bytearray()

        for m in _RTF_TOKEN.finditer(self.src):
            word, param, hexb, sym, brace, text = m.groups()
            if hexb is None and pending:
                flush_bytes()
            if hexb is not None:
                if skip_chars:
                    skip_chars -= 1
                    continue
                if st.get("dest") == "pict":
                    continue
                pending.append(int(hexb, 16))
                continue
            if text is not None:
                if skip_chars:
                    cut = min(skip_chars, len(text))
                    text = text[cut:]
                    skip_chars -= cut
                if text and any(ord(c) > 127 for c in text):
                    text = text.encode("latin-1").decode(self._cp(st), errors="replace")
                self._text(st, text)
                new_group = False
                continue
            if brace == "{":
                stack.append(st)
                st = dict(st)
                st["para"] = stack[-1]["para"]  # свойства абзаца общие для групп
                st.pop("star", None)
                if st.get("dest") == "fldinst":
                    st["inst"] = stack[-1]["inst"]
                new_group = True
                skip_chars = 0
                continue
            if brace == "}":
                closing = st
                if not stack:
                    break
                st = stack.pop()
                if closing.get("dest") == "pict" and st.get("dest") != "pict":
                    self._pict(closing)
                if closing.get("dest") == "fldinst" and st.get("dest") != "fldinst":
                    mm = re.search(r'HYPERLINK\s+(?:\\l\s+)?"([^"]+)"', "".join(closing["inst"]))
                    if mm:
                        st["fld_href"] = mm.group(1)
                if closing.get("dest") == "fonttbl" and closing.get("fname", "").strip() and st.get("dest") == "fonttbl":
                    pass
                skip_chars = 0
                new_group = False
                continue
            if sym is not None:
                if sym == "*":
                    st["star"] = True
                elif sym in "\\{}":
                    self._text(st, sym)
                elif sym == "~":
                    self._text(st, "\u00a0")
                elif sym == "_":
                    self._text(st, "\u2011")
                elif sym in "\r\n":
                    if not st.get("skip"):
                        self._finish_para(st)
                continue
            # управляющее слово
            p = int(param) if param is not None else None
            first = new_group
            new_group = False
            if st.get("skip"):
                continue
            if first or st.get("star"):
                if word in ("fonttbl", "colortbl"):
                    st["dest"] = word
                    continue
                if word == "pict":
                    st["dest"] = "pict"
                    st["hex"], st["pfmt"] = [], None
                    continue
                if word == "fldinst":
                    st["dest"] = "fldinst"
                    st["inst"] = []
                    continue
                if word == "fldrslt":
                    st["dest"] = None
                    st["href"] = st.get("fld_href")
                    continue
                if word == "shppict":
                    st.pop("star", None)
                    continue
                if word in RTF_SKIP or st.get("star"):
                    st["skip"] = True
                    continue
            self._word(st, word, p)
            if word == "u" and p is not None:
                skip_chars = st.get("uc", 1)
        flush_bytes()
        if self.runs:
            self._finish_para(st)
        if self.cell or self.row:
            if self.cell:
                self.row.append({"blocks": self.cell, "span": 1})
                self.cell = []
        self._close_table()
        size = 12
        f = self.fonts.get(self.deff)
        return self.items, {"font": (f[0] if f else "Times New Roman", size)}

    def _pict(self, st):
        fmt = st.get("pfmt")
        if fmt not in ("png", "jpeg"):
            return
        try:
            data = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", "".join(st.get("hex", []))))
        except ValueError:
            return
        img = {"image": data}
        sx, sy = st.get("scalex", 100) / 100, st.get("scaley", 100) / 100
        if st.get("wgoal") and st.get("hgoal"):
            img["w"] = st["wgoal"] / 20 * PX * sx
            img["h"] = st["hgoal"] / 20 * PX * sy
        self.runs.append(("\ufffc", img))

    def _word(self, st, w, p):
        dest = st.get("dest")
        if dest == "fonttbl":
            if w == "f":
                st["fnum"] = p or 0
                st["fname"] = ""
            elif w == "fcharset":
                st["fcharset"] = p or 0
            return
        if dest == "colortbl":
            if w in ("red", "green", "blue"):
                st[w] = p or 0
            return
        if dest == "pict":
            if w in ("pngblip", "jpegblip"):
                st["pfmt"] = w[:-4]
            elif w in ("emfblip", "wmetafile", "macpict", "dibitmap", "wbitmap"):
                st["pfmt"] = "unsupported"
            elif w == "picwgoal":
                st["wgoal"] = p
            elif w == "pichgoal":
                st["hgoal"] = p
            elif w == "picscalex":
                st["scalex"] = p or 100
            elif w == "picscaley":
                st["scaley"] = p or 100
            return
        if dest == "fldinst":
            return
        para = st["para"]
        if w == "ansicpg" and p:
            self.ansi_cp = f"cp{p}"
        elif w == "deff":
            self.deff = p or 0
        elif w == "uc":
            st["uc"] = p or 0
        elif w == "u" and p is not None:
            self._text(st, chr(p + 65536 if p < 0 else p))
        elif w == "par":
            self._finish_para(st)
        elif w == "pard":
            para.clear()
        elif w == "plain":
            for k in ("b", "i", "u", "s", "fs", "cf", "bg", "va", "hidden"):
                st.pop(k, None)
            st["f"] = self.deff
        elif w in ("b", "i", "strike", "striked"):
            st[{"strike": "s", "striked": "s"}.get(w, w)] = p != 0
        elif w in ("ul", "uld", "uldb", "ulw", "uldash", "ulwave", "ulth", "uldashd", "uldashdd"):
            st["u"] = p != 0
        elif w == "ulnone":
            st["u"] = False
        elif w == "f":
            st["f"] = p or 0
        elif w == "fs":
            st["fs"] = p or 24
        elif w == "cf":
            st["cf"] = p or 0
        elif w in ("highlight", "cb", "chcbpat"):
            st["bg"] = p or 0
        elif w in ("super", "up"):
            st["va"] = "super"
        elif w in ("sub", "dn"):
            st["va"] = "sub"
        elif w == "nosupersub":
            st["va"] = None
        elif w == "v":
            st["hidden"] = p != 0
        elif w in ("ql", "qc", "qr", "qj", "qd"):
            para["align"] = {"ql": "left", "qc": "center", "qr": "right", "qj": "justify", "qd": "justify"}[w]
        elif w in ("rtlpar", "ltrpar"):
            para["rtl"] = w == "rtlpar"
        elif w in ("li", "lin"):
            para["left"] = (p or 0) / 20
        elif w == "fi":
            para["first"] = (p or 0) / 20
        elif w == "sb":
            para["before"] = (p or 0) / 20
        elif w == "sa":
            para["after"] = (p or 0) / 20
        elif w == "outlinelevel":
            if p is not None and p < 9:
                para["heading"] = p + 1
        elif w == "intbl":
            para["intbl"] = True
        elif w == "trowd":
            self.row_cellx = []
        elif w == "cellx":
            self.row_cellx.append(p or 0)
        elif w == "cell":
            if self.runs or not self.cell:
                self._finish_para(st, in_cell=True)
            self.row.append({"blocks": self.cell, "span": 1})
            self.cell = []
        elif w == "row":
            if self.row:
                self.rows.append(self.row)
                if self.widths is None and self.row_cellx:
                    xs = [0] + self.row_cellx
                    self.widths = [max(1, xs[k + 1] - xs[k]) for k in range(len(self.row_cellx))]
            self.row = []
        elif w in ("nestcell",):
            self._text(st, "\t")
        elif w in ("page",):
            if self.runs:
                self._finish_para(st)
            self.next_page_break = True
        elif w == "sect":
            self._finish_para(st)
        elif w in RTF_SYMBOLS:
            self._text(st, RTF_SYMBOLS[w])


_RTF_PAGE = {"paperw": "w", "paperh": "h", "margl": "l", "margr": "r", "margt": "t", "margb": "b"}


def read_rtf(path):
    with open(path, "rb") as f:
        data = f.read()
    items, meta = _RtfReader(data).read()
    page, found = dict(DEFAULT_PAGE), False
    for word, k in _RTF_PAGE.items():
        m = re.search(rb"\\" + word.encode() + rb"(\d+)", data)
        if m:
            page[k] = int(m.group(1)) / 20
            found = True
    if found:
        meta["page"] = page
    return items, meta


# ====================================================================== загрузка в QTextDocument
def load_rich(path, doc: QTextDocument):
    """Заполняет doc содержимым файла. Возвращает meta (font, text_width_pt, readonly)."""
    ext = ext_of(path)
    if ext in (".htm", ".html"):
        with open(path, "rb") as f:
            data = f.read()
        m = re.search(rb'charset=["\']?([\w-]+)', data[:4096], re.I)
        try:
            html = data.decode(m.group(1).decode() if m else "utf-8")
        except (LookupError, UnicodeDecodeError):
            html = decode_text(data)[0]
        undo = doc.isUndoRedoEnabled()
        doc.setUndoRedoEnabled(False)
        doc.setBaseUrl(QUrl.fromLocalFile(os.path.dirname(os.path.abspath(path)) + os.sep))
        doc.setHtml(html)
        doc.setUndoRedoEnabled(undo)
        doc.setModified(False)
        return {}
    reader = {".docx": read_docx, ".odt": read_odt, ".rtf": read_rtf, ".doc": read_doc}[ext]
    items, meta = reader(path)
    build(doc, items, meta)
    if ext == ".doc":
        meta["readonly"] = True
    return meta


# ====================================================================== обход QTextDocument
def _iter_frame(it):
    """Перебор содержимого фрейма/ячейки: ('block', QTextBlock) | ('table', QTextTable) | ('frame', QTextFrame)."""
    while not it.atEnd():
        f = it.currentFrame()
        if f is not None:
            yield ("table", f) if isinstance(f, QTextTable) else ("frame", f)
        else:
            b = it.currentBlock()
            if b.isValid():
                yield "block", b
        it += 1


def _iter_all(frame):
    for kind, obj in _iter_frame(frame.begin()):
        if kind == "frame":
            yield from _iter_all(obj)
        else:
            yield kind, obj


def _fragments(block):
    it = block.begin()
    while not it.atEnd():
        fr = it.fragment()
        if fr.isValid():
            yield fr
        it += 1


def image_bytes(doc: QTextDocument, name):
    """Исходные байты картинки из ресурсов документа (или PNG)."""
    res = doc.resource(QTextDocument.ImageResource, QUrl(name))
    if isinstance(res, (QByteArray, bytes, bytearray)):
        data = bytes(res)
        if not QImage.fromData(data).isNull():
            return data, QImage.fromData(data)
        res = None
    img = None
    if isinstance(res, QImage):
        img = res
    elif res is not None and hasattr(res, "toImage"):
        img = res.toImage()
    if img is None or img.isNull():
        u = QUrl(name)
        local = u.toLocalFile() if u.isLocalFile() else name
        if doc.baseUrl().isLocalFile() and not os.path.isabs(local):
            local = os.path.join(doc.baseUrl().toLocalFile(), local)
        if os.path.exists(local):
            with open(local, "rb") as f:
                data = f.read()
            img = QImage.fromData(data)
            if not img.isNull():
                return data, img
        return None, None
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data()), img


def _fmt_props(fmt: QTextCharFormat):
    p = {}
    if fmt.fontWeight() >= 600:
        p["b"] = True
    if fmt.fontItalic():
        p["i"] = True
    if fmt.fontUnderline() and not fmt.isAnchor():
        p["u"] = True
    if fmt.fontStrikeOut():
        p["s"] = True
    fams = fmt.fontFamilies() if fmt.hasProperty(QTextFormat.FontFamilies) else None
    if fams:
        p["font"] = fams[0] if isinstance(fams, (list, tuple)) else str(fams)
    elif fmt.hasProperty(QTextFormat.FontFamily) and fmt.fontFamily():
        p["font"] = fmt.fontFamily()
    if fmt.fontPointSize() > 0:
        p["size"] = fmt.fontPointSize()
    if fmt.hasProperty(QTextFormat.ForegroundBrush) and fmt.foreground().style() != Qt.NoBrush:
        p["color"] = fmt.foreground().color().name()
    if fmt.hasProperty(QTextFormat.BackgroundBrush) and fmt.background().style() != Qt.NoBrush:
        c = fmt.background().color()
        if c.alpha() > 0:
            p["bg"] = c.name()
    va = fmt.verticalAlignment()
    if va == QTextCharFormat.AlignSuperScript:
        p["va"] = "super"
    elif va == QTextCharFormat.AlignSubScript:
        p["va"] = "sub"
    if fmt.isAnchor() and fmt.anchorHref():
        p["href"] = fmt.anchorHref()
        if p.get("color") == "#0563c1":
            p.pop("color")
    return p


def _align(bf: QTextBlockFormat):
    a = bf.alignment()
    if a & Qt.AlignHCenter:
        return "center"
    if a & Qt.AlignJustify:
        return "justify"
    if a & Qt.AlignRight:
        return "right"
    return None


def _list_kind(style):
    return {QTextListFormat.ListDecimal: "decimal", QTextListFormat.ListLowerAlpha: "lowerLetter",
            QTextListFormat.ListUpperAlpha: "upperLetter", QTextListFormat.ListLowerRoman: "lowerRoman",
            QTextListFormat.ListUpperRoman: "upperRoman"}.get(style, "bullet")


# ====================================================================== DOCX: запись
class _DocxWriter:
    def __init__(self, qdoc: QTextDocument, template=None, page=None):
        from docx import Document
        from docx.shared import Mm, Pt
        from docx.enum.section import WD_ORIENT
        self.qdoc = qdoc
        self.d = Document(template) if template else Document()
        body = self.d.element.body
        for ch in list(body):
            if ch.tag != _w("sectPr"):
                body.remove(ch)
        if not template:
            s = self.d.sections[0]
            s.page_width, s.page_height = Mm(210), Mm(297)
            s.left_margin = s.right_margin = Mm(20)
            s.top_margin = s.bottom_margin = Mm(20)
            normal = self.d.styles["Normal"]
            df = qdoc.defaultFont()
            normal.font.name = df.family()
            normal.font.size = Pt(df.pointSizeF() if df.pointSizeF() > 0 else 11)
            rpr = normal.element.get_or_add_rPr()
            rf = rpr.find(_w("rFonts"))
            if rf is not None:
                rf.set(_w("cs"), df.family())
                rf.set(_w("eastAsia"), df.family())
        if page:
            for s in self.d.sections:
                s.orientation = WD_ORIENT.LANDSCAPE if page["w"] > page["h"] else WD_ORIENT.PORTRAIT
                s.page_width, s.page_height = Pt(page["w"]), Pt(page["h"])
                s.left_margin, s.right_margin = Pt(page["l"]), Pt(page["r"])
                s.top_margin, s.bottom_margin = Pt(page["t"]), Pt(page["b"])
        sec = self.d.sections[-1]
        try:
            self.text_width = int(sec.page_width - sec.left_margin - sec.right_margin)
        except TypeError:
            self.text_width = int(Mm(170))
        self.nums = {}
        self.abstract_ids = {}
        self._numbering = None

    # ------------------------------------------------ нумерация
    def _numbering_el(self):
        if self._numbering is None:
            self._numbering = self.d.part.numbering_part.element
            ids = [int(a.get(_w("abstractNumId"))) for a in self._numbering.findall(_w("abstractNum"))]
            nids = [int(n.get(_w("numId"))) for n in self._numbering.findall(_w("num"))]
            self._next_abs = max(ids + [0]) + 1
            self._next_num = max(nids + [0]) + 1
        return self._numbering

    def _abstract(self, kind):
        if kind in self.abstract_ids:
            return self.abstract_ids[kind]
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls
        num = self._numbering_el()
        aid = self._next_abs
        self._next_abs += 1
        bullets = ["•", "◦", "▪"]
        lv = []
        for i in range(9):
            if kind == "bullet":
                fmt, text = "bullet", bullets[i % 3]
            else:
                fmt, text = kind, f"%{i + 1}."
            lv.append(f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
                      f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/>'
                      f'<w:pPr><w:ind w:left="{720 * (i + 1)}" w:hanging="360"/></w:pPr></w:lvl>')
        el = parse_xml(f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{aid}">'
                       f'<w:multiLevelType w:val="hybridMultilevel"/>{"".join(lv)}</w:abstractNum>')
        first_num = num.find(_w("num"))
        if first_num is not None:
            first_num.addprevious(el)
        else:
            num.append(el)
        self.abstract_ids[kind] = aid
        return aid

    def _num_for(self, qlist):
        key = qlist.objectIndex()
        if key not in self.nums:
            from docx.oxml import parse_xml
            from docx.oxml.ns import nsdecls
            aid = self._abstract(_list_kind(qlist.format().style()))
            nid = self._next_num
            self._next_num += 1
            lvl = max(0, qlist.format().indent() - 1)
            self._numbering_el().append(parse_xml(
                f'<w:num {nsdecls("w")} w:numId="{nid}"><w:abstractNumId w:val="{aid}"/>'
                f'<w:lvlOverride w:ilvl="{lvl}"><w:startOverride w:val="1"/></w:lvlOverride></w:num>'))
            self.nums[key] = nid
        return self.nums[key]

    # ------------------------------------------------ содержимое
    def write(self, path):
        self.container(self.qdoc.rootFrame().begin(), self.d, reuse_first=False)
        self.d.save(path)

    def container(self, it, cont, reuse_first):
        first = [reuse_first]

        def new_par():
            if first[0] and cont.paragraphs:
                first[0] = False
                return cont.paragraphs[0]
            first[0] = False
            return cont.add_paragraph()

        for kind, obj in _iter_frame(it):
            if kind == "block":
                self.block(obj, new_par())
            elif kind == "table":
                self.table(obj, cont)
                first[0] = False
            else:
                self.container(obj.begin(), cont, False)

    def block(self, block, p):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt
        bf = block.blockFormat()
        lvl = bf.headingLevel()
        if lvl:
            try:
                p.style = self.d.styles[f"Heading {lvl}"]
            except KeyError:
                pass
        al = _align(bf)
        if al:
            p.alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT,
                           "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}[al]
        pf = p.paragraph_format
        qlist = block.textList()
        if qlist is not None:
            numpr = p._p.get_or_add_pPr().get_or_add_numPr()
            numpr.get_or_add_ilvl().val = max(0, qlist.format().indent() - 1)
            numpr.get_or_add_numId().val = self._num_for(qlist)
        else:
            left = bf.leftMargin() + bf.indent() * self.qdoc.indentWidth()
            if left:
                pf.left_indent = Pt(left / PX)
            if bf.textIndent():
                pf.first_line_indent = Pt(bf.textIndent() / PX)
        if bf.rightMargin():
            pf.right_indent = Pt(bf.rightMargin() / PX)
        if bf.hasProperty(QTextFormat.BlockTopMargin):
            pf.space_before = Pt(bf.topMargin() / PX)
        if bf.hasProperty(QTextFormat.BlockBottomMargin):
            pf.space_after = Pt(bf.bottomMargin() / PX)
        if bf.lineHeightType() == 1 and bf.lineHeight() and abs(bf.lineHeight() - 100) > 1:
            pf.line_spacing = bf.lineHeight() / 100
        if bf.pageBreakPolicy() & QTextFormat.PageBreak_AlwaysBefore:
            pf.page_break_before = True
        if _is_rtl(bf):
            from docx.oxml import OxmlElement
            ppr = p._p.get_or_add_pPr()
            if ppr.find(_w("bidi")) is None:
                _insert_ordered(ppr, OxmlElement("w:bidi"), (
                    "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents",
                    "suppressOverlap", "jc", "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl",
                    "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"))
        for fr in _fragments(block):
            fmt = fr.charFormat()
            if fmt.isImageFormat():
                self.image(p, fmt.toImageFormat())
                continue
            text = fr.text().replace("\ufffc", "")
            if not text:
                continue
            props = _fmt_props(fmt)
            text = text.replace("\u2028", "\n").replace("\u2029", "\n")
            if props.get("href"):
                self.hyperlink(p, props, text)
            else:
                self.apply_run(p.add_run(text), props)

    def apply_run(self, run, props):
        from docx.shared import Pt, RGBColor
        from docx.oxml import OxmlElement
        if props.get("b"):
            run.bold = True
        if props.get("i"):
            run.italic = True
        if props.get("u"):
            run.underline = True
        if props.get("s"):
            run.font.strike = True
        if props.get("font"):
            run.font.name = props["font"]
            rf = run._r.get_or_add_rPr().find(_w("rFonts"))
            if rf is not None:
                rf.set(_w("cs"), props["font"])
                rf.set(_w("eastAsia"), props["font"])
        if props.get("size"):
            run.font.size = Pt(round(props["size"] * 2) / 2)
        if props.get("color"):
            run.font.color.rgb = RGBColor.from_string(props["color"].lstrip("#").upper())
        if props.get("va") == "super":
            run.font.superscript = True
        elif props.get("va") == "sub":
            run.font.subscript = True
        if props.get("bg"):
            rpr = run._r.get_or_add_rPr()
            shd = OxmlElement("w:shd")
            shd.set(_w("val"), "clear")
            shd.set(_w("color"), "auto")
            shd.set(_w("fill"), props["bg"].lstrip("#").upper())
            _insert_ordered(rpr, shd, ("fitText", "vertAlign", "rtl", "cs", "em", "lang",
                                       "eastAsianLayout", "specVanish", "oMath"))

    def hyperlink(self, p, props, text):
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        from docx.oxml import OxmlElement
        url = props.pop("href")
        props.setdefault("color", "#0563C1")
        props["u"] = True
        run = p.add_run(text)
        self.apply_run(run, props)
        h = OxmlElement("w:hyperlink")
        if url.startswith("#"):
            h.set(_w("anchor"), url[1:])
        else:
            h.set(f"{{{R_NS}}}id", p.part.relate_to(url, RT.HYPERLINK, is_external=True))
        p._p.remove(run._r)
        h.append(run._r)
        p._p.append(h)

    def image(self, p, f: QTextImageFormat):
        from docx.shared import Emu
        data, img = image_bytes(self.qdoc, f.name())
        if not data:
            return
        w = f.width() if f.width() > 0 else img.width()
        h = f.height() if f.height() > 0 else img.height() * (w / max(img.width(), 1))
        emu_w = int(w * 9525)
        if emu_w > self.text_width:
            h, emu_w = h * self.text_width / emu_w, self.text_width
        try:
            p.add_run().add_picture(io.BytesIO(data), width=Emu(emu_w), height=Emu(int(h * 9525)))
        except Exception:
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "PNG")
            p.add_run().add_picture(io.BytesIO(bytes(buf.data())), width=Emu(emu_w), height=Emu(int(h * 9525)))

    def table(self, qt: QTextTable, cont):
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls
        from docx.shared import Emu
        nr, nc = qt.rows(), qt.columns()
        t = cont.add_table(rows=nr, cols=nc)
        tblpr = t._tbl.tblPr
        borders = parse_xml(f'<w:tblBorders {nsdecls("w")}>' + "".join(
            f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
            for s in ("top", "left", "bottom", "right", "insideH", "insideV")) + "</w:tblBorders>")
        _insert_ordered(tblpr, borders, ("shd", "tblLayout", "tblCellMar", "tblLook",
                                         "tblCaption", "tblDescription"))
        cons = qt.format().columnWidthConstraints()
        if len(cons) == nc and all(c.type() == QTextLength.PercentageLength for c in cons):
            widths = [int(self.text_width * c.rawValue() / 100) for c in cons]
        else:
            widths = [self.text_width // nc] * nc
        for ci in range(nc):
            for cell in t.columns[ci].cells:
                cell.width = Emu(widths[ci])
        done = set()
        for r in range(nr):
            for c in range(nc):
                qc = qt.cellAt(r, c)
                key = (qc.row(), qc.column())
                if key in done:
                    continue
                done.add(key)
                rs, cs = qc.rowSpan(), qc.columnSpan()
                cell = t.cell(r, c)
                if rs > 1 or cs > 1:
                    cell = cell.merge(t.cell(min(r + rs, nr) - 1, min(c + cs, nc) - 1))
                bg = qc.format().background()
                if bg.style() != Qt.NoBrush:
                    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" '
                                    f'w:fill="{bg.color().name()[1:].upper()}"/>')
                    _insert_ordered(cell._tc.get_or_add_tcPr(), shd,
                                    ("noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark"))
                self.container(qc.begin(), cell, reuse_first=True)


def _insert_ordered(parent, el, successors):
    for s in successors:
        found = parent.find(_w(s))
        if found is not None:
            found.addprevious(el)
            return
    parent.append(el)


def write_docx(qdoc, path, template=None, page=None):
    """page — размер листа и поля; None — как в шаблоне (или A4, поля 2 см, если шаблона нет)."""
    if template and (ext_of(template) != ".docx" or not os.path.exists(template)):
        template = None
    _atomic(path, lambda tmp: _DocxWriter(qdoc, template, page).write(tmp))


# ====================================================================== RTF: запись
def _rtf_esc(s):
    out = []
    for ch in s:
        o = ord(ch)
        if ch in "\\{}":
            out.append("\\" + ch)
        elif ch == "\t":
            out.append("\\tab ")
        elif ch in "\u2028\n":
            out.append("\\line ")
        elif ch == "\u00a0":
            out.append("\\~")
        elif ch == "\ufffc":
            continue
        elif 32 <= o < 128:
            out.append(ch)
        elif o < 32:
            continue
        else:
            for unit in struct.unpack(f"<{len(ch.encode('utf-16-le')) // 2}H", ch.encode("utf-16-le")):
                out.append(f"\\u{unit - 65536 if unit > 32767 else unit}?")
    return "".join(out)


class _RtfWriter:
    def __init__(self, qdoc, page=None):
        self.qdoc = qdoc
        self.page = page or DEFAULT_PAGE
        df = qdoc.defaultFont()
        self.fonts = [df.family()]
        self.colors = []
        self.def_size = df.pointSizeF() if df.pointSizeF() > 0 else 11

    def font(self, name):
        if name not in self.fonts:
            self.fonts.append(name)
        return self.fonts.index(name)

    def color(self, hexc):
        if hexc not in self.colors:
            self.colors.append(hexc)
        return self.colors.index(hexc) + 1

    def write(self, path):
        body = []
        self.frame(self.qdoc.rootFrame().begin(), body, False)
        fonttbl = "".join(f"{{\\f{i}\\fnil\\fcharset204 {_rtf_esc(n)};}}" for i, n in enumerate(self.fonts))
        colortbl = ";" + "".join("\\red%d\\green%d\\blue%d;" % (int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16))
                                 for c in self.colors)
        pg = self.page
        layout = "".join(f"\\{word}{round(pg[k] * 20)}" for word, k in _RTF_PAGE.items())
        if pg["w"] > pg["h"]:
            layout += "\\landscape"
        rtf = ("{\\rtf1\\ansi\\ansicpg1251\\deff0\\uc1\n{\\fonttbl" + fonttbl + "}\n{\\colortbl" + colortbl +
               "}\n" + layout + "\n"
               f"\\f0\\fs{int(self.def_size * 2)}\n" + "".join(body) + "}")
        _atomic_bytes(path, rtf.encode("ascii", errors="replace"))

    def frame(self, it, out, intbl):
        items = list(_iter_frame(it))
        for k, (kind, obj) in enumerate(items):
            if kind == "block":
                out.append(self.block(obj, intbl, last_in_cell=intbl and k == len(items) - 1))
            elif kind == "table":
                self.table(obj, out)
            else:
                self.frame(obj.begin(), out, intbl)

    def block(self, block, intbl, last_in_cell=False):
        bf = block.blockFormat()
        s = ["\\pard\\plain"]
        if intbl:
            s.append("\\intbl")
        al = _align(bf)
        if al:
            s.append({"center": "\\qc", "right": "\\qr", "justify": "\\qj"}[al])
        if _is_rtl(bf):
            s.append("\\rtlpar")
        qlist = block.textList()
        prefix = ""
        if qlist is not None:
            ind = qlist.format().indent()
            s.append(f"\\li{360 * ind + 360}\\fi-360")
            marker = "•" if qlist.format().style() in BULLET_STYLES else (qlist.itemText(block) or "•")
            prefix = _rtf_esc(marker) + "\\tab "
        else:
            left = bf.leftMargin() + bf.indent() * self.qdoc.indentWidth()
            if left:
                s.append(f"\\li{int(left / PX * 20)}")
            if bf.textIndent():
                s.append(f"\\fi{int(bf.textIndent() / PX * 20)}")
        if bf.topMargin():
            s.append(f"\\sb{int(bf.topMargin() / PX * 20)}")
        if bf.bottomMargin():
            s.append(f"\\sa{int(bf.bottomMargin() / PX * 20)}")
        if bf.headingLevel():
            s.append(f"\\outlinelevel{bf.headingLevel() - 1}")
        if bf.pageBreakPolicy() & QTextFormat.PageBreak_AlwaysBefore:
            s.append("\\pagebb")
        s.append(f"\\fs{int(self.def_size * 2)} ")
        s.append(prefix)
        for fr in _fragments(block):
            fmt = fr.charFormat()
            if fmt.isImageFormat():
                s.append(self.image(fmt.toImageFormat()))
                continue
            text = fr.text()
            if not text:
                continue
            p = _fmt_props(fmt)
            codes = []
            if p.get("b"):
                codes.append("\\b")
            if p.get("i"):
                codes.append("\\i")
            if p.get("u") or p.get("href"):
                codes.append("\\ul")
            if p.get("s"):
                codes.append("\\strike")
            if p.get("font"):
                codes.append(f"\\f{self.font(p['font'])}")
            if p.get("size"):
                codes.append(f"\\fs{int(round(p['size'] * 2))}")
            if p.get("color") or p.get("href"):
                codes.append(f"\\cf{self.color(p.get('color') or '#0563c1')}")
            if p.get("bg"):
                ci = self.color(p["bg"])
                codes.append(f"\\highlight{ci}\\chcbpat{ci}")
            if p.get("va") == "super":
                codes.append("\\super")
            elif p.get("va") == "sub":
                codes.append("\\sub")
            run = "{" + ("".join(codes) + " " if codes else "") + _rtf_esc(text) + "}"
            if p.get("href"):
                href = p["href"].replace("\\", "\\\\").replace('"', "")
                run = "{\\field{\\*\\fldinst HYPERLINK \"" + _rtf_esc(href) + "\"}{\\fldrslt " + run + "}}"
            s.append(run)
        s.append("\\cell\n" if last_in_cell else "\\par\n")
        return "".join(s)

    def image(self, f):
        data, img = image_bytes(self.qdoc, f.name())
        if not data:
            return ""
        fmt = "jpegblip" if data[:3] == b"\xff\xd8\xff" else "pngblip"
        if fmt == "pngblip" and data[:8] != b"\x89PNG\r\n\x1a\n":
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "PNG")
            data = bytes(buf.data())
        w = f.width() if f.width() > 0 else img.width()
        h = f.height() if f.height() > 0 else img.height()
        hx = data.hex()
        lines = "\n".join(hx[i:i + 128] for i in range(0, len(hx), 128))
        return (f"{{\\pict\\{fmt}\\picw{img.width()}\\pich{img.height()}"
                f"\\picwgoal{int(w / PX * 20)}\\pichgoal{int(h / PX * 20)}\n{lines}}}")

    def table(self, qt, out):
        nr, nc = qt.rows(), qt.columns()
        total = 9638  # ширина текста A4 при полях 2 см, твипы
        cons = qt.format().columnWidthConstraints()
        if len(cons) == nc and all(c.type() == QTextLength.PercentageLength for c in cons):
            widths = [int(total * c.rawValue() / 100) for c in cons]
        else:
            widths = [total // nc] * nc
        for r in range(nr):
            row = ["\\trowd\\trgaph108\\trleft0"]
            cells = []
            x = 0
            c = 0
            while c < nc:
                qc = qt.cellAt(r, c)
                cs = qc.columnSpan()
                x += sum(widths[c:c + cs])
                merge = ""
                if qc.rowSpan() > 1:
                    merge = "\\clvmgf" if qc.row() == r else "\\clvmrg"
                bg = qc.format().background()
                shade = f"\\clcbpat{self.color(bg.color().name())}" if bg.style() != Qt.NoBrush else ""
                row.append(merge + shade + "".join(f"\\clbrdr{s}\\brdrs\\brdrw10" for s in "tlbr") + f"\\cellx{x}")
                if qc.row() == r:
                    sub = []
                    self.frame(qc.begin(), sub, True)
                    cells.append("".join(sub) or "\\pard\\intbl\\cell\n")
                else:
                    cells.append("\\pard\\intbl\\cell\n")
                c += cs
            out.append("".join(row) + "\n" + "".join(cells) + "\\row\n")


def write_rtf(qdoc, path, page=None):
    _RtfWriter(qdoc, page).write(path)


# ====================================================================== HTML / ODT / общая запись
def write_html(qdoc, path):
    html = qdoc.toHtml()
    html = html.replace("<head>", '<head><meta charset="utf-8">', 1)

    def embed(m):
        data, _ = image_bytes(qdoc, m.group(2))
        if not data:
            return m.group(0)
        mime = "image/jpeg" if data[:3] == b"\xff\xd8\xff" else ("image/gif" if data[:3] == b"GIF" else "image/png")
        return f'{m.group(1)}="data:{mime};base64,{base64.b64encode(data).decode()}"'

    html = re.sub(r'(<img[^>]*?src)="(image-[0-9a-f]+)"', embed, html)
    _atomic_bytes(path, html.encode("utf-8"))


def _xml(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


class _OdtWriter:
    """Собственная запись ODT (встроенный писатель Qt теряет содержимое таблиц)."""

    def __init__(self, qdoc, page=None):
        self.qdoc = qdoc
        self.page = page or DEFAULT_PAGE
        self.auto = {}      # xml свойств -> имя стиля
        self.styles_xml = []
        self.pictures = {}  # имя файла -> байты
        self.n = 0

    def _style(self, family, props_xml, prefix, parent=None):
        key = (family, props_xml, parent)
        if key not in self.auto:
            self.n += 1
            name = f"{prefix}{self.n}"
            self.auto[key] = name
            par = f' style:parent-style-name="{parent}"' if parent else ""
            self.styles_xml.append(f'<style:style style:name="{name}" style:family="{family}"{par}>{props_xml}</style:style>')
        return self.auto[key]

    @staticmethod
    def _text_props(p):
        a = []
        if p.get("b"):
            a.append('fo:font-weight="bold" style:font-weight-asian="bold" style:font-weight-complex="bold"')
        if p.get("i"):
            a.append('fo:font-style="italic" style:font-style-asian="italic" style:font-style-complex="italic"')
        if p.get("u") or p.get("href"):
            a.append('style:text-underline-style="solid" style:text-underline-width="auto" '
                     'style:text-underline-color="font-color"')
        if p.get("s"):
            a.append('style:text-line-through-style="solid"')
        if p.get("font"):
            a.append(f'style:font-name="{_xml(p["font"])}" fo:font-family="{_xml(p["font"])}"')
        if p.get("size"):
            a.append(f'fo:font-size="{p["size"]:g}pt" style:font-size-asian="{p["size"]:g}pt" '
                     f'style:font-size-complex="{p["size"]:g}pt"')
        if p.get("color"):
            a.append(f'fo:color="{p["color"]}"')
        if p.get("bg"):
            a.append(f'fo:background-color="{p["bg"]}"')
        if p.get("va"):
            a.append(f'style:text-position="{"super" if p["va"] == "super" else "sub"} 58%"')
        return f'<style:text-properties {" ".join(a)}/>' if a else ""

    def write(self, path):
        df = self.qdoc.defaultFont()
        size = df.pointSizeF() if df.pointSizeF() > 0 else 11
        body = []
        self.frame(self.qdoc.rootFrame().begin(), body)
        content = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<office:document-content ' + " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items()) +
            ' office:version="1.2"><office:automatic-styles>' + "".join(self.styles_xml) +
            '<text:list-style style:name="LB">' + "".join(
                f'<text:list-level-style-bullet text:level="{i}" text:bullet-char="{"•◦▪"[(i - 1) % 3]}">'
                f'<style:list-level-properties text:list-level-position-and-space-mode="label-alignment">'
                f'<style:list-level-label-alignment text:label-followed-by="listtab" '
                f'fo:text-indent="-0.635cm" fo:margin-left="{1.27 * i:.2f}cm"/></style:list-level-properties>'
                f'</text:list-level-style-bullet>' for i in range(1, 10)) + '</text:list-style>' +
            "".join(
                f'<text:list-style style:name="LN{fmt}">' + "".join(
                    f'<text:list-level-style-number text:level="{i}" style:num-suffix="." style:num-format="{fmt}">'
                    f'<style:list-level-properties text:list-level-position-and-space-mode="label-alignment">'
                    f'<style:list-level-label-alignment text:label-followed-by="listtab" '
                    f'fo:text-indent="-0.635cm" fo:margin-left="{1.27 * i:.2f}cm"/></style:list-level-properties>'
                    f'</text:list-level-style-number>' for i in range(1, 10)) + '</text:list-style>'
                for fmt in ("1", "a", "A", "i", "I")) +
            '</office:automatic-styles><office:body><office:text>' + "".join(body) +
            '</office:text></office:body></office:document-content>')
        fam = _xml(df.family())
        pg = self.page
        styles = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<office:document-styles ' + " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items()) +
            ' office:version="1.2"><office:font-face-decls/><office:styles>'
            f'<style:default-style style:family="paragraph"><style:text-properties style:font-name="{fam}" '
            f'fo:font-family="{fam}" fo:font-size="{size:g}pt" fo:language="ru" fo:country="RU"/></style:default-style>'
            '<style:style style:name="Standard" style:family="paragraph" style:class="text"/>' +
            "".join(f'<style:style style:name="Heading_20_{i}" style:display-name="Heading {i}" '
                    f'style:family="paragraph" style:parent-style-name="Standard" style:default-outline-level="{i}">'
                    f'<style:paragraph-properties fo:margin-top="12pt" fo:margin-bottom="6pt"/>'
                    f'<style:text-properties fo:font-weight="bold" fo:font-size="{HEADING_SIZES.get(i, 12)}pt"/>'
                    f'</style:style>' for i in range(1, 7)) +
            '</office:styles><office:automatic-styles><style:page-layout style:name="pm1">'
            f'<style:page-layout-properties fo:page-width="{pg["w"]:.2f}pt" fo:page-height="{pg["h"]:.2f}pt" '
            f'fo:margin-top="{pg["t"]:.2f}pt" fo:margin-bottom="{pg["b"]:.2f}pt" '
            f'fo:margin-left="{pg["l"]:.2f}pt" fo:margin-right="{pg["r"]:.2f}pt" '
            f'style:print-orientation="{"landscape" if pg["w"] > pg["h"] else "portrait"}"/></style:page-layout>'
            '</office:automatic-styles><office:master-styles><style:master-page style:name="Standard" '
            'style:page-layout-name="pm1"/></office:master-styles></office:document-styles>')
        manifest = ('<?xml version="1.0" encoding="UTF-8"?>\n<manifest:manifest '
                    'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
                    '<manifest:file-entry manifest:full-path="/" manifest:version="1.2" '
                    'manifest:media-type="application/vnd.oasis.opendocument.text"/>'
                    '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                    '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>' +
                    "".join(f'<manifest:file-entry manifest:full-path="Pictures/{n}" manifest:media-type='
                            f'"{"image/jpeg" if n.endswith(".jpg") else "image/png"}"/>' for n in self.pictures) +
                    '</manifest:manifest>')

        def w(tmp):
            with zipfile.ZipFile(tmp, "w") as z:
                z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text",
                           compress_type=zipfile.ZIP_STORED)
                z.writestr("content.xml", content, compress_type=zipfile.ZIP_DEFLATED)
                z.writestr("styles.xml", styles, compress_type=zipfile.ZIP_DEFLATED)
                z.writestr("META-INF/manifest.xml", manifest, compress_type=zipfile.ZIP_DEFLATED)
                for n, data in self.pictures.items():
                    z.writestr("Pictures/" + n, data)
        _atomic(path, w)

    def frame(self, it, out):
        open_lists = []  # [(QTextList.objectIndex, xml-открытие)]
        for kind, obj in _iter_frame(it):
            if kind == "block":
                ql = obj.textList()
                if ql is None:
                    out.append("</text:list-item></text:list>" * len(open_lists))
                    open_lists = []
                    out.append(self.block(obj))
                    continue
                level = max(1, ql.format().indent())
                while len(open_lists) > level or (open_lists and len(open_lists) == level
                                                  and open_lists[-1] != ql.objectIndex()):
                    out.append("</text:list-item></text:list>")
                    open_lists.pop()
                if len(open_lists) == level:
                    out.append("</text:list-item><text:list-item>")
                while len(open_lists) < level:
                    st = ql.format().style()
                    name = "LB" if st in BULLET_STYLES else "LN" + {
                        QTextListFormat.ListLowerAlpha: "a", QTextListFormat.ListUpperAlpha: "A",
                        QTextListFormat.ListLowerRoman: "i", QTextListFormat.ListUpperRoman: "I"}.get(st, "1")
                    out.append(f'<text:list text:style-name="{name}"><text:list-item>')
                    open_lists.append(ql.objectIndex() if len(open_lists) == level - 1 else None)
                out.append(self.block(obj))
            else:
                out.append("</text:list-item></text:list>" * len(open_lists))
                open_lists = []
                if kind == "table":
                    out.append(self.table(obj))
                else:
                    self.frame(obj.begin(), out)
        out.append("</text:list-item></text:list>" * len(open_lists))

    def block(self, block):
        bf = block.blockFormat()
        a = []
        al = _align(bf)
        if al:
            a.append(f'fo:text-align="{ {"center": "center", "right": "end", "justify": "justify"}[al]}"')
        if _is_rtl(bf):
            a.append('style:writing-mode="rl-tb"')
        if block.textList() is None:
            left = bf.leftMargin() + bf.indent() * self.qdoc.indentWidth()
            if left:
                a.append(f'fo:margin-left="{left / PX:.1f}pt"')
            if bf.textIndent():
                a.append(f'fo:text-indent="{bf.textIndent() / PX:.1f}pt"')
        if bf.rightMargin():
            a.append(f'fo:margin-right="{bf.rightMargin() / PX:.1f}pt"')
        if bf.topMargin():
            a.append(f'fo:margin-top="{bf.topMargin() / PX:.1f}pt"')
        if bf.bottomMargin():
            a.append(f'fo:margin-bottom="{bf.bottomMargin() / PX:.1f}pt"')
        if bf.lineHeightType() == 1 and bf.lineHeight() and abs(bf.lineHeight() - 100) > 1:
            a.append(f'fo:line-height="{bf.lineHeight():g}%"')
        if bf.pageBreakPolicy() & QTextFormat.PageBreak_AlwaysBefore:
            a.append('fo:break-before="page"')
        level = bf.headingLevel()
        parent = f"Heading_20_{level}" if level else "Standard"
        props = f'<style:paragraph-properties {" ".join(a)}/>' if a else ""
        sname = self._style("paragraph", props, "P", parent) if props else parent
        inner = []
        for fr in _fragments(block):
            fmt = fr.charFormat()
            if fmt.isImageFormat():
                inner.append(self.image(fmt.toImageFormat()))
                continue
            text = fr.text().replace("￼", "")
            if not text:
                continue
            p = _fmt_props(fmt)
            t = self._text(text)
            tp = self._text_props(p)
            if tp:
                t = f'<text:span text:style-name="{self._style("text", tp, "T")}">{t}</text:span>'
            if p.get("href"):
                t = f'<text:a xlink:type="simple" xlink:href="{_xml(p["href"])}">{t}</text:a>'
            inner.append(t)
        tag = "text:h" if level else "text:p"
        lvl = f' text:outline-level="{level}"' if level else ""
        return f'<{tag} text:style-name="{sname}"{lvl}>{"".join(inner)}</{tag}>'

    @staticmethod
    def _text(s):
        out = []
        for part in re.split(r"(\t| |\n| {2,})", s):
            if part == "\t":
                out.append("<text:tab/>")
            elif part in (" ", "\n"):
                out.append("<text:line-break/>")
            elif part.startswith("  "):
                out.append(f' <text:s text:c="{len(part) - 1}"/>')
            else:
                out.append(_xml(part))
        return "".join(out)

    def image(self, f):
        data, img = image_bytes(self.qdoc, f.name())
        if not data:
            return ""
        jpg = data[:3] == b"\xff\xd8\xff"
        if not jpg and data[:8] != b"\x89PNG\r\n\x1a\n":
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "PNG")
            data = bytes(buf.data())
        name = f"{uuid.uuid4().hex[:16]}.{'jpg' if jpg else 'png'}"
        self.pictures[name] = data
        w = f.width() if f.width() > 0 else img.width()
        h = f.height() if f.height() > 0 else img.height()
        return (f'<draw:frame text:anchor-type="as-char" svg:width="{w / PX:.2f}pt" svg:height="{h / PX:.2f}pt">'
                f'<draw:image xlink:href="Pictures/{name}" xlink:type="simple" xlink:show="embed" '
                f'xlink:actuate="onLoad"/></draw:frame>')

    def table(self, qt):
        nr, nc = qt.rows(), qt.columns()
        self.n += 1
        tname = f"Tbl{self.n}"
        self.styles_xml.append(f'<style:style style:name="{tname}" style:family="table">'
                               f'<style:table-properties style:width="17cm" table:align="margins"/></style:style>')
        cons = qt.format().columnWidthConstraints()
        cols = []
        for c in range(nc):
            pct = cons[c].rawValue() if len(cons) == nc and cons[c].type() == QTextLength.PercentageLength else 100 / nc
            cs = self._style("table-column", f'<style:table-column-properties style:column-width="{17 * pct / 100:.2f}cm"/>',
                             "Col")
            cols.append(f'<table:table-column table:style-name="{cs}"/>')
        rows = []
        for r in range(nr):
            cells = []
            for c in range(nc):
                qc = qt.cellAt(r, c)
                if qc.row() != r or qc.column() != c:
                    cells.append("<table:covered-table-cell/>")
                    continue
                bg = qc.format().background()
                bgx = f' fo:background-color="{bg.color().name()}"' if bg.style() != Qt.NoBrush else ""
                cst = self._style("table-cell", f'<style:table-cell-properties fo:padding="0.1cm" '
                                                f'fo:border="0.5pt solid #000000"{bgx}/>', "Cell")
                span = ""
                if qc.columnSpan() > 1:
                    span += f' table:number-columns-spanned="{qc.columnSpan()}"'
                if qc.rowSpan() > 1:
                    span += f' table:number-rows-spanned="{qc.rowSpan()}"'
                sub = []
                self.frame(qc.begin(), sub)
                cells.append(f'<table:table-cell table:style-name="{cst}" office:value-type="string"{span}>'
                             f'{"".join(sub) or "<text:p/>"}</table:table-cell>')
            rows.append("<table:table-row>" + "".join(cells) + "</table:table-row>")
        return f'<table:table table:name="{tname}" table:style-name="{tname}">{"".join(cols)}{"".join(rows)}</table:table>'


def write_odt(qdoc, path, page=None):
    _OdtWriter(qdoc, page).write(path)


def save_rich(qdoc: QTextDocument, path, template=None, page=None):
    ext = ext_of(path)
    if ext == ".docx":
        write_docx(qdoc, path, template, page)
    elif ext == ".odt":
        write_odt(qdoc, path, page)
    elif ext == ".rtf":
        write_rtf(qdoc, path, page)
    elif ext in (".htm", ".html"):
        write_html(qdoc, path)
    elif ext == ".doc":
        raise ValueError(_t("Сохранение в старый формат DOC не поддерживается — сохраните как DOCX."))
    else:
        write_text(path, qdoc.toPlainText().replace("\u2028", "\n").replace("\u00a0", " "), "utf-8", "\r\n")


def set_printer_page(printer, page=None, margins_only=False):
    """Размер бумаги, ориентация и поля принтера — по листу документа."""
    from PySide6.QtGui import QPageSize, QPageLayout
    from PySide6.QtCore import QMarginsF, QSizeF
    pg = page or DEFAULT_PAGE
    w, h = pg["w"], pg["h"]
    margins = QMarginsF(pg["l"], pg["t"], pg["r"], pg["b"])
    if margins_only:
        printer.setPageMargins(margins, QPageLayout.Point)
        return
    size = QPageSize(QSizeF(min(w, h), max(w, h)), QPageSize.Point, "", QPageSize.FuzzyMatch)
    orient = QPageLayout.Landscape if w > h else QPageLayout.Portrait
    if not printer.setPageLayout(QPageLayout(size, orient, margins, QPageLayout.Point)):
        # поля меньше допустимых для принтера — бумага и ориентация всё равно ставятся
        printer.setPageSize(size)
        printer.setPageOrientation(orient)
        printer.setPageMargins(margins, QPageLayout.Point)


def print_qdoc(qdoc: QTextDocument, printer, resources_from=None):
    """Печать документа с полями и размером бумаги, уже заданными в printer."""
    src = resources_from or qdoc
    doc = qdoc.clone()
    for name in _image_names(qdoc):  # clone() не копирует ресурсы
        res = src.resource(QTextDocument.ImageResource, QUrl(name))
        if res is not None:
            doc.addResource(QTextDocument.ImageResource, QUrl(name), res)
    # заданный размер страницы отключает автоматические номера страниц Qt
    doc.setPageSize(printer.pageLayout().paintRectPoints().size().toSizeF() * PX)
    fmt = doc.rootFrame().frameFormat()  # поля листа задаёт принтер
    fmt.setMargin(0)
    doc.rootFrame().setFrameFormat(fmt)
    doc.print_(printer)


def export_pdf(qdoc: QTextDocument, path, page=None):
    from PySide6.QtPrintSupport import QPrinter
    printer = QPrinter(QPrinter.HighResolution)
    printer.setOutputFormat(QPrinter.PdfFormat)
    set_printer_page(printer, page)
    printer.setOutputFileName(path)
    print_qdoc(qdoc, printer)


def _image_names(qdoc):
    names = set()
    b = qdoc.begin()
    while b.isValid():
        for fr in _fragments(b):
            if fr.charFormat().isImageFormat():
                names.add(fr.charFormat().toImageFormat().name())
        b = b.next()
    return names


# ====================================================================== PDF -> модель (для экспорта в Word)
def items_from_pdf(doc):
    items = []
    for pi in range(len(doc)):
        page = doc.load_page(pi)
        d = page.get_text("dict", flags=0)
        first_on_page = True
        for b in d.get("blocks", []):
            blk = {"type": "p", "runs": []}
            if b.get("type") == 1:
                data = b.get("image")
                if data:
                    x0, y0, x1, y1 = b["bbox"]
                    blk["runs"].append(("\ufffc", {"image": data, "w": (x1 - x0) * PX, "h": (y1 - y0) * PX}))
            else:
                for li, line in enumerate(b.get("lines", [])):
                    if li and blk["runs"]:
                        prev = blk["runs"][-1][0]
                        if prev.endswith("-") and not prev.endswith(" -"):
                            blk["runs"][-1] = (prev[:-1], blk["runs"][-1][1])
                        elif not prev.endswith(" "):
                            blk["runs"].append((" ", blk["runs"][-1][1]))
                    for sp in line.get("spans", []):
                        text = unicodedata.normalize("NFC", sp.get("text", ""))
                        if not text:
                            continue
                        font = re.sub(r"^[A-Z]{6}\+", "", sp.get("font", ""))
                        font = re.sub(r"[-,](Bold|Italic|BoldItalic|Regular|Oblique|BoldOblique)\w*$|MT$|PS$", "", font)
                        p = {"size": round(sp.get("size", 11) * 2) / 2}
                        fl = sp.get("flags", 0)
                        if fl & 16 or "Bold" in sp.get("font", ""):
                            p["b"] = True
                        if fl & 2 or "Italic" in sp.get("font", "") or "Oblique" in sp.get("font", ""):
                            p["i"] = True
                        if font:
                            p["font"] = font
                        col = sp.get("color", 0)
                        if col:
                            p["color"] = "#%06x" % col
                        if blk["runs"] and blk["runs"][-1][1] == p:
                            blk["runs"][-1] = (blk["runs"][-1][0] + text, p)
                        else:
                            blk["runs"].append((text, p))
            if not blk["runs"]:
                continue
            blk["after"] = 6
            if first_on_page and pi > 0:
                blk["page_break"] = True
            first_on_page = False
            items.append(blk)
    return items
