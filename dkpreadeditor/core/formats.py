# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реестр форматов и распознавание файлов (ТЗ §6, DKP-DEV-001.03).

Формат описывается ``FormatInfo``: расширения, MIME, категория, сигнатура (функция-распознаватель)
и состояние каждой из 9 возможностей ТЗ §6. Возможность не заявляется, если реализовано только
распознавание.

Порядок распознавания ``detect(path)``:
1. **Двоичные сигнатуры** — PDF, ZIP-контейнеры (DOCX, ODT, EPUB, XPS, FBZ, CBZ), OLE (DOC),
   изображения, MOBI. Они важнее расширения: PDF с расширением ``.txt`` — это PDF.
2. **Расширение**, включая составные (``.fb2.zip``).
3. **Текстовые сигнатуры** — RTF, HTML, FB2, SVG, LaTeX — только если расширение неизвестно.
   Так файл ``.txt`` с HTML внутри остаётся текстом, как в 1.4.
4. **Содержимое**: похоже на текст → ``text``.

Новый формат подключается через ``REGISTRY.register(FormatInfo(...))`` без изменения ядра.
Документ ``docs/FORMAT_REGISTRY.md`` генерируется из реестра (``python tools/gen_docs.py``).
"""
from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass, field
from typing import Callable

CAPABILITIES = ("detect", "read", "preview", "edit", "create", "convert", "export", "execute", "lossless")
CAPABILITY_TITLES = {
    "detect": "Распознавание", "read": "Чтение", "preview": "Просмотр", "edit": "Редактирование",
    "create": "Создание", "convert": "Конвертация", "export": "Экспорт", "execute": "Исполнение",
    "lossless": "Без потерь",
}
STATUSES = ("tested", "implemented", "partial", "none")
STATUS_MARK = {"tested": "✅", "implemented": "☑️", "partial": "◐", "none": "—"}
HEAD_SIZE = 65536


@dataclass(frozen=True)
class Cap:
    status: str = "none"
    note: str = ""

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"Недопустимое состояние возможности: {self.status}")


class Probe:
    """Ленивая информация о файле для распознавателей (читает не больше HEAD_SIZE байт и оглавление ZIP)."""

    def __init__(self, path: str):
        self.path = path
        with open(path, "rb") as f:
            self.head = f.read(HEAD_SIZE)
        self._zip = None
        self._text = None

    @property
    def is_zip(self) -> bool:
        return self.head[:4] == b"PK\x03\x04"

    @property
    def zip_names(self) -> list[str]:
        if self._zip is None:
            self._zip = []
            if self.is_zip:
                try:
                    with zipfile.ZipFile(self.path) as z:
                        self._zip = z.namelist()
                        self._mimetype = z.read("mimetype").decode("ascii", "replace").strip() \
                            if "mimetype" in self._zip else ""
                except (zipfile.BadZipFile, OSError, KeyError):
                    self._zip = []
        return self._zip

    @property
    def zip_mimetype(self) -> str:
        return getattr(self, "_mimetype", "") if self.zip_names else ""

    @property
    def text(self) -> str:
        if self._text is None:
            h = self.head
            for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
                if h.startswith(bom):
                    self._text = h[len(bom):].decode(enc, "replace")
                    break
            else:
                self._text = h.decode("utf-8", "replace") if looks_like_text(h) else ""
        return self._text

    @property
    def xml_root(self) -> str:
        t = self.text
        if not t:
            return ""
        t = re.sub(r"<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>", "", t[:8192], flags=re.S | re.I)
        m = re.search(r"<([A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)", t)
        return m.group(2) if m else ""


def looks_like_text(head: bytes) -> bool:
    """Та же эвристика, что ``officeio.looks_like_text`` (без зависимости от Qt)."""
    if head.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return True
    if b"\x00" in head:
        return False
    bad = sum(1 for b in head if b < 9 or 13 < b < 32)
    return bad <= len(head) // 200


@dataclass(frozen=True)
class FormatInfo:
    id: str
    name: str
    category: str
    extensions: tuple = ()
    mime: str = ""
    caps: dict = field(default_factory=dict)
    sniff: Callable[[Probe], bool] | None = None
    textual: bool = False      # текстовая сигнатура — только при неизвестном расширении
    priority: int = 0          # порядок проверки сигнатур (больше — раньше)
    notes: str = ""

    def __post_init__(self):
        if not re.match(r"^[a-z][a-z0-9_]*$", self.id):
            raise ValueError(f"Недопустимый id формата: {self.id}")
        exts = tuple(e.lower() for e in self.extensions)
        if any(not e.startswith(".") for e in exts):
            raise ValueError(f"{self.id}: расширения должны начинаться с точки")
        object.__setattr__(self, "extensions", exts)
        caps = {k: (v if isinstance(v, Cap) else Cap(*v) if isinstance(v, tuple) else Cap(v))
                for k, v in self.caps.items()}
        unknown = set(caps) - set(CAPABILITIES)
        if unknown:
            raise ValueError(f"{self.id}: неизвестные возможности {sorted(unknown)}")
        object.__setattr__(self, "caps", {c: caps.get(c, Cap()) for c in CAPABILITIES})

    def can(self, capability: str) -> bool:
        return self.caps[capability].status != "none"


@dataclass(frozen=True)
class Detection:
    format: FormatInfo
    method: str            # signature | extension | content
    extension_mismatch: bool = False


def ext_of(path: str) -> str:
    p = (path or "").lower()
    if p.endswith(".fb2.zip"):
        return ".fb2.zip"
    return os.path.splitext(p)[1]


class FormatRegistry:
    def __init__(self):
        self._formats: dict[str, FormatInfo] = {}

    def register(self, fmt: FormatInfo) -> FormatInfo:
        if fmt.id in self._formats:
            raise ValueError(f"Формат {fmt.id} уже зарегистрирован")
        for e in fmt.extensions:
            other = self.by_extension(e)
            if other is not None:
                raise ValueError(f"Расширение {e} уже принадлежит формату {other.id}")
        self._formats[fmt.id] = fmt
        return fmt

    def get(self, id: str) -> FormatInfo | None:
        return self._formats.get(id)

    def all(self) -> list[FormatInfo]:
        return list(self._formats.values())

    def by_extension(self, ext: str) -> FormatInfo | None:
        ext = ext.lower()
        return next((f for f in self._formats.values() if ext in f.extensions), None)

    def for_path(self, path: str) -> FormatInfo | None:
        """Только по расширению (без чтения файла)."""
        return self.by_extension(ext_of(path)) or self.by_extension(os.path.splitext(path.lower())[1])

    def _sniffers(self, textual: bool) -> list[FormatInfo]:
        fs = [f for f in self._formats.values() if f.sniff and f.textual == textual]
        return sorted(fs, key=lambda f: -f.priority)

    @staticmethod
    def _try(fmt, probe) -> bool:
        try:
            return bool(fmt.sniff(probe))
        except Exception:
            return False

    def detect(self, path: str) -> Detection | None:
        try:
            probe = Probe(path)
        except OSError:
            return None
        by_ext = self.for_path(path)
        for fmt in self._sniffers(textual=False):
            if self._try(fmt, probe):
                return Detection(fmt, "signature", by_ext is not None and by_ext.id != fmt.id)
        if by_ext is not None:
            return Detection(by_ext, "extension")
        for fmt in self._sniffers(textual=True):
            if self._try(fmt, probe):
                return Detection(fmt, "signature")
        if looks_like_text(probe.head):
            text = self.get("text")
            if text is not None:
                return Detection(text, "content")
        return None

    # ---------------------------------------------------------- документация
    def render_markdown(self) -> str:
        out = ["<!-- Сгенерировано из dkpreadeditor/core/formats.py командой `python tools/gen_docs.py`. "
               "Не редактировать вручную. -->", "",
               "# Реестр форматов (фактическое состояние)", "",
               "Возможности по ТЗ §6. Обозначения: ✅ реализовано и покрыто автотестом · ☑️ реализовано, "
               "проверяется вручную · ◐ частично · — нет. Распознавание: сигнатура → расширение → содержимое "
               "(см. `dkpreadeditor/core/formats.py`). Формат с одним лишь распознаванием не считается "
               "поддерживаемым.", "",
               "| Формат | Категория | Расширения | " + " | ".join(CAPABILITY_TITLES[c] for c in CAPABILITIES)
               + " |", "|" + "---|" * (3 + len(CAPABILITIES))]
        for f in self._formats.values():
            cells = [STATUS_MARK[f.caps[c].status] for c in CAPABILITIES]
            exts = " ".join(f.extensions) or "—"
            out.append(f"| **{f.name}** (`{f.id}`) | {f.category} | {exts} | " + " | ".join(cells) + " |")
        out += ["", "## Примечания", ""]
        for f in self._formats.values():
            notes = [f"{CAPABILITY_TITLES[c]}: {f.caps[c].note}" for c in CAPABILITIES if f.caps[c].note]
            if f.notes:
                notes.insert(0, f.notes)
            if notes:
                out.append(f"* **{f.name}** — " + "; ".join(notes) + ".")
        out += ["", "Остальные категории ТЗ §6 (таблицы, презентации, видео, аудио, 3D, архивы, исполняемые "
                "файлы) пока не поддерживаются — см. MASTER_ROADMAP.md.", ""]
        return "\n".join(out)


# ===================================================================== встроенные форматы
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".svg")


def _zip_has(name):
    return lambda p: name in p.zip_names


def _zip_mime(m):
    return lambda p: p.zip_mimetype == m


def _is_cbz(p):
    files = [n for n in p.zip_names if not n.endswith("/")]
    return bool(files) and all(os.path.splitext(n.lower())[1] in IMAGE_EXTS for n in files)


def _is_doc(p):
    if p.head[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return False
    if "WordDocument".encode("utf-16-le") in p.head:
        return True
    with open(p.path, "rb") as f:  # каталог OLE может лежать дальше первых 64 КБ
        return "WordDocument".encode("utf-16-le") in f.read(4 * 1024 * 1024)


VIEW = {"detect": "tested", "read": ("tested", "через MuPDF"), "preview": "tested",
        "convert": ("implemented", "→ PDF"), "export": ("implemented", "→ PDF")}
RICH = {"detect": "tested", "read": "tested", "preview": "tested", "edit": "tested", "create": "tested",
        "convert": ("tested", "→ DOCX, ODT, RTF, HTML, TXT, PDF, EPUB, FB2"), "export": ("tested", "→ PDF")}

PLAIN_TEXT_EXTS = (
    ".txt", ".text", ".log", ".csv", ".tsv", ".nfo", ".srt", ".sub", ".m3u", ".cue", ".rst", ".asc")
# исходный код и конфигурация открываются в Code Studio (Phase 2); список — studios/code/languages.py
SOURCE_EXTS = (
    ".bash", ".bat", ".c", ".cc", ".cfg", ".cjs", ".cmake", ".cmd", ".code-workspace", ".conf", ".cpp", ".cs",
    ".csproj", ".css", ".cts", ".csx", ".cxx", ".dart", ".desktop", ".diff", ".dockerfile", ".env",
    ".gemspec", ".gitignore", ".go", ".gradle", ".h", ".hh",
    ".hpp", ".hxx", ".ini", ".ino", ".ipp", ".java", ".js", ".json", ".jsonc", ".jsx", ".kt", ".kts", ".ksh",
    ".less", ".lua", ".mak", ".mjs", ".mk", ".mts", ".patch", ".php", ".pl", ".plist", ".pm", ".properties",
    ".props", ".ps1", ".psd1", ".psm1", ".py", ".pyi", ".pyw", ".qrc", ".r", ".rake", ".rb", ".reg", ".resx",
    ".rs", ".sass", ".scss", ".sh", ".sql", ".svelte", ".swift", ".targets", ".toml", ".ts", ".tsx", ".ui",
    ".vbs", ".vcxproj", ".vue", ".xaml", ".xml", ".xsd", ".xsl", ".xslt", ".yaml", ".yml", ".zsh")
LATEX_EXTS = (".tex", ".latex", ".ltx", ".sty", ".cls", ".bib", ".bbl", ".dtx", ".ins")

BUILTIN = [
    FormatInfo("pdf", "PDF", "document", (".pdf",), "application/pdf",
               {"detect": "tested", "read": "tested", "preview": "tested",
                "edit": ("partial", "аннотации, формы, страницы, подпись; основной текст — нет"),
                "create": ("tested", "из изображений, текста, слиянием"),
                "convert": ("tested", "→ DOCX (приблизительно), текст, изображения"), "export": "tested",
                "lossless": ("tested", "инкрементальное сохранение; шифрование и подписи сохраняются")},
               sniff=lambda p: b"%PDF-" in p.head[:1024], priority=90),
    FormatInfo("xps", "XPS / OpenXPS", "document", (".xps", ".oxps"), "application/oxps",
               {"detect": "implemented", "read": ("implemented", "через MuPDF"), "preview": "implemented",
                "convert": ("implemented", "→ PDF")},
               sniff=lambda p: any(n.lower().endswith(".fdseq") for n in p.zip_names), priority=60),
    FormatInfo("docx", "Word (DOCX)", "document", (".docx",),
               "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               {**RICH, "lossless": ("partial", "стили, колонтитулы и поля — из исходного файла; формулы OMML "
                                                "теряются (KL-002)")},
               sniff=_zip_has("word/document.xml"), priority=60),
    FormatInfo("doc", "Word 97–2003 (DOC)", "document", (".doc",), "application/msword",
               {"detect": "implemented", "read": ("partial", "только текст (KL-012)"), "preview": "implemented",
                "edit": ("partial", "сохранение только в DOCX"), "convert": ("implemented", "→ DOCX")},
               sniff=_is_doc, priority=50),
    FormatInfo("odt", "OpenDocument Text", "document", (".odt",), "application/vnd.oasis.opendocument.text",
               {**RICH, "lossless": "partial"},
               sniff=_zip_mime("application/vnd.oasis.opendocument.text"), priority=60),
    FormatInfo("epub", "EPUB", "ebook", (".epub",), "application/epub+zip",
               {"detect": "tested", "read": ("tested", "текст, главы, метаданные, обложка"),
                "preview": ("tested", "читалка"), "edit": "tested", "create": "tested",
                "convert": ("tested", "→ FB2, DOCX и др."), "export": "tested",
                "lossless": ("partial", "CSS и вёрстка создаются заново")},
               sniff=_zip_mime("application/epub+zip"), priority=60),
    FormatInfo("fbz", "FB2 в ZIP", "ebook", (".fbz", ".fb2.zip"), "application/x-zip-compressed-fb2",
               {"detect": "tested", "read": "tested", "preview": "tested", "edit": "tested", "create": "tested",
                "convert": "tested", "export": "tested", "lossless": "partial"},
               sniff=lambda p: any(n.lower().endswith(".fb2") for n in p.zip_names), priority=55),
    FormatInfo("cbz", "Комикс (CBZ)", "ebook", (".cbz",), "application/vnd.comicbook+zip",
               {"detect": "tested", "read": ("tested", "изображения"), "preview": "tested",
                "convert": ("implemented", "→ PDF")},
               sniff=lambda p: _is_cbz(p) and ext_of(p.path) != ".zip", priority=50,
               notes="архив .zip с изображениями открывается как раньше — через MuPDF (формат zip)"),
    FormatInfo("zip", "ZIP-архив", "archive", (".zip",), "application/zip",
               {"detect": "tested"}, sniff=lambda p: p.is_zip, priority=10,
               notes="открывается через MuPDF, только если внутри изображения (как CBZ); работы с архивами нет"),
    FormatInfo("mobi", "MOBI / AZW / AZW3 / PRC / PDB", "ebook", (".mobi", ".azw", ".azw3", ".prc", ".pdb"),
               "application/x-mobipocket-ebook",
               {"detect": "implemented", "read": ("implemented", "через MuPDF (KL-013)"), "preview": "implemented",
                "edit": ("partial", "сохранение в EPUB/FB2"), "convert": "implemented"},
               sniff=lambda p: p.head[60:68] in (b"BOOKMOBI", b"TEXtREAd"), priority=50),
    FormatInfo("png", "PNG", "image", (".png",), "image/png", VIEW,
               sniff=lambda p: p.head[:8] == b"\x89PNG\r\n\x1a\n", priority=80),
    FormatInfo("jpeg", "JPEG", "image", (".jpg", ".jpeg"), "image/jpeg", VIEW,
               sniff=lambda p: p.head[:3] == b"\xff\xd8\xff", priority=80),
    FormatInfo("gif", "GIF", "image", (".gif",), "image/gif", VIEW,
               sniff=lambda p: p.head[:6] in (b"GIF87a", b"GIF89a"), priority=80),
    FormatInfo("bmp", "BMP", "image", (".bmp",), "image/bmp", VIEW,
               sniff=lambda p: p.head[:2] == b"BM" and len(p.head) > 26, priority=70),
    FormatInfo("tiff", "TIFF", "image", (".tif", ".tiff"), "image/tiff", VIEW,
               sniff=lambda p: p.head[:4] in (b"II*\x00", b"MM\x00*"), priority=80),
    FormatInfo("webp", "WebP", "image", (".webp",), "image/webp", {"detect": "tested"},
               sniff=lambda p: p.head[:4] == b"RIFF" and p.head[8:12] == b"WEBP", priority=80,
               notes="MuPDF 1.28 не открывает WebP — только распознавание"),
    FormatInfo("svg", "SVG", "image", (".svg",), "image/svg+xml",
               {"detect": "tested", "read": ("tested", "растеризация через MuPDF"), "preview": "tested",
                "convert": ("implemented", "→ PDF")},
               sniff=lambda p: p.xml_root == "svg", textual=True, priority=30),
    # DKP Graphics Studio (подсистема dkp-graphics, S-30 C4): без включённой подсистемы эти файлы не открываются
    FormatInfo("dkpg", "Проект DKP Graphics Studio", "image", (".dkpg",), "application/x-dkp-graphics",
               {"detect": "tested", "read": ("tested", "DKP Graphics Studio"), "preview": "tested",
                "edit": ("tested", "слои, маски, история правок"), "create": "tested", "lossless": "tested",
                "export": ("tested", "PNG, JPEG, TIFF, WebP, PSD, ORA, SVG, PDF")},
               sniff=lambda p: "manifest.json" in p.zip_names and any(
                   n.startswith(("tiles/", "layers/")) for n in p.zip_names), priority=55,
               notes="разбор файла — изолированный процесс или строгий разборщик формата v4 без pickle"),
    FormatInfo("psd", "Photoshop (PSD)", "image", (".psd",), "image/vnd.adobe.photoshop",
               {"detect": "tested", "read": ("tested", "слои — DKP Graphics Studio в изолированном процессе"),
                "preview": "tested", "edit": ("partial", "растровые слои, маски, прозрачность, режимы"),
                "export": ("tested", "послойная запись"), "lossless": ("partial", "эффекты, смарт-объекты, текст Photoshop — "
                                                                       "растром")},
               sniff=lambda p: p.head[:4] == b"8BPS" and p.head[4:6] == b"\x00\x01", priority=80),
    FormatInfo("ora", "OpenRaster", "image", (".ora",), "image/openraster",
               {"detect": "tested", "read": ("tested", "DKP Graphics Studio в изолированном процессе"),
                "preview": "tested", "edit": "tested", "export": "tested", "lossless": "partial"},
               sniff=_zip_mime("image/openraster"), priority=56),
    FormatInfo("rtf", "RTF", "document", (".rtf",), "application/rtf",
               {**RICH, "read": ("tested", "включая \\uN и суррогатные пары"), "lossless": "partial"},
               sniff=lambda p: p.head.lstrip()[:5] == b"{\\rtf", textual=True, priority=40),
    FormatInfo("html", "HTML", "document", (".htm", ".html"), "text/html",
               {**RICH, "read": ("tested", "HTML-движок Qt"), "lossless": ("partial", "Qt пересобирает HTML")},
               sniff=lambda p: re.match(r"\s*(<!doctype\s+html|<html[\s>])", p.text[:2048], re.I) is not None,
               textual=True, priority=35),
    FormatInfo("fb2", "FictionBook (FB2)", "ebook", (".fb2",), "application/x-fictionbook+xml",
               {"detect": "tested", "read": "tested", "preview": "tested", "edit": "tested", "create": "tested",
                "convert": ("tested", "→ EPUB и др."), "export": "tested", "lossless": "partial"},
               sniff=lambda p: p.xml_root == "FictionBook", textual=True, priority=40),
    FormatInfo("latex", "LaTeX", "source", LATEX_EXTS, "application/x-tex",
               {"detect": "tested", "read": "tested", "preview": ("tested", "подсветка, предпросмотр PDF"),
                "edit": ("tested", "автодополнение, проекты из нескольких файлов"),
                "create": ("implemented", "шаблоны"), "convert": ("tested", "→ PDF (Tectonic)"),
                "export": ("tested", "→ PDF"), "lossless": "tested"},
               sniff=lambda p: "\\documentclass" in p.text[:16384], textual=True, priority=20),
    FormatInfo("markdown", "Markdown", "text", (".md", ".markdown"), "text/markdown",
               {"detect": "tested", "read": ("tested", "как текст"), "preview": ("partial", "исходный текст, без отрисовки"),
                "edit": ("tested", "как текст"), "create": "tested", "lossless": "tested"}),
    FormatInfo("source", "Исходный код и конфигурация", "code", SOURCE_EXTS, "text/plain",
               {"detect": ("tested", "по расширению и имени файла"),
                "read": ("tested", "UTF-8, UTF-8-BOM, UTF-16, CP1251"), "preview": "tested",
                "edit": ("tested", "Code Studio: подсветка, отступы, автодополнение, сравнение"), "create": "tested",
                "lossless": ("tested", "кодировка и переводы строк сохраняются")},
               notes="подсветка ≠ поддержка языка; анализ кода — через LSP (Phase 2)"),
    FormatInfo("text", "Простой текст", "text", PLAIN_TEXT_EXTS, "text/plain",
               {"detect": ("tested", "расширение и эвристика содержимого"),
                "read": ("tested", "UTF-8, UTF-8-BOM, UTF-16, CP1251; UTF-16 без BOM с кириллицей — KL-003"),
                "preview": "tested", "edit": "tested", "create": "tested",
                "convert": ("tested", "→ DOCX, ODT, RTF, PDF и др."), "export": "tested",
                "lossless": ("tested", "кодировка и переводы строк сохраняются")}),
]

REGISTRY = FormatRegistry()
for _f in BUILTIN:
    REGISTRY.register(_f)
