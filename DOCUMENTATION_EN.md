# DKPReadEditor — User Guide

DKPReadEditor is a Windows desktop application that combines:

- **viewing, commenting, filling and signing PDFs** (similar to Adobe Acrobat Reader);
- a **document editor** for Word (DOCX, DOC), OpenDocument (ODT), RTF and HTML;
- a **text file editor** (TXT, Markdown, CSV, JSON, XML, source code, etc.);
- an Overleaf-style **LaTeX editor** that compiles to PDF;
- an **e-book reader** (EPUB, FB2, MOBI, AZW3, CBZ…) and a **book editor** that saves EPUB/FB2.

Every open file is a separate tab. The toolbars depend on the tab type: comment and signature tools
for PDFs, formatting for documents, compilation for LaTeX, reading settings for books.

Changes are **saved automatically**, and every version of a file goes into the **change history**
in the project folder, so you can roll back to any of them. The interface is available in
**Russian and English**, there is a **dark theme**, and the interface font and the set of toolbar
tools can be customized.

---

## Contents

1. [Installation and start](#1-installation-and-start)
2. [Basics](#2-basics)
3. [PDF: viewing](#3-pdf-viewing)
4. [PDF: text, search, reading aloud](#4-pdf-text-search-reading-aloud)
5. [PDF: comments](#5-pdf-comments)
6. [PDF: form filling and handwritten signature](#6-pdf-form-filling-and-handwritten-signature)
7. [PDF: digital signature](#7-pdf-digital-signature)
8. [PDF: pages](#8-pdf-pages)
9. [PDF: saving, protection, export, printing](#9-pdf-saving-protection-export-printing)
10. [Word, ODT, RTF and HTML documents](#10-word-odt-rtf-and-html-documents)
11. [Text files](#11-text-files)
12. [LaTeX editor](#12-latex-editor)
13. [Reading e-books](#13-reading-e-books)
14. [Editing e-books](#14-editing-e-books)
15. [Format conversion](#15-format-conversion)
16. [Keyboard shortcuts](#16-keyboard-shortcuts)
17. [Preferences: language, theme, font, toolbars](#17-preferences-language-theme-font-toolbars)
18. [Project folder, autosave and change history](#18-project-folder-autosave-and-change-history)
19. [Where data is stored](#19-where-data-is-stored)
20. [Limitations and tips](#20-limitations-and-tips)
21. [For developers](#21-for-developers)

---

## 1. Installation and start

Start the program by double-clicking the **`DKPReadEditor`** shortcut (it has the Dikenocracy icon: a
black sheet with a gold corner and the violet Δ mark) or **`DKPReadEditor.bat`** in the program folder.
You can copy the shortcut to the desktop or pin it to the taskbar (right-click → "Pin to taskbar"):
the pinned icon and the running program window share one taskbar button.

You can open files directly from the command line:

```
.venv\Scripts\python.exe main.py document.pdf book.epub paper.tex
```

Folder contents:

| Folder / file | Purpose |
|---|---|
| `DKPReadEditor.lnk` | shortcut with the icon (starts without a console window) |
| `DKPReadEditor.bat` | starts the program |
| `DKPReadEditor.ico` | program icon (built by `tools\make_icon.py`) |
| `main.py` | entry point |
| `dkpreadeditor\` | source code |
| `.venv\` | Python 3.12 with all libraries |
| `tools\tectonic.exe` | built-in LaTeX compiler |
| `ДОКУМЕНТАЦИЯ.md` | user guide in Russian |
| `DOCUMENTATION_EN.md` | this guide (opens with F1 in the English interface) |

The program folder can be moved or renamed — the paths in `DKPReadEditor.bat` are relative.
The shortcut uses full paths: after moving the folder, recreate it with
`powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1` (run in the program folder).

---

## 2. Basics

**Opening files.**
- **File → Open** (Ctrl+O): the dialog has filters by type (PDF, Word, books, LaTeX, text, images).
- You can drag files into the program window.
- The start screen has buttons and a list of recent files (double-click to open).
- **File → Recent files** keeps the last 15 files.

The program picks the right way to open a file:

| File type | Opened in |
|---|---|
| `.pdf` | PDF viewer |
| `.docx .doc .odt .rtf .htm .html` | document editor |
| `.txt .md .csv .json .xml .ini .log .py …` and any text file | text editor |
| `.tex .bib .sty .cls .ltx` | LaTeX editor |
| `.epub .fb2 .fbz .fb2.zip .mobi .azw .azw3 .prc .cbz` | book reader |
| `.png .jpg .tif .bmp .xps` | viewer (converted to PDF) |

**Creating files** (File menu):
- **New document (Word)** — Ctrl+N;
- **New text file** — Ctrl+Shift+T;
- **New LaTeX document…**;
- **Merge files into one PDF…**, **Create PDF from images…**.

**Tabs.**
- Tabs can be dragged.
- Ctrl+W closes the current tab.
- An asterisk `*` in the title means unsaved changes. It usually disappears after a few seconds
  when autosave runs (section 18). If autosave is not possible (a new file without a project folder,
  the old DOC format), the program asks whether to save the changes when you close the tab.

**The Tools menu** contains all tools of the current tab, including tools hidden from the toolbars
(section 17).

Items that work only with PDFs (Comments, Fill & Sign and Pages menus, Export PDF, password
protection, etc.) are disabled when a tab of another type is active.

**Common commands** work in every tab:
- Save (Ctrl+S), Save as (Ctrl+Shift+S), Print (Ctrl+P);
- Undo/Redo (Ctrl+Z / Ctrl+Y);
- search (field on the right of the toolbar, Ctrl+F, F3 / Shift+F3);
- zoom (Ctrl+wheel, Ctrl+= / Ctrl+-, Ctrl+0);
- full screen (F11);
- read aloud (Ctrl+Shift+Y).

**The status bar** shows information about the current tab: page and zoom for PDFs; line, column,
word count and format for documents; encoding for text; author, title and font size for books.

---

## 3. PDF: viewing

- **Scrolling:** continuous, with the mouse wheel; you can also use the arrow keys, PgUp/PgDn,
  Home/End.
- **Page number:** the field on the toolbar (type a number and press Enter) or "Go to page"
  (Ctrl+Shift+N).
- **Zoom:**
  - the list on the toolbar (25–800 %, "Fit width", "Fit page");
  - Ctrl+wheel (zooms around the cursor);
  - Ctrl+1 — fit page, Ctrl+2 — fit width, Ctrl+0 — 100 %.
- **Two-page spread** (View → Two-page spread).
- **Sidebar** (F4) with tabs:
  - **Pages** — thumbnails; click to go to a page; select several to rotate, delete or extract;
    context menu.
  - **Bookmarks** — the document outline.
  - **Comments** — a list of all comments: click to go to a comment, double-click for properties.
  - **Attachments** — files embedded in the PDF: add, save.
  - **Signatures** — digital signature fields and their status.
- **Night mode for pages** (View): inverts page colors.
- **Highlight form fields** (View): shows fillable fields.
- **Full screen:** F11 or Ctrl+L, exit with Esc.
- **Links** inside the document and to websites work on click.
- **Password-protected PDFs:** the program asks for the password when opening.
- **Position memory:** when reopening, the program returns to the page where you stopped (can be
  turned off in Preferences).

---

## 4. PDF: text, search, reading aloud

- **Text selection:** the "Select text" tool (V key).
  - Ctrl+C copies the selection.
  - Ctrl+A selects all text on the page.
- **Search:** the "Find text…" field on the toolbar (Ctrl+F); Enter or ▼ — next match, ▲ — previous.
  - **Aa** — match case, **Word** — whole words only.
  - All matches are highlighted; the match number is shown on the right ("3 of 17").
- **Read aloud** (View → Read page aloud, Ctrl+Shift+Y): reads the selection or the whole page with
  a Windows voice. "Stop reading" interrupts.
- **Export text:** File → Export PDF → Text (TXT).

---

## 5. PDF: comments

The tools are on the second toolbar and in the Comments menu. After using a tool the program
switches back to the Hand.

| Tool | How to use |
|---|---|
| ✋ Hand (H) | scrolling; click a comment to select it, drag to move, double-click for properties, Del to delete |
| 🖍 Highlighter, U̲ Underline, S̶ Strike out | select text with the mouse |
| 🗨 Note | click a spot — an icon with pop-up text appears |
| 🗒 Text box | drag a frame and type the text |
| ✏ Pencil | freehand drawing |
| ▭ Rectangle, ◯ Ellipse, ╱ Line, ➚ Arrow | drag with the mouse |
| 🔖 Stamp | choose a stamp ("Approved", "Draft", "Confidential", etc.) and click a spot |
| 🧽 Eraser | click a comment to delete it |

**The properties toolbar** (third row) sets the look of new comments:
- color;
- highlighter color;
- fill (check box and color);
- line width;
- font size;
- opacity.

**Comment properties** (double-click): color, fill, opacity, text, author.

**Comments → Make comments permanent (flatten):** comments, signature images and form fields become
part of the page and can no longer be changed.

**Comments → Delete all comments.**

The comment author name is set in **Edit → Preferences**.

---

## 6. PDF: form filling and handwritten signature

**Form fields** (text, check boxes, radio buttons, lists) are filled right on the page — click a
field.

Tools in the **Fill & Sign** menu add content to documents without fields:
- **Aa Add text** — click the spot, then type;
- **✔ Check mark, ✖ Cross, ● Dot**;
- **📅 Date** — today's date.

**Handwritten signature** (the "✍ Sign" button):
1. **Create new signature…** — the signature can be:
   - **typed** (choose a font style);
   - **drawn** with the mouse or a pen (color and width are adjustable);
   - **loaded as an image** — the white background is removed automatically.
2. Saved signatures appear in the menu — choose one.
3. Click in the document (standard size) or drag a frame of the desired size.

**Manage saved signatures** — view and delete.

---

## 7. PDF: digital signature

Digital signatures use a certificate (`.pfx` / `.p12`) and the PAdES/PKCS#7 standard.

- **🔏 Digital signature → Select area and sign:** drag the area for the visible signature stamp.
- **Invisible signature:** a signature that is not shown on the page.
- **Sign an existing field:** click an empty signature field in the document.

In the signing dialog specify:
- the certificate file and password;
- the reason and location;
- contact information;
- optionally, a timestamp server (TSA);
- for a visible signature — whether to show the name, date and reason and whether to add the
  image of your handwritten signature.

The signed document is saved to a new file (`…_signed.pdf`).

**Create digital ID (certificate)…** creates your own self-signed certificate (name, e-mail,
organization, country, validity period, password).

**🛡 Verify signatures…** checks:
- integrity (the document was not changed after signing);
- trust in the certificate;
- changes made after signing.

**Trusted certificates…** — the list of certificates you trust; you can add to it right from the
verification window.

Signed documents are saved as an **additional revision**, so signatures stay intact. The program
warns you before a full rewrite.

---

## 8. PDF: pages

The **Pages** menu and the thumbnail context menu:

- **rotate** clockwise or counterclockwise (Ctrl+Shift+= / Ctrl+Shift+-), **rotate all pages**;
- **insert a blank page**;
- **insert pages from a file** (PDF or images);
- **extract pages** to a new PDF (ranges like `1-3, 5, 8-`);
- **split the document** into parts of N pages;
- **move a page** up or down;
- **delete pages**.

In the File menu:
- **Merge files into one PDF** — PDFs and images in the chosen order;
- **Create PDF from images**.

All changes can be undone with Ctrl+Z.

---

## 9. PDF: saving, protection, export, printing

- **Save / Save as.**
- **Protect with password (save a copy)…:** open password and owner password, permissions
  (printing, copying text, changes and comments), AES-256 encryption.
- **Save reduced size…:** recompresses images and fonts and shows the file size before and after.
- **File → Export PDF:**
  - **Pages to images (PNG/JPG)** — choose pages and resolution (DPI);
  - **Text (TXT)**;
  - **Word document (DOCX)** — transfers text, fonts, bold and italic, colors and images into a file;
  - **Document as images in PDF (raster copy)**.
- **File → Edit PDF text…** — moves the text, fonts, styles and images of the PDF into a new
  document editor tab. There you can edit the text like a normal document and save it as DOCX, ODT,
  RTF, EPUB/FB2 or back to PDF.
- **Print** (Ctrl+P): all pages, the current page or a range; orientation is chosen automatically.
- **Document properties** (Ctrl+D): file information and metadata editing (title, author, subject,
  keywords).

---

## 10. Word, ODT, RTF and HTML documents

### Opening

| Format | Capabilities |
|---|---|
| **DOCX** (Word 2007+) | full editing: styles, fonts, colors, highlighting, lists, tables (with merged cells and shading), images, links, indents, spacing |
| **DOC** (Word 97–2003) | text only, without formatting; saved as DOCX |
| **ODT** (LibreOffice/OpenOffice) | editing with formatting, lists, tables and images |
| **RTF** | editing with formatting, tables and images (PNG/JPEG); Cyrillic in any encoding |
| **HTML** | editing web pages |

The document is shown as a **sheet of paper on a gray background**; the sheet size and margins come
from the document's page settings. A **ruler** sits above the sheet (see below).

### Formatting toolbar

- **Paragraph style:** Normal, Heading 1–4.
- **Font and size**, **A+ / A−** buttons (Ctrl+] / Ctrl+[).
- **B** bold (Ctrl+B), **I** italic (Ctrl+I), **U** underline (Ctrl+U), strikethrough,
  superscript x², subscript x₂.
- **Text color** and **highlight color**: a click applies the current color, **Shift+click** opens
  the color picker.
- **Clear formatting** (Ctrl+Space).
- **Alignment:** left (Ctrl+L), center (Ctrl+E), right (Ctrl+R), justified (Ctrl+J).
- **Bulleted** (Ctrl+Shift+L) and **numbered** lists. Pressing again removes the list.
- **Indent:** Ctrl+M increases, Ctrl+Shift+M decreases. In a list the indent changes the nesting
  level.
- **Insert picture**: from a file; you can also paste a picture (Ctrl+V) or drag it in.
- **Insert table** (number of rows and columns).
- **Insert link** (Ctrl+K); Ctrl+click opens a link.
- **Page break** (Ctrl+Enter).
- **📚 Book…** — book properties (used when saving to EPUB/FB2).

### Ruler and page setup

The ruler above the sheet works like the one in Word: the gray parts are the **page margins**, the
light part is the text area, and the marks are centimeters from the left edge of the text. You can
drag everything with the mouse:

- **Margins:** drag a gray part (or its edge with the text area): the left margin on the left, the
  right margin on the right. This makes the text column wider or narrower.
- **Paragraph indents** (for the paragraph with the cursor, or for all selected paragraphs):
  - ▽ top triangle: **first line** indent;
  - △ bottom triangle: **hanging indent** (the other lines move, the first line stays put);
  - ▭ box under it: **left indent** of the whole paragraph, first line included;
  - △ on the right: **right indent**.

While you drag, a dashed guide line runs through the document and a tooltip shows the value in
centimeters. The step is 0.25 cm; hold **Alt** to drag without snapping. Ctrl+Z undoes the change.

**Double-click the ruler** or use **File → Page setup…** to set the paper size (A3, A4, A5, B5,
Letter, Legal or custom), the orientation (portrait or landscape) and all four margins in
centimeters. The top and bottom margins apply when printing and in PDF; on screen the document is
shown as one continuous sheet.

To hide or show the ruler, use **View → Ruler**.

Margins and sheet size are saved to DOCX, ODT and RTF, and are used for printing and for "Save as
PDF".

### Reading: zoom and width

- **Zoom** (Ctrl+wheel, Ctrl+= / Ctrl+-, Ctrl+0 for 100 %, or the zoom box on the toolbar) enlarges
  the whole sheet: text, margins, indents and pictures, as in Word. The place you are reading stays
  on screen. The zoom is remembered for the next documents.
- **Fit width** (Ctrl+2, **View → Fit width**) stretches the sheet to the window width and follows
  the window when it is resized.
- **Document across the full window width** (Ctrl+3, **View**) is a reading mode: lines use the
  whole window width (the sheet no longer limits them), and zoom changes the text size. The ruler
  spans the whole window too, so you can set the column width by dragging the margins. Press Ctrl+3
  again to return to the sheet.
- **Full screen** (F11, Esc to leave) hides the menu, toolbars and tabs; for documents it also hides
  the formatting toolbar and the ruler, leaving only the text.

### Tables

Right-click inside a table, **Table** menu:
- insert a row above or below, a column left or right;
- delete a row or a column;
- merge the selected cells, split a cell;
- cell fill color;
- delete the table.

### Find and replace

**Ctrl+H**: "Find next", "Replace", "Replace all"; match case and whole words.
**Replace all** is undone with a single Ctrl+Z.

### Saving

**Save as** offers these formats:
- DOCX, ODT, RTF, HTML;
- EPUB, FB2;
- TXT — without formatting; the program warns you.

When a DOCX opened from a file is saved, the **headers/footers and styles** of the original
document are preserved. The **margins and sheet size** are preserved too, unless you changed them on
the ruler or in "Page setup".

**File → Save as PDF…** creates a PDF with the document's paper size and margins and offers to open
it.

**Print** (Ctrl+P), including only the selected fragment, uses the document's paper size and
margins.

---

## 11. Text files

Files such as `.txt .md .csv .tsv .log .ini .cfg .json .xml .yaml .toml .bat .ps1 .py .js .css .c
.cpp .java .cs .sql .srt` and many others are supported. Any file with text content opens, even
with an unknown extension.

- **Line numbers** and current line highlighting.
- **Word wrap**: on/off, the setting is remembered.
- **Encoding is detected automatically:** UTF-8, UTF-8 with BOM, UTF-16, Windows-1251.
- **Save encoding** is chosen from a list: UTF-8, UTF-8 with BOM, Windows-1251, UTF-16, DOS (CP866),
  KOI8-R, Windows-1252.
- **Reload with encoding…** — if the text looks garbled.
- **Line ending:** Windows (CRLF), Unix (LF), Mac (CR). The original line ending is preserved.
- Zoom: Ctrl+wheel, Ctrl+= / Ctrl+-, Ctrl+0.
- Search, Find and replace (Ctrl+H), printing, Save as PDF.
- Text can be saved as DOCX/ODT/RTF/EPUB/FB2.

---

## 12. LaTeX editor

The editor works like Overleaf: **project files on the left, source in the middle, the compiled PDF
on the right**.

### Creating and opening

- **File → New LaTeX document…** (or the "New LaTeX" button on the start screen):
  1. choose a template (Article, Report/book, Beamer presentation, Letter, Empty document);
  2. enter a title and author;
  3. choose the project folder.

  A `main.tex` is created and compiled right away.
- **Open** any `.tex` (or `.bib`, `.sty`, `.cls`). If the file is part of a project (no
  `\documentclass`), the program finds the main file in the folder itself.

The templates are set up for Russian and work with both XeLaTeX (CMU fonts) and pdfLaTeX.

### Compiling

- **▶ Compile** — **F5** or **Ctrl+Enter**. All modified project files are saved before compiling.
- **■** — stop compilation.
- **Auto-compile** — rebuilds 2 seconds after you stop typing.
- **Engine:**
  - **Tectonic (XeLaTeX, built-in)** — works out of the box. It downloads the required LaTeX
    packages from the internet **on first use** (the first compilation takes 1–3 minutes); after
    that everything works from the cache. Cross-references, the table of contents and BibTeX are
    handled automatically.
  - If **MiKTeX** or **TeX Live** is installed, the list also offers latexmk (pdfLaTeX/XeLaTeX),
    pdfLaTeX, XeLaTeX and LuaLaTeX.
- If Tectonic is missing, the program offers to download it (≈25 MB).

The PDF appears on the right and is created next to the main file (`main.pdf`).

### Errors

Two lists at the bottom:
- **Errors and warnings** — ⛔ errors and ⚠ warnings with file and line number. Click to go to the
  line.
- **Full log** — the compiler output.

### Source ↔ PDF synchronization (SyncTeX)

- **Double-click a spot in the PDF** to jump to the corresponding source line (also in another
  project file).
- **⇢ PDF** (Ctrl+Shift+J) shows the current line in the PDF — highlighted with a red frame.
- **⇠ To source** — jumps to the source for the middle of the visible part of the PDF.

### Editor features

- **Syntax highlighting:** commands, environments, section headings, formulas (inline and display,
  including multi-line), comments, arguments of `\ref`, `\cite`, `\includegraphics`.
- **Autocomplete:**
  - after `\` and two letters — a list of commands;
  - after `\begin{` — environments; choosing one inserts `\end{…}` as well;
  - after `\ref{`, `\eqref{` — `\label`s from all project files;
  - after `\cite{` — keys from `.bib` files and `\bibitem`;
  - **Ctrl+Space** opens the list manually.
- **Auto-closing:** `{` inserts `}`. Enter after `\begin{env}` adds `\end{env}`. The line indent is
  kept.
- **Tab / Shift+Tab** — indent selected lines, **Ctrl+/** — comment or uncomment lines.
- **B / I** (Ctrl+B / Ctrl+I) — wrap the selection in `\textbf{}` / `\textit{}`.
- **Insert** — ready-made fragments: section, lists, formulas, system of equations, fraction,
  matrix, figure, table, footnote, links, citation, bibliography, Beamer slide.
- **Σ Symbols** — Greek letters, operators, arrows, sets.
- Line numbers, search, Find and replace (Ctrl+H), font zoom.

### Multi-file projects

The **Project files** panel ("Files" button):
- shows `.tex`, `.bib`, `.sty`, `.cls` files and images in the project folder;
- the main file is marked with ★;
- double-click a text file to open it in the editor, an image or PDF — in a separate tab.

The list's context menu: "Set as main", "Show in Explorer", "New file…", "Add files to project…"
(copies images etc. into the project folder). The **Main file…** button chooses the file that is
compiled.

### Resulting PDF

The panel above the PDF:
- zoom: "−", "Fit width", "+", Ctrl+wheel;
- **Open PDF in a tab** — for comments, signing and so on;
- **Save PDF as…**.

**File → Save as PDF…** and printing (Ctrl+P) also work.

---

## 13. Reading e-books

Supported: **EPUB, FB2, FB2.ZIP/FBZ, MOBI, AZW, AZW3, PRC, CBZ** (comics).

The book text **reflows to fit the window**: pages are recalculated when the window size, font or
margins change.

**Turning pages:**
- click the right third of the page — forward, the left third — back;
- mouse wheel, arrows, PgUp/PgDn, Space, Home/End;
- the slider at the bottom — to any place in the book.

The bottom bar shows the page number, the percentage read and the current chapter title.

**Reading toolbar:**
- **☰ Contents** — sidebar with the table of contents and bookmarks;
- **A− / A+** — font size (also Ctrl+wheel);
- **Font:** as in book, serif, sans serif, monospace;
- **Spacing:** as in book, 1.0–2.0;
- **Margins:** narrow, normal, wide;
- **Theme:** light, sepia, gray, night;
- **📖 Two pages** — a two-page spread;
- **🔖 Bookmark** — bookmark the current place.

All settings are remembered.

- **The reading position is remembered** for each book and restored even after changing the font.
- **Bookmarks** are stored per book. Right-click to rename or delete them.
- **Search in the book** — via the common search field; matches are highlighted.
- **Context menu:** copy page text, add bookmark.
- **Read aloud** (Ctrl+Shift+Y) — the current page.
- **Save as PDF…** — the book as A4 with a table of contents; **print** (Ctrl+P).
- **✎ Edit book** — open the book in the editor (see the next section).

---

## 14. Editing e-books

You can open a book for editing:
- with the **✎ Edit book** button in the reader;
- via **File → Open book for editing…**.

The book opens in the document editor with all formatting features (section 10).

- **EPUB and FB2** open with chapters, headings, italic and bold, epigraphs, poems, tables, images
  and notes (FB2 notes are collected into a "Notes" chapter).
- **MOBI/AZW3** are converted for editing; they can be saved as EPUB or FB2.

**Chapters:** a new chapter starts with a **page break** (Ctrl+Enter) or a **level-1 heading**.
Level-2 and level-3 headings become subsections and appear in the table of contents.

**📚 Book…** — book properties:
- title;
- authors, comma-separated;
- language;
- genre;
- annotation;
- **cover** — choose an image or remove it.

**Saving:**
- **EPUB 3**: chapters as separate files, table of contents (nav + NCX), cover, styles, images.
- **FB2**: sections by headings, book description, cover, images inside the file. A compressed
  `.fb2.zip` can also be saved.

Any document (DOCX, ODT, RTF, text) can be turned into a book via Save as → EPUB or FB2.

---

## 15. Format conversion

| From | To | How |
|---|---|---|
| DOCX/ODT/RTF/HTML/TXT | DOCX, ODT, RTF, HTML, TXT, EPUB, FB2 | Save as in the editor |
| DOCX/ODT/RTF/HTML/TXT | PDF | File → Save as PDF… |
| DOC | DOCX (text only) | open → Save as |
| PDF | DOCX | File → Export PDF → Word document (DOCX) |
| PDF | editable document | File → Edit PDF text… |
| PDF | TXT, PNG/JPG | File → Export PDF |
| LaTeX | PDF | compile (F5) |
| EPUB/FB2/MOBI | PDF | reader → Save as PDF… |
| EPUB ↔ FB2, MOBI → EPUB/FB2 | | Edit book → Save as |
| Images | PDF | File → Create PDF from images |

---

## 16. Keyboard shortcuts

The full list is in **Help → Keyboard shortcuts**.

**General**

| Keys | Action |
|---|---|
| Ctrl+O / Ctrl+S / Ctrl+Shift+S | open / save / save as |
| Ctrl+N / Ctrl+Shift+T | new document / new text file |
| Ctrl+P | print |
| Ctrl+W / Ctrl+Q | close tab / exit |
| Ctrl+Z / Ctrl+Y | undo / redo |
| Ctrl+F, F3, Shift+F3 | find, next, previous |
| Ctrl+H | find and replace |
| Ctrl+wheel, Ctrl+= / Ctrl+-, Ctrl+0 | zoom |
| F11 | full screen |
| Ctrl+Shift+Y | read aloud |
| Ctrl+Alt+Z | change history |
| Ctrl+, | preferences |
| F1 | this guide |

**PDF**

| Keys | Action |
|---|---|
| H / V | hand / select text |
| Ctrl+1 / Ctrl+2 | fit page / fit width |
| Home / End, PgUp / PgDn | navigation |
| Ctrl+Shift+N | go to page |
| F4 | sidebar |
| Ctrl+D | document properties |
| Del | delete the selected comment |
| Ctrl+L | full screen |

**Documents**

| Keys | Action |
|---|---|
| Ctrl+B / I / U | bold / italic / underline |
| Ctrl+L / E / R / J | alignment |
| Ctrl+Shift+L | bulleted list |
| Ctrl+M / Ctrl+Shift+M | indent |
| Ctrl+] / Ctrl+[ | larger / smaller font |
| Ctrl+K | link |
| Ctrl+Enter | page break (new chapter) |
| Ctrl+Space | clear formatting |
| Ctrl+2 / Ctrl+3 | fit sheet to window width / document across the full window width |

**LaTeX**

| Keys | Action |
|---|---|
| F5, Ctrl+Enter | compile |
| Ctrl+Space | autocomplete |
| Ctrl+/ | comment out |
| Tab / Shift+Tab | indent |
| Ctrl+B / Ctrl+I | `\textbf` / `\textit` |
| Ctrl+Shift+J | line → PDF |
| double-click in PDF | PDF → line |

**Books**

| Keys | Action |
|---|---|
| → ← PgDn PgUp Space | turn pages |
| Home / End | beginning / end |
| Ctrl+wheel, Ctrl+= / Ctrl+- | font size |
| Ctrl+0 | default font size |

---

## 17. Preferences: language, theme, font, toolbars

**Edit → Preferences…** (Ctrl+,) — a window with three tabs.

### General

- comment author name;
- PDF zoom when opening (fit width, fit page, 100 %);
- open documents at the last viewed page;
- **autosave** — on/off and interval (every 5 seconds by default);
- **change history** — on/off and how many versions to keep per file (200 by default).

### Interface

- **Interface language:** Russian or English. The language changes after a restart — the program
  offers to restart right away and reopens your files.
- **Color theme:**
  - **As in Windows** — follows the Windows setting;
  - **Light**;
  - **Dark** — dark windows, toolbars, editors and LaTeX syntax colors;
  - **Dikenocracy** — in the style of dikenocracy.com: black background and gold. Buttons are raised
    like in Windows XP, with a glossy gold gradient. Toolbar buttons are flat, rise slightly on hover
    and turn gold when pressed;
  - **Cyberpunk** — restrained: deep navy background, a muted cyan accent and magenta only as a rare
    detail (a pressed button, the selected menu item). Buttons are raised too, with a steel gradient.

  **The window title bar** follows the theme: it is dark in dark themes. Windows 10 only supports
  light and dark title bars; on Windows 11 the title bar takes the exact theme color. LaTeX syntax
  colors, line numbers, info bars and the background around PDF pages also follow the theme.
- **Dark page in the document editor** — with the dark theme the Word document page is dark too
  (clear the check box to keep a white, paper-like page).
- **Interface font** — any font installed on the computer, or "System font".
- **Interface font size** — 6 to 28 pt. The preview shows how the text will look.

The theme and font are applied immediately (Apply or OK).

The interface theme does not change the pages themselves: PDFs have **View → Night mode for pages**,
books have reading themes (light, sepia, gray, night).

### Tools

A list of all toolbars and their tools with check boxes:
- clear a tool's check box — it disappears from the toolbar;
- clear a toolbar's check box — the whole toolbar is hidden;
- "Show all" restores everything.

There is a faster way to hide a tool: **right-click a toolbar** — you get a list of its tools with
check boxes, plus "Show all", "Hide this toolbar" and "Customize toolbars…".

Hidden tools **keep working**:
- keyboard shortcuts (for example Ctrl+B for bold) work even if the button is not on the toolbar;
- **the Tools menu** shows all tools of the current tab, including hidden ones, grouped by toolbar.
  It also has "Customize toolbars…" and "Show all tools".

Toolbar settings are shared by all tabs of the same type (for example, all Word documents).

---

## 18. Project folder, autosave and change history

### Project folder

The **project folder** is the folder the file was opened from. The file's change history is stored
there.

- To use another folder, choose **File → Project folder…** — the choice is remembered for that file.
- For a new (unsaved) document you can choose a project folder right away; autosave will then
  create the file there (`Document.docx`, `Text.txt`, `Document.pdf`; if the name is taken —
  `Document 2.docx`, etc.).
- For a LaTeX project the project folder is the folder of the main file.

### Autosave

Every change is saved automatically after a few seconds (the interval is set in Preferences). This
works for:
- PDFs — comments, signature images, form filling, page operations;
- Word, ODT, RTF and HTML documents, EPUB/FB2 books;
- text files;
- LaTeX projects — all modified project files.

The time of the last autosave is shown on the right of the status bar ("Autosaved 14:21:38").

Autosave **does not run** without your decision when:
- the document has no name and no project folder is chosen;
- the file is in a format that cannot be written (DOC, MOBI/AZW3) — use Save as;
- a digitally signed PDF cannot be saved as an additional revision — a full rewrite would break the
  signature.

### Change history

Every file gets a version history. It is stored in a single file **`.dkp-history.sqlite`** in the
project folder (a hidden file). If the folder is not writable (for example, a CD), the history is
stored in `%APPDATA%\DKPReadEditor\history`.

A version is recorded:
- **on open** — the original state, which you can always return to;
- on every **save** (Ctrl+S);
- on **autosave** (frequent autosaves are merged: at most one version per 2 minutes of continuous
  work);
- on every LaTeX compilation;
- **before a rollback** and after it.

Identical consecutive versions are not duplicated. Old versions are removed when there are more
than the number set in Preferences.

### Rolling back to an earlier version

**File → Change history…** (Ctrl+Alt+Z) opens the history of the current file (in LaTeX — the file
open in the editor):

- on the left — the list of versions: date and time, kind (on open, save, autosave, before
  rollback, rollback), size;
- on the right — the content of the version. For text files (TXT, TeX, BIB, Markdown, HTML, RTF,
  FB2, etc.) you can turn on **"Show differences from the current file"** — lines marked `−` exist
  only in the version, lines marked `+` only in the current file;
- **Roll back to this version** — the file is replaced with the selected version and reopened. The
  state before the rollback is also kept in the history, so you can undo the rollback by returning
  to the "before rollback" version;
- **Save version as…** — write the version to a separate file without touching the current one;
- **Delete version** — remove it from the history.

For binary formats (PDF, DOCX, ODT, EPUB) the preview is not available, but rollback and saving a
copy work the same way.

---

## 19. Where data is stored

| What | Where |
|---|---|
| File change history | `.dkp-history.sqlite` in the project folder |
| Saved handwritten signatures | `%APPDATA%\DKPReadEditor\signatures` |
| Created digital IDs | `%APPDATA%\DKPReadEditor\certificates` |
| Downloaded Tectonic (if not built in) | `%APPDATA%\DKPReadEditor\tools` |
| LaTeX packages (Tectonic cache) | `%LOCALAPPDATA%\TectonicProject` |
| Settings, recent files, project folders, book positions, bookmarks, hidden tools | registry `HKCU\Software\DKPReadEditor` |

On first start, data of the previous version (PDF Studio) is migrated automatically.

**Data backup.** Tools → “Data backup…” saves subsystem data (DKP Court cases, DKP-CE contributions, DKP-ACE
memory) and drafts into one ZIP. “Restore data from backup…” checks the archive and restores the data at the
next start; the previous data stays in the `.before-restore-…` folder of the data directory. Keys and tokens
are not included: they are kept in this computer's system store.

---

## 20. Limitations and tips

- **DOC (Word 97–2003)** is read as text only. For full formatting, re-save the file as DOCX in Word
  or LibreOffice.
- The document editor supports the main Word formatting. **Complex elements** (text boxes, shapes,
  charts, footnotes, TOC fields, tracked changes) are not transferred or are simplified when
  re-saving. Save to a new file if the document is complex.
- **Zoom** in a formatted document changes only text without an explicit font size; in plain text,
  LaTeX and books zoom works fully.
- **EMF/WMF images** from Word documents are not displayed.
- **Editing a book** simplifies its look: the original EPUB CSS is replaced with clean standard
  formatting. The chapter structure, text, emphasis, images and metadata are preserved.
- **Tectonic** uses XeLaTeX. Packages that require `biber` (biblatex with backend=biber) work only
  with an installed TeX Live/MiKTeX. Use `bibtex` or `\begin{thebibliography}`.
- **The first LaTeX compilation** needs internet access; later ones do not.
- **PDF → DOCX export** transfers text and images block by block; complex multi-column layouts will
  need manual fixes.
- When verifying signatures, pyHanko marks comments added after signing as changes ("⚠") — this is
  expected.
- **The history** stores whole files (compressed). For very large PDFs reduce the number of versions
  kept in Preferences; files larger than 150 MB are not added to the history.
- The `.dkp-history.sqlite` file can be deleted when the history is no longer needed — the program
  will create a new one.

---

## 21. Graphics (DKP Graphics Studio)

Graphics Studio is the subsystem for raster and vector graphics. Enable it in "Tools → DKP OS Subsystems"
("DKP Graphics Studio" → "Enable…"; the "sandbox.run:isolated" permission is needed to open images and PSD files in
the isolated environment). Once enabled, the **Graphics** menu appears.

### Creating and opening
* "Graphics → New Image…" — a new document (white background).
* "Graphics → Open Image…" — PNG, JPEG, TIFF, WebP, BMP, GIF, TGA, SVG, PSD, OpenRaster (ORA) and `.dkpg` projects.
  `.dkpg`, PSD and ORA files also open in Graphics Studio by double-click or "File → Open".
* Ordinary images open in the viewer by default. To edit the open image — "Graphics → Edit Current Image".
* Files from the internet and from other people are parsed in the isolated environment (no network, no access to
  your files). A damaged or dangerous file is not opened — DKP OS reports the reason and keeps working.

### Working
The tab toolbar: brush, eraser, fill, text, rectangle, ellipse, lasso, magic wand, move, smudge; brush size. On the
right — layers (visibility, opacity, blend mode, order, duplicate, rename) and the edit history. Ctrl+wheel zooms,
space or the middle button pans. "Edit → Undo/Redo" undo every edit, including layer properties and moves. The
canvas can be very large (up to 100,000 pixels per side): only the visible parts are drawn.

### Saving and export
* "File → Save" — a lossless `.dkpg` project (layers, masks, text, vectors, filters). An image opened from PNG or
  PSD offers to save it as a project on the first save — the source file is not overwritten.
* "File → Save As…" — `.dkpg`, **Photoshop (layered)** or **OpenRaster (layered)**. Before writing PSD/ORA the
  program lists what the format will not keep (for example, text and vectors as raster, the edit history).
* "Graphics → Export…" — PNG, JPEG, TIFF, WebP, BMP, SVG, print PDF. Layers are merged; losses are listed before
  writing. Export does not change the document name or its "unsaved" state.
* Autosave is shared: a `.dkpg` project is saved to its file, a document not yet saved as a project goes to a
  recovery copy. After a crash or after disabling the subsystem — "Graphics → Recover Unsaved Images…".

### Limitations
See KL-047: a parsed image is limited to 16,384 × 16,384 pixels; PSD effects and smart objects become raster;
bidirectional text in text layers is simplified; PDF is plain (not PDF/X); tablet and hardware printing were not
tested.

## 22. Audio (DKP Audio Studio)

Audio Studio is an audio workstation: `.dkpas` projects (a folder with `manifest.json` and audio files), tracks and
a mixer with sends, groups and sidechain, built-in instruments and effects, VST3 and CLAP plugins, Live mode,
mastering, restoration, export, recording. Enable it in "Tools → DKP OS Subsystems" ("DKP Audio Studio" →
"Enable…"); the permissions are granted there:
* "playback" and "record" (`audio.playback`, `audio.record`) — the sound card is reached only through the trusted
  DKP OS audio broker; without them only the marked test device is available;
* "read plugin folders" (`plugins.read`) — the standard CLAP and VST3 folders are opened to the studio read-only. Only a plugin found by the scan in such a folder and unchanged since runs (a changed file must be scanned again); a plugin shipped inside a project never runs. Without this permission the studio neither scans nor runs plugins. Windows opens the system folders (`Program Files\Common Files\CLAP`, `VST3`) to every application, the sandbox included — they cannot be hidden, the studio itself keeps the permission; user folders stay closed by the sandbox without it.

The studio runs in a separate isolated process — no network, no access to your files outside its data folder.
Changing its permissions (revoking included) takes effect at once: the studio restarts with the new ones.

### Panel in DKP OS
"Open" in the subsystems window shows the studio panel:
* **Project** — projects in the studio folder, new project, save, undo and redo; sound device; play, record,
  loop, punch recording within the loop (the take keeps only that range, exactly in place); master loudness per
  EBU R 128 (M, S, I, LRA, true peak) with reset.
* **Mixer** — tracks (volume, pan, mute, solo, record) with post-fader levels; new tracks; audio import — DKP OS
  copies the file you choose into the studio folder, another sample rate is converted to the project's. Below —
  the clips on the timeline: move, split, trim, delete (all undoable).
* **Live** — the grid of scenes and tracks: double-click a cell to launch its clip exactly on the quantization
  boundary (green — playing, yellow — waiting), scene launch, stop, "to arrangement", panic; recording the
  performance into the arrangement; recording into an empty slot; scene tempo.
* **Export** — WAV, AIFF, FLAC, W64, RF64, OGG, Opus, MP3; sample rate, bit depth, dither; loudness normalization
  with a true-peak ceiling; stems per track; a loudness and QC report; "Export MIDI" — the arrangement's MIDI clips
  (what plays) with the tempo map; "Save a copy…" — wherever you choose.
* **Restoration** — clip analysis (clicks, hum, clipping), a processing chain, A/B preview, apply (a new take,
  the source stays; undoable).
* **MIDI and automation** — a step grid of notes (sixteenths, two octaves from the chosen lowest note) for a clip
  of an instrument track: load, edit, save; automation of volume, pan, sends and built-in device parameters as
  points (bar, value, step).
* **Plugins** — search in the granted folders, insert on a track, parameters, plugin window, restart. Every plugin
  runs in its own process; a crashed or hung plugin goes silent (the other tracks keep sounding) and is restarted
  with a button.

Autosave: a changed project is saved into `autosave/` inside the project at least once a minute (the project itself
is not overwritten). After a crash of DKP OS or the studio, opening the project offers to restore the autosave and
to add an interrupted recording to its track.

### Standalone window
`python -m dkpas.gui` from `modules/dkp-as` (build the native engine with
`python modules/dkp-as/tools/build_native.py`): "File → Open…/Save/Save As…", "Audio → Audio Settings…" (test
drivers are marked [TEST]), mixer, export, recording. A project is checked before it opens (paths inside the
folder, checksums); "Save As…" never deletes the previous project — it is kept as `<name>.replaced-<time>.dkpas`.

### Limitations
The plugin window is not shown on Linux (a clear refusal); LV2, SF2/SFZ, take comping, warping, DAWproject and
video are not supported; the official EBU loudness test files are not shipped (their terms are for the owner to
accept; the synthesized Tech 3341/3342 signals are checked). Details — KNOWN_LIMITATIONS.

## 23. For developers

**Development workspace.** **Code → Open project folder…** (Ctrl+K) opens everything needed for a
project at once: a terminal in the project folder (bottom), the Git panel (left, next to the file
tree), the agent panel (right) and a new code tab in the center. The new file exists only in the
program until you save it; **Save as** suggests the project folder. Opening a project runs nothing:
the agent does not start and receives nothing, Git does not fetch or push, no command is executed in
the terminal. Reopening the same project does not add tabs or terminals; another project gets its
own terminal and tab while the processes of the previous project keep running. Panels can be moved,
resized and hidden; the layout is remembered per project. **Code → Development workspace** (or
**View → Panels and session**) hides and shows the Git, agent and terminal panels without closing
tabs.

If the project folder is not a repository, the Git panel offers **Create Git repository…** (`git init`
only after confirmation). If the repository settings (a `.git` folder from someone else's archive)
define external programs that Git runs when reading the status (filters, external diff), the panel
shows no status and runs nothing until you click **Trust repository…** and confirm.

**Help → About** shows the version, the channel (Stable, Development or Testing) and the commit of the
running copy.

**External models (API).** **Agents → Connect a model…** (or the button in the agent panel) adds a model that
is not in the list: a profile with an API type (OpenAI Responses; OpenAI-compatible Chat Completions — for
OpenAI, Z.ai, DeepSeek, OpenRouter, Mistral and other compatible providers per their documentation; Anthropic
Messages; Google Gemini), an address, an authentication method, a key and any model ID the provider supports.
The key is entered in this window and stored only in the DKP OS secret store. **Get model list** and **Check
connection** only read the model list; **Test request…** sends one short generation after confirmation (its
cost depends on the provider's pricing). Saving a profile sends nothing. If the provider does not have the
model ID, DKP OS says so and does not substitute another model.

The profile appears in the provider list of the agent panel. The model only proposes actions: read or list a
project file, write or edit a file, call an allowed DKP OS command (level: **Agents → DKP OS tools for the
agent**). Every action is confirmed like Claude Code's, reading too, because the file content goes to the
provider. Files outside the project folder are never given to the model, and the model does not run shell
commands. A model without tool calling works in **Chat only** mode. A profile sets the output limit, requests
per turn, a budget and token prices; without prices the cost is shown as unknown. After a turn the panel shows
which provider and which actual model answered and how many tokens were used.

Addresses of this computer and the local network (a local model server) are reachable only with the profile's
"local or private network" option; a remote profile never reaches them, redirects are not followed and TLS is
always verified.

**The DKP-ACE local code agent is frozen** by the owner's decision: it is shown as frozen in the provider list
and cannot be selected; code analysis by the model in the DKP-ACE lab does not run. DKP-ACE services for DKP
Court, DKP-CE and compute tasks keep working.

Technologies: Python 3.12, PySide6 (Qt 6), PyMuPDF (MuPDF), pyHanko, python-docx, olefile, lxml,
Tectonic.

| Module | Purpose |
|---|---|
| `mainwindow.py` | main window, menus, routing files to tab types |
| `doctab.py`, `canvas.py` | PDF tab: pages, thumbnails, comments, search |
| `dialogs.py` | dialogs: signatures, certificates, properties, shortcuts |
| `digsig.py` | digital signatures and verification (pyHanko) |
| `texttab.py` | document and text editor (TextDocTab), book properties |
| `officeio.py` | reading and writing DOCX/DOC/ODT/RTF/HTML/TXT, PDF export, PDF→DOCX |
| `bookio.py` | reading FB2/EPUB/MOBI into the editor, writing EPUB 3 and FB2 |
| `booktab.py` | e-book reader |
| `latextab.py` | LaTeX editor: highlighting, autocomplete, compilation, SyncTeX, preview |
| `history.py` | project folder, version history (SQLite), history and rollback window |
| `prefs.py` | preferences window |
| `theme.py` | light/dark theme, interface font, theme colors |
| `toolbars.py` | toolbar customization: hiding tools, the Tools menu |
| `i18n.py`, `lang_en.py` | interface translation: strings in the code are wrapped in `_t(...)`, English strings and templates live in `lang_en.py` |
| `utils.py` | paths, settings, helpers |

All non-PDF tabs implement a common set of methods:
- `title`, `path`, `modified`;
- `save`, `save_as`, `print_doc`, `export_pdf`;
- `find`, `clear_search`;
- `undo`, `redo`, `copy`, `select_all`, `can_undo`, `can_redo`;
- `zoom`, `status_text`, `plain_text`, `selected_text`, `close_document`.

The main window accesses them through the `ctab` property.

**Translation.** The source language is Russian. Wrap new interface strings in `_t("…")` (f-strings
too: `_t(f"Страница {n}")`) and add the translation to `lang_en.py`: exact strings to `STRINGS`,
f-strings to `TEMPLATES` with `{0}`, `{1}`… placeholders.

Dependencies are listed in `requirements.txt`. To install into a new environment:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```
