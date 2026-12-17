# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Редактор LaTeX в духе Overleaf: исходник слева, PDF справа, компиляция (Tectonic или
установленный TeX), SyncTeX (двойной щелчок в PDF -> строка исходника и обратно),
подсветка синтаксиса, автодополнение, список ошибок, проекты из нескольких файлов."""
import gzip
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer, QProcess, QRectF, QStringListModel, QPointF
from PySide6.QtGui import (QSyntaxHighlighter, QTextCharFormat, QColor, QFont, QTextCursor, QKeySequence,
                           QAction, QImage, QPixmap, QPainter, QPen, QTextDocument, QIcon)
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QToolBar, QListWidget, QListWidgetItem, QTabWidget,
    QPlainTextEdit, QPlainTextDocumentLayout, QLabel, QComboBox, QCheckBox, QToolButton, QMenu,
    QMessageBox, QFileDialog, QApplication, QInputDialog, QScrollArea, QCompleter, QDialog,
    QDialogButtonBox, QFormLayout, QLineEdit)

from . import officeio
from .texttab import TextDocTab, PlainEdit, replace_text_minimal
from .core.diskstate import CHANGED, SAME, DiskVersion
from .core import platform
from .utils import APP_NAME, settings, data_dir
from . import theme
from .toolbars import REGISTRY
from .i18n import _t
from . import pdfengine  # единственная точка импорта PyMuPDF (ADR-0007)

LATEX_EXTS = {".tex", ".latex", ".ltx", ".sty", ".cls", ".bib", ".bbl", ".dtx", ".ins"}
TEXT_PROJECT_EXTS = LATEX_EXTS | {".txt", ".md", ".bst", ".cfg", ".def", ".csv", ".dat"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".pdf", ".eps", ".svg", ".gif", ".bmp"}

PREAMBLE = r"""\usepackage{iftex}
\ifXeTeX
  \usepackage{fontspec}
  \setmainfont{cmunrm}[Extension=.otf,BoldFont=cmunbx,ItalicFont=cmunti,BoldItalicFont=cmunbi]
  \setsansfont{cmunss}[Extension=.otf,BoldFont=cmunsx,ItalicFont=cmunsi,BoldItalicFont=cmunso]
  \setmonofont{cmuntt}[Extension=.otf,BoldFont=cmuntb,ItalicFont=cmunit,BoldItalicFont=cmuntx]
\else
  \usepackage[T2A]{fontenc}
  \usepackage[utf8]{inputenc}
\fi
\usepackage[english,russian]{babel}
"""
TEMPLATES = {
    _t("Статья"): r"""\documentclass[a4paper,12pt]{article}
""" + PREAMBLE + r"""\usepackage{amsmath,amssymb}
\usepackage{graphicx}
\usepackage[margin=2cm]{geometry}
\usepackage{hyperref}

\title{Название статьи}
\author{Автор}
\date{\today}

\begin{document}
\maketitle

\begin{abstract}
Краткое содержание.
\end{abstract}

\section{Введение}
Текст введения. Формула в строке: $E = mc^2$.

\begin{equation}
  \int_0^1 x^2\,dx = \frac{1}{3}
  \label{eq:integral}
\end{equation}

Ссылка на формулу~\eqref{eq:integral}.

\section{Заключение}
\begin{itemize}
  \item Первый пункт;
  \item Второй пункт.
\end{itemize}

\end{document}
""",
    _t("Отчёт / книга"): r"""\documentclass[a4paper,12pt]{report}
""" + PREAMBLE + r"""\usepackage{amsmath,amssymb}
\usepackage{graphicx}
\usepackage[margin=2.5cm]{geometry}
\usepackage{hyperref}

\title{Название отчёта}
\author{Автор}
\date{\today}

\begin{document}
\maketitle
\tableofcontents

\chapter{Первая глава}
\section{Раздел}
Текст раздела.

\chapter{Вторая глава}
Текст главы.

\end{document}
""",
    _t("Презентация (Beamer)"): r"""\documentclass{beamer}
""" + PREAMBLE + r"""\usetheme{Madrid}

\title{Название презентации}
\author{Автор}
\date{\today}

\begin{document}

\begin{frame}
  \titlepage
\end{frame}

\begin{frame}{Содержание}
  \tableofcontents
\end{frame}

\section{Введение}
\begin{frame}{Первый слайд}
  \begin{itemize}
    \item Пункт один
    \item Пункт два
  \end{itemize}
\end{frame}

\end{document}
""",
    _t("Письмо"): r"""\documentclass[a4paper,12pt]{letter}
""" + PREAMBLE + r"""\signature{Имя Фамилия}
\address{Адрес отправителя}

\begin{document}
\begin{letter}{Получатель \\ Адрес получателя}
\opening{Уважаемый коллега!}

Текст письма.

\closing{С уважением,}
\end{letter}
\end{document}
""",
    _t("Пустой документ"): r"""\documentclass[a4paper,12pt]{article}
""" + PREAMBLE + r"""
\begin{document}

\end{document}
""",
}

COMMANDS = sorted(set("""
section subsection subsubsection paragraph subparagraph chapter part section* subsection* chapter*
textbf textit texttt textsc textsf textrm emph underline textsuperscript textsubscript
begin end item label ref eqref pageref cite citep citet nocite footnote caption
includegraphics input include includeonly usepackage documentclass newcommand renewcommand
newenvironment title author date maketitle tableofcontents listoffigures listoftables
frac dfrac tfrac sqrt sum prod int iint oint lim infty partial nabla cdot cdots ldots vdots ddots
times div pm mp leq geq neq approx equiv sim propto in notin subset subseteq supset cup cap
emptyset forall exists neg land lor rightarrow leftarrow Rightarrow Leftarrow leftrightarrow
Leftrightarrow mapsto to alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota
kappa lambda mu nu xi pi varpi rho sigma tau upsilon phi varphi chi psi omega Gamma Delta Theta
Lambda Xi Pi Sigma Phi Psi Omega mathbb mathcal mathbf mathrm mathit mathsf text operatorname
left right big Big bigg Bigg hat bar vec dot ddot tilde overline underbrace overbrace
hline cline multicolumn multirow toprule midrule bottomrule centering raggedright raggedleft
small footnotesize scriptsize tiny large Large LARGE huge Huge normalsize
newpage clearpage pagebreak linebreak newline vspace hspace hfill vfill noindent indent
bibliography bibliographystyle printbibliography addbibresource url href today
frametitle framesubtitle pause usetheme usecolortheme titlepage
appendix abstract quad qquad label setlength setcounter addtocounter
""".split()))
ENVIRONMENTS = sorted("""
document equation equation* align align* gather gather* multline multline* split cases
itemize enumerate description figure figure* table table* tabular tabularx longtable
center flushleft flushright quote quotation verse verbatim abstract minipage
theorem lemma proof definition corollary remark example frame block columns column
thebibliography matrix pmatrix bmatrix vmatrix array titlepage appendix lstlisting
""".split())
SNIPPETS = [
    (_t("Раздел"), "\\section{|}\n"),
    (_t("Подраздел"), "\\subsection{|}\n"),
    (_t("Маркированный список"), "\\begin{itemize}\n  \\item |\n\\end{itemize}\n"),
    (_t("Нумерованный список"), "\\begin{enumerate}\n  \\item |\n\\end{enumerate}\n"),
    (None, None),
    (_t("Формула в строке"), "$|$"),
    (_t("Формула (нумерованная)"), "\\begin{equation}\n  |\n  \\label{eq:}\n\\end{equation}\n"),
    (_t("Формула без номера"), "\\[\n  |\n\\]\n"),
    (_t("Система уравнений"), "\\begin{align}\n  a &= b + c \\\\\n  d &= |\n\\end{align}\n"),
    (_t("Дробь"), "\\frac{|}{}"),
    (_t("Матрица"), "\\begin{pmatrix}\n  a & b \\\\\n  c & d\n\\end{pmatrix}"),
    (None, None),
    (_t("Рисунок"), _t("\\begin{figure}[htbp]\n  \\centering\n  \\includegraphics[width=0.8\\textwidth]{|}\n"
                "  \\caption{Подпись}\n  \\label{fig:}\n\\end{figure}\n")),
    (_t("Таблица"), _t("\\begin{table}[htbp]\n  \\centering\n  \\begin{tabular}{|l|c|r|}\n    \\hline\n"
                "    A & B & C \\\\\n    \\hline\n    | & 2 & 3 \\\\\n    \\hline\n  \\end{tabular}\n"
                "  \\caption{Подпись}\n  \\label{tab:}\n\\end{table}\n")),
    (_t("Сноска"), "\\footnote{|}"),
    (_t("Ссылка (URL)"), _t("\\href{https://|}{текст}")),
    (_t("Перекрёстная ссылка"), "\\ref{|}"),
    (_t("Цитирование"), "\\cite{|}"),
    (_t("Библиография"), _t("\\begin{thebibliography}{9}\n  \\bibitem{key} Автор. \\textit{Название}. Год.|\n"
                     "\\end{thebibliography}\n")),
    (_t("Слайд (Beamer)"), _t("\\begin{frame}{Заголовок}\n  |\n\\end{frame}\n")),
]
SYMBOLS = ["α \\alpha", "β \\beta", "γ \\gamma", "δ \\delta", "ε \\varepsilon", "θ \\theta", "λ \\lambda",
           "μ \\mu", "π \\pi", "σ \\sigma", "φ \\varphi", "ω \\omega", "Δ \\Delta", "Σ \\Sigma", "Ω \\Omega",
           "∞ \\infty", "∑ \\sum", "∏ \\prod", "∫ \\int", "∂ \\partial", "∇ \\nabla", "√ \\sqrt{}",
           "≤ \\leq", "≥ \\geq", "≠ \\neq", "≈ \\approx", "≡ \\equiv", "± \\pm", "× \\times", "· \\cdot",
           "→ \\to", "⇒ \\Rightarrow", "⇔ \\Leftrightarrow", "∈ \\in", "∉ \\notin", "⊂ \\subset",
           "∪ \\cup", "∩ \\cap", "∅ \\emptyset", "∀ \\forall", "∃ \\exists", "ℝ \\mathbb{R}", "ℕ \\mathbb{N}"]


def app_root():
    return Path(__file__).resolve().parent.parent


def find_tectonic():
    exe = platform.executable_name("tectonic")
    for p in (app_root() / "tools" / exe, data_dir() / "tools" / exe):
        if p.exists():
            return str(p)
    return shutil.which("tectonic")


def available_engines():
    """[(название, ключ)] — установленные движки."""
    out = [(_t("Tectonic (XeLaTeX, встроенный)"), "tectonic")]
    for exe, name in (("latexmk", "latexmk (pdfLaTeX)"), ("latexmk", "latexmk (XeLaTeX)"),
                      ("pdflatex", "pdfLaTeX"), ("xelatex", "XeLaTeX"), ("lualatex", "LuaLaTeX")):
        if shutil.which(exe):
            out.append((name, name))
    return out


# ====================================================================== подсветка синтаксиса
def _fmt(color, bold=False, italic=False):
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.DemiBold)
    if italic:
        f.setFontItalic(True)
    return f


class LatexHighlighter(QSyntaxHighlighter):
    MATH_ENVS = r"(equation|align|gather|multline|eqnarray|math|displaymath|flalign|alignat)\*?"

    def __init__(self, doc):
        super().__init__(doc)
        self.update_colors()
        self.rx_cmd = re.compile(r"\\(?:[A-Za-z@]+\*?|.)")
        self.rx_section = re.compile(r"\\(part|chapter|section|subsection|subsubsection|paragraph)\*?(?=\s*[\[{])")
        self.rx_env = re.compile(r"\\(begin|end)\{([^}]*)\}")
        self.rx_ref = re.compile(r"\\(label|ref|eqref|pageref|cite[pt]?|includegraphics|input|include|usepackage"
                                 r"|documentclass|bibliography|addbibresource)(\[[^\]]*\])?\{([^}]*)\}")
        self.rx_inline = re.compile(r"(?<!\\)\$[^$]+?(?<!\\)\$|\\\(.*?\\\)")
        self.rx_comment = re.compile(r"(?<!\\)%.*$")
        self.rx_math_begin = re.compile(r"\\\[|(?<!\\)\$\$|\\begin\{" + self.MATH_ENVS + r"\}")
        self.rx_math_end = {1: re.compile(r"\\\]"), 2: re.compile(r"(?<!\\)\$\$"),
                            3: re.compile(r"\\end\{" + self.MATH_ENVS + r"\}")}

    def update_colors(self):
        c = theme.color
        self.f_cmd = _fmt(c("tex_cmd"))
        self.f_section = _fmt(c("tex_section"), bold=True)
        self.f_env = _fmt(c("tex_env"), bold=True)
        self.f_brace = _fmt(c("tex_brace"))
        self.f_math = _fmt(c("tex_math"))
        self.f_comment = _fmt(c("tex_comment"), italic=True)
        self.f_arg = _fmt(c("tex_arg"))

    def highlightBlock(self, text):
        n = len(text)
        for m in self.rx_cmd.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), self.f_cmd)
        for m in re.finditer(r"[{}\[\]]", text):
            self.setFormat(m.start(), 1, self.f_brace)
        for m in self.rx_section.finditer(text):
            self.setFormat(m.start(), n - m.start(), self.f_section)
        for m in self.rx_ref.finditer(text):
            self.setFormat(m.start(3), len(m.group(3)), self.f_arg)
        for m in self.rx_inline.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), self.f_math)
        # многострочная выключная математика
        state = self.previousBlockState()
        pos = 0
        while pos <= n:
            if state in (1, 2, 3):
                m = self.rx_math_end[state].search(text, pos)
                end = m.end() if m else n
                self.setFormat(pos, end - pos, self.f_math)
                if not m:
                    break
                state = 0
                pos = end
            else:
                m = self.rx_math_begin.search(text, pos)
                if not m:
                    state = 0
                    break
                s = m.group(0)
                state = 1 if s == "\\[" else 2 if s == "$$" else 3
                self.setFormat(m.start(), m.end() - m.start(), self.f_math)
                pos = m.end()
        self.setCurrentBlockState(state if state in (1, 2, 3) else 0)
        for m in self.rx_env.finditer(text):
            self.setFormat(m.start(), len(m.group(1)) + 1, self.f_cmd)
            self.setFormat(m.start(2), len(m.group(2)), self.f_env)
        for m in self.rx_comment.finditer(text):
            self.setFormat(m.start(), n - m.start(), self.f_comment)


# ====================================================================== редактор
class LatexEdit(PlainEdit):
    def __init__(self, tab, parent=None):
        super().__init__(parent)
        self.tab = tab
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.completer = QCompleter(self)
        self.completer.setWidget(self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchStartsWith)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.activated.connect(self._insert_completion)
        self._model = QStringListModel(self)
        self.completer.setModel(self._model)
        self._ctx = None  # ("cmd"|"env"|"ref"|"cite", начало префикса)

    # ------------------------------------------------ автодополнение
    def _context(self):
        c = self.textCursor()
        line = c.block().text()[:c.positionInBlock()]
        m = re.search(r"\\begin\{([A-Za-z*]*)$", line)
        if m:
            return "env", m.group(1)
        m = re.search(r"\\(?:ref|eqref|pageref|autoref|cref)\{([^}]*)$", line)
        if m:
            return "ref", m.group(1)
        m = re.search(r"\\(?:cite[pt]?|nocite)\{(?:[^}]*,)?([^},]*)$", line)
        if m:
            return "cite", m.group(1)
        m = re.search(r"\\([A-Za-z]*)$", line)
        if m:
            return "cmd", m.group(1)
        return None, ""

    def _update_completion(self, force=False):
        kind, prefix = self._context()
        if kind is None or (kind == "cmd" and len(prefix) < 2 and not force):
            self.completer.popup().hide()
            return
        words = {"cmd": COMMANDS, "env": ENVIRONMENTS, "ref": self.tab.project_labels(),
                 "cite": self.tab.project_cite_keys()}[kind]
        self._ctx = (kind, prefix)
        self._model.setStringList(words)
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() == 0 or (
                self.completer.completionCount() == 1 and self.completer.currentCompletion() == prefix and not force):
            self.completer.popup().hide()
            return
        rect = self.cursorRect()
        rect.setWidth(self.completer.popup().sizeHintForColumn(0) + 30)
        self.completer.complete(rect)
        self.completer.popup().setCurrentIndex(self.completer.completionModel().index(0, 0))

    def _insert_completion(self, word):
        kind, prefix = self._ctx or (None, "")
        c = self.textCursor()
        c.beginEditBlock()
        c.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, len(prefix))
        if kind == "env":
            indent = re.match(r"\s*", c.block().text()).group(0)
            c.insertText(word + "}\n" + indent + "    \n" + indent + "\\end{" + word + "}")
            c.movePosition(QTextCursor.Up)
            c.movePosition(QTextCursor.EndOfLine)
        elif kind in ("ref", "cite"):
            c.insertText(word)
            nxt = self.document().characterAt(c.position())
            if nxt != "}":
                c.insertText("}")
        else:
            c.insertText(word)
            if word in ("begin", "end", "section", "subsection", "subsubsection", "chapter", "textbf",
                        "textit", "emph", "label", "ref", "eqref", "cite", "frac", "sqrt", "texttt",
                        "underline", "footnote", "caption", "includegraphics", "input", "include",
                        "usepackage", "title", "author", "mathbb", "mathcal", "mathbf", "mathrm", "text",
                        "href", "url", "frametitle"):
                c.insertText("{}")
                c.movePosition(QTextCursor.Left)
        c.endEditBlock()
        self.setTextCursor(c)
        if kind == "cmd" and word == "begin":
            QTimer.singleShot(0, lambda: self._update_completion(True))

    # ------------------------------------------------ клавиатура
    def keyPressEvent(self, e):
        popup = self.completer.popup()
        if popup.isVisible() and e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Escape,
                                             Qt.Key_Backtab):
            if e.key() == Qt.Key_Escape:
                popup.hide()
            else:
                idx = popup.currentIndex()
                if idx.isValid():
                    self.completer.activated.emit(idx.data())
                popup.hide()
            return
        k, mod, text = e.key(), e.modifiers(), e.text()
        c = self.textCursor()
        if k == Qt.Key_Space and mod & Qt.ControlModifier:
            self._update_completion(True)
            return
        if k == Qt.Key_Slash and mod & Qt.ControlModifier:
            self.toggle_comment()
            return
        if k == Qt.Key_Tab and not mod:
            if c.hasSelection():
                self.indent_lines(1)
            else:
                c.insertText("    ")
            return
        if k == Qt.Key_Backtab:
            self.indent_lines(-1)
            return
        if k in (Qt.Key_Return, Qt.Key_Enter) and not mod & Qt.ControlModifier:
            line = c.block().text()
            indent = re.match(r"[ \t]*", line).group(0)
            before = line[:c.positionInBlock()]
            m = re.search(r"\\begin\{([^}]+)\}(\[[^\]]*\])?(\{[^}]*\})?\s*$", before)
            rest = line[c.positionInBlock():]
            if m and not rest.strip() and not self._has_end(c.block(), m.group(1)):
                env = m.group(1)
                c.beginEditBlock()
                c.insertText("\n" + indent + "    \n" + indent + "\\end{" + env + "}")
                c.movePosition(QTextCursor.Up)
                c.movePosition(QTextCursor.EndOfLine)
                c.endEditBlock()
                self.setTextCursor(c)
                return
            c.insertText("\n" + indent)
            self.ensureCursorVisible()
            return
        if text == "{" and not c.hasSelection():
            nxt = self.document().characterAt(c.position())
            if not nxt or nxt.isspace() or nxt in "}])\u2029":
                c.insertText("{}")
                c.movePosition(QTextCursor.Left)
                self.setTextCursor(c)
                self._update_completion()
                return
        if text in ("{", "(", "[") and c.hasSelection():
            pair = {"{": "}", "(": ")", "[": "]"}[text]
            c.insertText(text + c.selectedText() + pair)
            return
        if text == "}" and self.document().characterAt(c.position()) == "}":
            c.movePosition(QTextCursor.Right)
            self.setTextCursor(c)
            return
        super().keyPressEvent(e)
        if text and (text.isalnum() or text in "\\{,*"):
            self._update_completion()
        elif k == Qt.Key_Backspace:
            if popup.isVisible():
                self._update_completion()
        else:
            popup.hide()

    def _has_end(self, block, env):
        depth = 0
        b = block.next()
        n = 0
        while b.isValid() and n < 400:
            t = b.text()
            depth += t.count("\\begin{" + env + "}")
            if "\\end{" + env + "}" in t:
                if depth == 0:
                    return True
                depth -= 1
            b = b.next()
            n += 1
        return False

    def _line_range(self):
        c = self.textCursor()
        doc = self.document()
        first = doc.findBlock(c.selectionStart())
        last = doc.findBlock(c.selectionEnd() - (1 if c.hasSelection() and c.selectionEnd() > c.selectionStart() and
                                                 doc.findBlock(c.selectionEnd()).position() == c.selectionEnd() else 0))
        blocks = []
        b = first
        while b.isValid():
            blocks.append(b)
            if b == last:
                break
            b = b.next()
        return blocks

    def indent_lines(self, d):
        blocks = self._line_range()
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for b in blocks:
            c.setPosition(b.position())
            if d > 0:
                c.insertText("    ")
            else:
                t = b.text()
                n = len(t) - len(t.lstrip(" "))
                n = min(n, 4) if n else (1 if t.startswith("\t") else 0)
                if n:
                    c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, n)
                    c.removeSelectedText()
        c.endEditBlock()

    def toggle_comment(self):
        blocks = self._line_range()
        uncomment = all(b.text().lstrip().startswith("%") or not b.text().strip() for b in blocks)
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for b in blocks:
            t = b.text()
            if not t.strip():
                continue
            if uncomment:
                i = t.index("%")
                c.setPosition(b.position() + i)
                c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 2 if t[i + 1:i + 2] == " " else 1)
                c.removeSelectedText()
            else:
                c.setPosition(b.position())
                c.insertText("% ")
        c.endEditBlock()

    def wrap_selection(self, before, after):
        c = self.textCursor()
        text = c.selectedText()
        c.insertText(before + text + after)
        if not text:
            c.movePosition(QTextCursor.Left, QTextCursor.MoveAnchor, len(after))
            self.setTextCursor(c)

    def insert_snippet(self, snippet):
        c = self.textCursor()
        sel = c.selectedText()
        pos = snippet.index("|") if "|" in snippet else len(snippet)
        text = snippet.replace("|", sel, 1)
        start = c.selectionStart()
        c.insertText(text)
        c.setPosition(start + pos + len(sel))
        self.setTextCursor(c)
        self.setFocus()

    def go_to_line(self, line, column=0):
        b = self.document().findBlockByNumber(max(0, line - 1))
        if not b.isValid():
            return
        c = QTextCursor(b)
        c.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, min(column, len(b.text())))
        self.setTextCursor(c)
        self.centerCursor()
        self.setFocus()


# ====================================================================== SyncTeX
class SyncTex:
    RX = re.compile(r"^[\[(hvxkg$](\d+),(\d+)(?:,-?\d+)?:(-?\d+),(-?\d+)")

    def __init__(self, path, base_dir):
        self.inputs, self.pages = {}, {}
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rb") as f:
            text = f.read().decode("utf-8", errors="replace")
        unit, xo, yo, cur = 1.0, 0.0, 0.0, None
        for line in text.splitlines():
            if not line:
                continue
            c0 = line[0]
            if line.startswith("Input:"):
                tag, _, p = line[6:].partition(":")
                if p:
                    p = os.path.normpath(os.path.join(base_dir, p)) if not os.path.isabs(p) else os.path.normpath(p)
                    self.inputs[int(tag)] = p
            elif line.startswith("Unit:"):
                unit = float(line[5:] or 1)
            elif line.startswith("X Offset:"):
                xo = float(line[9:] or 0)
            elif line.startswith("Y Offset:"):
                yo = float(line[9:] or 0)
            elif c0 == "{":
                try:
                    cur = int(line[1:]) - 1
                    self.pages.setdefault(cur, [])
                except ValueError:
                    pass
            elif cur is not None and c0 in "[(hvxkg$":
                m = self.RX.match(line)
                if m:
                    tag, ln, x, y = (int(v) for v in m.groups())
                    k = unit / 65781.76
                    self.pages[cur].append((tag, ln, x * k + xo * k, y * k + yo * k))

    def reverse(self, page, x, y):
        """PDF -> (файл, строка)."""
        best, bd = None, None
        for tag, ln, rx, ry in self.pages.get(page, []):
            if tag not in self.inputs:
                continue
            d = (rx - x) ** 2 * 0.3 + (ry - y) ** 2 * 3 if ry >= y - 4 else (rx - x) ** 2 + (ry - y) ** 2 * 12
            if bd is None or d < bd:
                best, bd = (self.inputs[tag], ln), d
        return best

    def forward(self, path, line):
        """(файл, строка) -> (страница, x, y)."""
        path = os.path.normcase(os.path.normpath(path))
        tags = {t for t, p in self.inputs.items() if os.path.normcase(p) == path}
        if not tags:
            return None
        best, bl = None, None
        for page, recs in self.pages.items():
            for tag, ln, x, y in recs:
                if tag in tags and ln <= line and (bl is None or ln > bl or (ln == bl and page < best[0])):
                    best, bl = (page, x, y), ln
        return best


# ====================================================================== просмотр PDF
class _PageLabel(QLabel):
    def __init__(self, preview, index):
        super().__init__()
        self.preview = preview
        self.index = index
        self.marker = None
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background:white")

    def mouseDoubleClickEvent(self, e):
        s = self.preview.scale
        self.preview.doubleClicked.emit(self.index, e.position().x() / s, e.position().y() / s)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.marker is not None:
            p = QPainter(self)
            p.setPen(QPen(QColor(229, 57, 53, 200), 2))
            p.setBrush(QColor(229, 57, 53, 40))
            x, y = self.marker
            p.drawRect(QRectF(4, y - 14, self.width() - 8, 20))


class PdfPreview(QScrollArea):
    doubleClicked = Signal(int, float, float)

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.update_theme()
        self.inner = QWidget()
        self.inner.setObjectName("pages")
        self.vbox = QVBoxLayout(self.inner)
        self.vbox.setSpacing(10)
        self.vbox.setContentsMargins(10, 10, 10, 10)
        self.vbox.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.setWidget(self.inner)
        self.doc = None
        self.labels = []
        self.zoom = 1.0  # множитель к «по ширине»
        self.scale = 1.0
        self._rendered = {}
        self.placeholder = QLabel(_t("PDF появится здесь после компиляции (F5 или «▶ Компилировать»)."))
        self.placeholder.setStyleSheet("color:#ddd; font-size:14px; padding:40px")
        self.vbox.addWidget(self.placeholder)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._render_visible)
        self.verticalScrollBar().valueChanged.connect(lambda _: self._timer.start(30))

    def update_theme(self):
        bg = theme.color("pdf_bg")
        self.setStyleSheet(f"QScrollArea{{background:{bg}}} #pages{{background:{bg}}}")

    def load(self, path):
        sb = self.verticalScrollBar()
        ratio = sb.value() / max(1, sb.maximum()) if sb.maximum() else 0
        with open(path, "rb") as f:
            data = f.read()  # не держим файл открытым — иначе компилятор не сможет его перезаписать
        if self.doc is not None:
            self.doc.close()
        self.doc = pdfengine.open_document(data=data)
        self.placeholder.hide()
        for lb in self.labels:
            lb.deleteLater()
        self.labels = []
        for i in range(len(self.doc)):
            lb = _PageLabel(self, i)
            self.vbox.addWidget(lb)
            self.labels.append(lb)
        self._relayout()
        QTimer.singleShot(0, lambda: sb.setValue(int(ratio * sb.maximum())))

    def _alive(self):
        """Документ открыт и не пуст (после закрытия вкладки таймеры ещё могут сработать — KL-020)."""
        return self.doc is not None and not self.doc.is_closed and len(self.doc) > 0

    def _relayout(self):
        if not self._alive():
            return
        avail = max(200, self.viewport().width() - 30)
        w0 = self.doc[0].rect.width
        self.scale = avail / w0 * self.zoom
        self._rendered = {}
        for i, lb in enumerate(self.labels):
            r = self.doc[i].rect
            lb.setFixedSize(int(r.width * self.scale), int(r.height * self.scale))
            lb.clear()
        self._timer.start(10)

    def _render_visible(self):
        if not self._alive():
            return
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        dpr = self.devicePixelRatioF()
        for i, lb in enumerate(self.labels):
            y = lb.y()
            if y + lb.height() < top - 400 or y > bottom + 400 or self._rendered.get(i) == self.scale:
                continue
            samples, w, h, stride = pdfengine.render_rgb(self.doc[i], self.scale, dpr)
            img = QImage(samples, w, h, stride, QImage.Format_RGB888).copy()
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(dpr)
            lb.setPixmap(pm)
            self._rendered[i] = self.scale

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._alive():
            QTimer.singleShot(0, self._relayout)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.set_zoom(self.zoom * (1.15 if e.angleDelta().y() > 0 else 1 / 1.15))
            return
        super().wheelEvent(e)

    def set_zoom(self, z):
        self.zoom = max(0.3, min(4.0, z))
        self._relayout()

    def show_location(self, page, x, y):
        if not (0 <= page < len(self.labels)):
            return
        lb = self.labels[page]
        for other in self.labels:
            other.marker = None
        lb.marker = (x * self.scale, y * self.scale)
        self.verticalScrollBar().setValue(int(lb.y() + y * self.scale - self.viewport().height() / 3))
        lb.update()
        QTimer.singleShot(1800, lambda: (setattr(lb, "marker", None), lb.update()))


# ====================================================================== диалог нового документа
class NewLatexDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Новый документ LaTeX"))
        lay = QFormLayout(self)
        self.tpl = QComboBox()
        self.tpl.addItems(list(TEMPLATES))
        lay.addRow(_t("Шаблон:"), self.tpl)
        self.title = QLineEdit(_t("Новый документ"))
        lay.addRow(_t("Название:"), self.title)
        self.author = QLineEdit(settings().value("author", os.environ.get("USERNAME", "")))
        lay.addRow(_t("Автор:"), self.author)
        lay.addRow(QLabel(_t("<small>Документ сохраняется в отдельную папку проекта — там же появятся PDF<br>"
                          "и можно хранить картинки, .bib и другие файлы.</small>")))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def text(self):
        t = TEMPLATES[self.tpl.currentText()]
        t = re.sub(r"\\title\{[^}]*\}", lambda m: "\\title{" + self.title.text().replace("\\", "") + "}", t, 1)
        t = re.sub(r"\\author\{[^}]*\}", lambda m: "\\author{" + self.author.text().replace("\\", "") + "}", t, 1)
        return t


# ====================================================================== вкладка
class LatexTab(TextDocTab):
    def __init__(self, main, path=None):
        self.files = {}  # путь (normcase) -> {"path", "doc", "newline"}
        self.current = None
        self.main_file = None
        self.process = None
        self.synctex = None
        self.pdf_path = None
        self._pdf_mtime = None
        self._compile_started = 0
        self._queued = False
        super().__init__(main, path, rich=False)
        self.editor.cursorPositionChanged.connect(self.statusChanged)
        # раскладка: [файлы | редактор + журнал | PDF]
        lay = self.layout()
        lay.removeWidget(self.editor)
        self.split = QSplitter(Qt.Horizontal)
        lay.addWidget(self.split, 1)
        files_w = QWidget()
        fl = QVBoxLayout(files_w)
        fl.setContentsMargins(2, 2, 2, 2)
        fl.addWidget(QLabel(_t("<b>Файлы проекта</b>")))
        self.file_list = QListWidget()
        self.file_list.itemDoubleClicked.connect(self._file_activated)
        self.file_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.file_list.customContextMenuRequested.connect(self._file_menu)
        fl.addWidget(self.file_list)
        row = QHBoxLayout()
        for text, slot in ((_t("＋ Файл"), self.new_project_file), ("⟳", self.refresh_files)):
            b = QToolButton()
            b.setText(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        fl.addLayout(row)
        self.files_panel = files_w
        self.split.addWidget(files_w)
        left = QSplitter(Qt.Vertical)
        left.addWidget(self.editor)
        self.log_tabs = QTabWidget()
        self.errors = QListWidget()
        self.errors.itemClicked.connect(self._error_clicked)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        self.log_tabs.addTab(self.errors, _t("Ошибки и предупреждения"))
        self.log_tabs.addTab(self.log, _t("Полный журнал"))
        left.addWidget(self.log_tabs)
        left.setSizes([700, 140])
        self.split.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        ptb = QToolBar()
        ptb.addAction("−", lambda: self.preview.set_zoom(self.preview.zoom / 1.15)).setToolTip(_t("Уменьшить (Ctrl+колесо)"))
        ptb.addAction(_t("По ширине"), lambda: self.preview.set_zoom(1.0))
        ptb.addAction("+", lambda: self.preview.set_zoom(self.preview.zoom * 1.15)).setToolTip(_t("Увеличить"))
        ptb.addSeparator()
        ptb.addAction(_t("⇠ К исходнику"), self.sync_from_pdf_center).setToolTip(
            _t("Двойной щелчок по PDF — переход к строке исходника"))
        ptb.addAction(_t("Открыть PDF во вкладке"), self.open_pdf_tab)
        ptb.addAction(_t("Сохранить PDF как…"), self.save_pdf_as)
        rl.addWidget(ptb)
        REGISTRY.register("latex.preview", ptb, self)
        self.preview = PdfPreview()
        self.preview.doubleClicked.connect(self.sync_reverse)
        rl.addWidget(self.preview)
        self.split.addWidget(right)
        self.split.setStretchFactor(1, 1)
        self.split.setStretchFactor(2, 1)
        self.split.setSizes([160, 620, 620])
        self.files_panel.setVisible(settings().value("latex/files", True, type=bool))
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(lambda: self.compile(auto=True))

    # ------------------------------------------------ создание
    def _make_editor(self):
        return LatexEdit(self)

    def toolbar_kind(self):
        return "latex"

    def refresh_theme(self):
        super().refresh_theme()
        self.preview.update_theme()
        for info in self.files.values():
            for h in info["doc"].findChildren(LatexHighlighter):
                h.update_colors()
                h.rehighlight()

    @classmethod
    def open_file(cls, main, path):
        tab = cls(main, os.path.abspath(path))
        tab._add_file(tab.path)
        tab._switch(tab.path)
        tab.main_file = tab._detect_main(tab.path)
        tab.refresh_files()
        tab._load_existing_pdf()
        return tab

    @classmethod
    def new_document(cls, main, rich=False):
        d = NewLatexDialog(main)
        if not d.exec():
            return None
        folder = QFileDialog.getExistingDirectory(main, _t("Папка для нового проекта LaTeX (лучше пустая)"),
                                                  settings().value("last_dir", ""))
        if not folder:
            return None
        path = os.path.join(folder, "main.tex")
        if os.path.exists(path) and QMessageBox.question(
                main, APP_NAME, _t(f"Файл {path} уже существует. Перезаписать?")) != QMessageBox.Yes:
            return None
        officeio.write_text(path, d.text(), "utf-8", "\n")
        settings().setValue("author", d.author.text())
        return cls.open_file(main, path)

    def _build_plain_toolbar(self):
        tb = self.toolbar
        self.a_compile = self._act(_t("▶ Компилировать"), _t("Собрать PDF (файлы сохраняются автоматически)"),
                                   lambda: self.compile(), "F5")
        f = self.a_compile.font()
        f.setBold(True)
        self.a_compile.setFont(f)
        a2 = QAction(self)
        a2.setShortcut(QKeySequence("Ctrl+Return"))
        a2.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        a2.triggered.connect(lambda: self.compile())
        self.addAction(a2)
        self.a_stop = self._act("■", _t("Остановить компиляцию"), self.stop)
        self.a_stop.setEnabled(False)
        self.auto_cb = QCheckBox(_t("Автокомпиляция"))
        self.auto_cb.setToolTip(_t("Пересобирать PDF через 2 секунды после остановки ввода"))
        self.auto_cb.setChecked(settings().value("latex/auto", False, type=bool))
        self.auto_cb.toggled.connect(lambda on: settings().setValue("latex/auto", on))
        tb.addWidget(self.auto_cb)
        tb.addWidget(QLabel(_t("  Движок: ")))
        self.engine = QComboBox()
        for name, key in available_engines():
            self.engine.addItem(name, key)
        k = self.engine.findData(settings().value("latex/engine", "tectonic"))
        self.engine.setCurrentIndex(max(0, k))
        self.engine.activated.connect(lambda i: settings().setValue("latex/engine", self.engine.itemData(i)))
        tb.addWidget(self.engine)
        tb.addSeparator()
        ins = QToolButton()
        ins.setText(_t("Вставить"))
        ins.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(ins)
        for name, snip in SNIPPETS:
            if name is None:
                m.addSeparator()
            else:
                m.addAction(name, lambda s=snip: self.editor.insert_snippet(s))
        ins.setMenu(m)
        tb.addWidget(ins)
        sym = QToolButton()
        sym.setText(_t("Σ Символы"))
        sym.setPopupMode(QToolButton.InstantPopup)
        sm = QMenu(sym)
        for s in SYMBOLS:
            ch, cmd = s.split(" ", 1)
            sm.addAction(f"{ch}    {cmd}", lambda c=cmd: self.editor.insert_snippet(c.replace("{}", "{|}") if "{}" in c else c + " "))
        sym.setMenu(sm)
        tb.addWidget(sym)
        self._act("B", _t("Полужирный \\textbf"), lambda: self.editor.wrap_selection("\\textbf{", "}"), "Ctrl+B")
        self._act("I", _t("Курсив \\textit"), lambda: self.editor.wrap_selection("\\textit{", "}"), "Ctrl+I")
        self._act("%", _t("Закомментировать / раскомментировать"), lambda: self.editor.toggle_comment(), "Ctrl+/")
        tb.addSeparator()
        self._act("⇢ PDF", _t("Показать текущую строку в PDF"), self.sync_forward, "Ctrl+Shift+J")
        a = self._act(_t("Файлы"), _t("Панель файлов проекта"), self._toggle_files, None, True)
        a.setChecked(settings().value("latex/files", True, type=bool))
        self._act(_t("Главный файл…"), _t("Выбрать файл, который компилируется"), self.choose_main)

    def _toggle_files(self, on):
        self.files_panel.setVisible(on)
        settings().setValue("latex/files", on)

    # ------------------------------------------------ файлы проекта
    @property
    def project_dir(self):
        return os.path.dirname(self.main_file or self.path or "") or None

    def _key(self, p):
        return os.path.normcase(os.path.abspath(p))

    def _add_file(self, path):
        key = self._key(path)
        if key in self.files:
            return self.files[key]
        text, enc, nl = officeio.read_text(path)
        doc = QTextDocument(self)
        doc.setDocumentLayout(QPlainTextDocumentLayout(doc))
        doc.setDefaultFont(self.editor.font())
        doc.setPlainText(text)
        doc.setModified(False)
        LatexHighlighter(doc)
        doc.modificationChanged.connect(self._recompute_modified)
        info = {"path": os.path.abspath(path), "doc": doc, "newline": nl, "disk": DiskVersion()}
        info["disk"].remember(path)
        self.files[key] = info
        return info

    def _switch(self, path):
        info = self._add_file(path)
        self.current = info["path"]
        self.editor.setDocument(info["doc"])
        self.editor._update_width()
        self.path = info["path"]
        self.disk = info["disk"]  # сверка с диском и полоса предупреждения — для текущего файла
        TextDocTab.sync_with_disk(self)
        self.modifiedChanged.emit(self.modified)
        self._mark_current()
        self.statusChanged.emit()

    def _recompute_modified(self, *_):
        self.set_modified(any(f["doc"].isModified() for f in self.files.values()))

    def set_modified(self, m):
        m = any(f["doc"].isModified() for f in self.files.values()) if self.files else m
        if m != self.modified:
            self.modified = m
            self.modifiedChanged.emit(m)

    def _detect_main(self, path):
        def has_dc(p):
            try:
                with open(p, "rb") as f:
                    return b"\\documentclass" in f.read(200000)
            except OSError:
                return False
        if path.lower().endswith(".tex") and has_dc(path):
            return path
        folder = os.path.dirname(path)
        for name in ["main.tex"] + sorted(os.listdir(folder)):
            p = os.path.join(folder, name)
            if name.lower().endswith(".tex") and os.path.isfile(p) and has_dc(p):
                return p
        return path

    def refresh_files(self):
        self.file_list.clear()
        d = self.project_dir
        if not d or not os.path.isdir(d):
            return
        entries = []
        for root, dirs, names in os.walk(d):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("__pycache__",)]
            if root.count(os.sep) - d.count(os.sep) > 2:
                continue
            for n in names:
                ext = os.path.splitext(n)[1].lower()
                if ext in TEXT_PROJECT_EXTS or ext in IMAGE_EXTS:
                    entries.append(os.path.join(root, n))
        main_key = self._key(self.main_file) if self.main_file else None
        for p in sorted(entries, key=lambda p: (os.path.splitext(p)[1].lower() not in LATEX_EXTS, p.lower())):
            rel = os.path.relpath(p, d)
            ext = os.path.splitext(p)[1].lower()
            icon = "📄" if ext in TEXT_PROJECT_EXTS else "🖼"
            it = QListWidgetItem(f"{icon} {rel}" + ("   ★" if self._key(p) == main_key else ""))
            it.setData(Qt.UserRole, p)
            it.setToolTip(_t("Главный файл (компилируется)") if self._key(p) == main_key else p)
            self.file_list.addItem(it)
        self._mark_current()

    def _mark_current(self):
        for k in range(self.file_list.count()):
            it = self.file_list.item(k)
            f = it.font()
            f.setBold(self.current is not None and self._key(it.data(Qt.UserRole)) == self._key(self.current))
            it.setFont(f)

    def _file_activated(self, it):
        p = it.data(Qt.UserRole)
        ext = os.path.splitext(p)[1].lower()
        if ext in TEXT_PROJECT_EXTS:
            self._switch(p)
            self.editor.setFocus()
        else:
            self.main.open_path(p)

    def _file_menu(self, pos):
        it = self.file_list.itemAt(pos)
        m = QMenu(self)
        if it:
            p = it.data(Qt.UserRole)
            if p.lower().endswith(".tex"):
                m.addAction(_t("Сделать главным"), lambda: self._set_main(p))
            m.addAction(_t("Открыть"), lambda: self._file_activated(it))
            m.addAction(_t("Показать в проводнике"), lambda: QProcess.startDetached("explorer", ["/select,", os.path.normpath(p)]))
            m.addSeparator()
        m.addAction(_t("Новый файл…"), self.new_project_file)
        m.addAction(_t("Добавить файлы в проект…"), self.add_project_files)
        m.addAction(_t("Обновить список"), self.refresh_files)
        m.exec(self.file_list.mapToGlobal(pos))

    def _set_main(self, p):
        self.main_file = p
        self.refresh_files()
        self._load_existing_pdf()

    def choose_main(self):
        d = self.project_dir
        p, _ = QFileDialog.getOpenFileName(self, _t("Главный файл"), d or "", "LaTeX (*.tex)")
        if p:
            self._set_main(p)

    def new_project_file(self):
        d = self.project_dir
        if not d:
            return
        name, ok = QInputDialog.getText(self, _t("Новый файл"), _t("Имя файла (например chapter1.tex или refs.bib):"))
        if not ok or not name.strip():
            return
        p = os.path.join(d, name.strip())
        if os.path.exists(p):
            QMessageBox.warning(self, APP_NAME, _t("Такой файл уже есть."))
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        officeio.write_text(p, "", "utf-8", "\n")
        self.refresh_files()
        self._switch(p)

    def add_project_files(self):
        d = self.project_dir
        paths, _ = QFileDialog.getOpenFileNames(self, _t("Добавить файлы в проект"), "")
        for p in paths:
            try:
                shutil.copy2(p, os.path.join(d, os.path.basename(p)))
            except shutil.SameFileError:
                pass
        self.refresh_files()

    def project_labels(self):
        return sorted(set(self._scan(r"\\label\{([^}]+)\}", (".tex",))))

    def project_cite_keys(self):
        keys = self._scan(r"@\w+\s*\{\s*([^,\s]+)\s*,", (".bib",))
        keys += self._scan(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}", (".tex",))
        return sorted(set(keys))

    def _scan(self, rx, exts):
        out = []
        seen = set()
        for info in self.files.values():
            if info["path"].lower().endswith(exts):
                out += re.findall(rx, info["doc"].toPlainText())
                seen.add(self._key(info["path"]))
        d = self.project_dir
        if d and os.path.isdir(d):
            for n in os.listdir(d):
                p = os.path.join(d, n)
                if n.lower().endswith(exts) and self._key(p) not in seen:
                    try:
                        out += re.findall(rx, officeio.read_text(p)[0])
                    except OSError:
                        pass
        return out

    # ------------------------------------------------ сохранение
    @property
    def title(self):
        name = os.path.basename(self.main_file or self.path or _t("Новый.tex"))
        return ("*" if self.modified else "") + name

    def save(self, auto=False):
        """Сохранить изменённые файлы проекта. Файл, изменённый на диске другой программой, при
        автосохранении не перезаписывается, при ручном сохранении — только с подтверждения."""
        ok = True
        conflicts = [i for i in self.files.values() if i["doc"].isModified() and i["disk"].check() != SAME]
        if conflicts and not auto:
            names = ", ".join(os.path.basename(i["path"]) for i in conflicts)
            r = QMessageBox.question(self, APP_NAME, _t(f"Файлы изменены на диске другой программой: {names}.\n\n"
                                                         "Да — сохранить ваши версии поверх них; "
                                                         "Нет — эти файлы не сохранять."))
            if r == QMessageBox.Yes:
                for i in conflicts:
                    i["disk"].acknowledge()
                conflicts = []
        skip = {id(i) for i in conflicts}
        for info in self.files.values():
            if info["doc"].isModified() and id(info) not in skip:
                try:
                    officeio.write_text(info["path"], info["doc"].toPlainText(), "utf-8", info["newline"])
                    info["doc"].setModified(False)
                    info["disk"].remember(info["path"])
                except OSError as e:
                    QMessageBox.critical(self, APP_NAME, _t(f"Ошибка сохранения {info['path']}:\n{e}"))
                    ok = False
        self._recompute_modified()
        return ok and not conflicts

    def disk_conflict(self):
        return any(i["doc"].isModified() and i["disk"].check() != SAME for i in self.files.values())

    def sync_with_disk(self):
        """Файлы проекта без правок, изменённые на диске, перечитываются; для текущего файла при
        конфликте показывается предупреждение."""
        reloaded = False
        for info in list(self.files.values()):
            if info["path"] == self.current or info["doc"].isModified():
                continue
            if info["disk"].check() == CHANGED:
                try:
                    text, _enc, nl = officeio.read_text(info["path"])
                except OSError:
                    continue
                replace_text_minimal(info["doc"], text)
                info["newline"] = nl
                info["doc"].setModified(False)
                info["disk"].remember(info["path"])
                reloaded = True
        state = TextDocTab.sync_with_disk(self)
        return "reloaded" if reloaded and state == SAME else state

    def reload_from_disk(self):
        super().reload_from_disk()
        cur = self.files.get(self._key(self.current)) if self.current else None
        if cur is not None:
            cur["newline"] = self.newline

    def save_as(self):
        cur = self.files.get(self._key(self.current)) if self.current else None
        if not cur:
            return False
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить файл как"), cur["path"],
                                              _t("LaTeX (*.tex);;BibTeX (*.bib);;Все файлы (*.*)"))
        if not path:
            return False
        officeio.write_text(path, cur["doc"].toPlainText(), "utf-8", cur["newline"])
        was_main = self.main_file and self._key(self.main_file) == self._key(cur["path"])
        self._switch(path)
        if was_main:
            self.main_file = path
        self.refresh_files()
        return True

    # ------------------------------------------------ компиляция
    def compile(self, auto=False):
        if self.process is not None:
            self._queued = True
            return
        if not self.main_file:
            return
        self.save(auto=auto)  # автокомпиляция не спрашивает: изменённые на диске файлы не перезаписываются
        self.main.record_history(self, "auto")
        engine = self.engine.currentData()
        main = self.main_file
        folder = os.path.dirname(main)
        if engine == "tectonic":
            exe = find_tectonic()
            if not exe:
                if auto or not self._download_tectonic():
                    return
                exe = find_tectonic()
            args = [exe, "-X", "compile", "--synctex", "--keep-logs", os.path.basename(main)]
        else:
            if engine.startswith("latexmk"):
                exe = shutil.which("latexmk")
                mode = "-xelatex" if "XeLaTeX" in engine else "-pdf"
                args = [exe, mode, "-synctex=1", "-interaction=nonstopmode", "-file-line-error", os.path.basename(main)]
            else:
                exe = shutil.which({"pdfLaTeX": "pdflatex", "XeLaTeX": "xelatex", "LuaLaTeX": "lualatex"}[engine])
                args = [exe, "-synctex=1", "-interaction=nonstopmode", "-file-line-error", os.path.basename(main)]
        self.log.setPlainText(f"$ {' '.join(os.path.basename(a) if k == 0 else a for k, a in enumerate(args))}\n")
        if engine == "tectonic" and not (data_dir() / "tools" / ".tectonic_used").exists():
            self.log.appendPlainText(_t("Первая компиляция: Tectonic скачивает нужные пакеты LaTeX из интернета, "
                                     "это может занять 1–3 минуты…\n"))
        self.process = QProcess(self)
        self.process.setWorkingDirectory(folder)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._proc_error)
        self._compile_started = time.time()
        self._out = []
        self.a_compile.setText(_t("⏳ Компиляция…"))
        self.a_stop.setEnabled(True)
        self.statusChanged.emit()
        self.process.start(args[0], args[1:])

    def _proc_error(self, err):
        if err == QProcess.FailedToStart:
            self.log.appendPlainText(_t("Не удалось запустить компилятор."))
            self._cleanup_process()

    def _read_output(self):
        data = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._out.append(data)
        self.log.moveCursor(QTextCursor.End)
        self.log.insertPlainText(data)
        self.log.moveCursor(QTextCursor.End)

    def stop(self):
        if self.process:
            self.process.kill()

    def _cleanup_process(self):
        if self.process:
            self.process.deleteLater()
        self.process = None
        self.a_compile.setText(_t("▶ Компилировать"))
        self.a_stop.setEnabled(False)
        self.statusChanged.emit()

    def _finished(self, code, status):
        elapsed = time.time() - self._compile_started
        output = "".join(self._out)
        self._cleanup_process()
        base = os.path.splitext(self.main_file)[0]
        log_text = output
        if os.path.exists(base + ".log"):
            try:
                with open(base + ".log", "rb") as f:
                    log_text = output + "\n" + f.read().decode("utf-8", errors="replace")
            except OSError:
                pass
        problems = self._parse_problems(log_text)
        self.errors.clear()
        n_err = 0
        for kind, file, line, msg in problems:
            icon = "⛔" if kind == "error" else "⚠"
            n_err += kind == "error"
            where = f"{os.path.basename(file) if file else ''}{':' + str(line) if line else ''}"
            it = QListWidgetItem(f"{icon} {where}  {msg}")
            it.setData(Qt.UserRole, (file, line))
            it.setForeground(theme.qcolor("error" if kind == "error" else "warning"))
            self.errors.addItem(it)
        ok = code == 0
        if ok and self.engine.currentData() == "tectonic":
            (data_dir() / "tools").mkdir(exist_ok=True)
            (data_dir() / "tools" / ".tectonic_used").touch()
        pdf = base + ".pdf"
        if os.path.exists(pdf) and os.path.getmtime(pdf) >= self._compile_started - 1:
            self._show_pdf(pdf)
        msg = (_t(f"Готово за {elapsed:.1f} с") if ok else _t(f"Ошибка компиляции ({n_err} ош.)")) + \
              (_t(f", предупреждений: {len(problems) - n_err}") if len(problems) > n_err else "")
        self.main.status.showMessage(msg, 6000)
        self.errors.insertItem(0, QListWidgetItem(("✅ " if ok else "❌ ") + msg))
        if not ok:
            self.log_tabs.setCurrentWidget(self.errors)
        if self._queued:
            self._queued = False
            QTimer.singleShot(100, self.compile)

    def _parse_problems(self, text):
        out, seen = [], set()
        lines = text.splitlines()
        folder = self.project_dir or ""
        for i, line in enumerate(lines):
            m = re.match(r"^(error|warning):\s*(?:(.+?\.\w+):(\d+):\s*)?(.*)$", line)
            if m:
                kind = m.group(1)
                file = os.path.join(folder, m.group(2)) if m.group(2) else None
                item = (kind, file, int(m.group(3)) if m.group(3) else None, m.group(4).strip())
            else:
                m = re.match(r"^(?:\./)?([^:\s][^:]*?\.(?:tex|sty|cls|bib)):(\d+):\s*(.*)$", line)
                if m:
                    item = ("error", os.path.join(folder, m.group(1)), int(m.group(2)), m.group(3).strip())
                elif line.startswith("! "):
                    ln = None
                    for nxt in lines[i + 1:i + 12]:
                        mm = re.match(r"^l\.(\d+)", nxt)
                        if mm:
                            ln = int(mm.group(1))
                            break
                    item = ("error", self.main_file, ln, line[2:].strip())
                else:
                    mm = re.search(r"(LaTeX|Package \w+) Warning: (.*?)(?: on input line (\d+))?\.?$", line)
                    if not mm:
                        continue
                    item = ("warning", self.main_file if mm.group(3) else None,
                            int(mm.group(3)) if mm.group(3) else None, mm.group(2).strip())
            key = (item[0], item[2], item[3].rstrip(".")[:60])
            if key in seen or not item[3] or item[3].startswith(("the XeTeX engine had", "halted on",
                                                                 "something bad happened")):
                continue
            seen.add(key)
            out.append(item)
        out.sort(key=lambda x: x[0] != "error")
        return out

    def _error_clicked(self, it):
        data = it.data(Qt.UserRole)
        if not data:
            return
        file, line = data
        if file and os.path.exists(file) and os.path.splitext(file)[1].lower() in TEXT_PROJECT_EXTS:
            self._switch(file)
        if line:
            self.editor.go_to_line(line)

    def _show_pdf(self, pdf):
        self.pdf_path = pdf
        try:
            self.preview.load(pdf)
        except Exception as e:
            self.log.appendPlainText(_t(f"Не удалось показать PDF: {e}"))
            return
        st = os.path.splitext(pdf)[0] + ".synctex.gz"
        if not os.path.exists(st):
            st = os.path.splitext(pdf)[0] + ".synctex"
        self.synctex = None
        if os.path.exists(st):
            try:
                self.synctex = SyncTex(st, os.path.dirname(pdf))
            except Exception:
                self.synctex = None

    def _load_existing_pdf(self):
        if self.main_file:
            pdf = os.path.splitext(self.main_file)[0] + ".pdf"
            if os.path.exists(pdf):
                self._show_pdf(pdf)

    def _text_changed(self):
        super()._text_changed()
        if getattr(self, "auto_cb", None) is not None and self.auto_cb.isChecked():
            self._auto_timer.start(2000)

    def _download_tectonic(self):
        if QMessageBox.question(self, APP_NAME, _t("Для компиляции нужен компилятор LaTeX. Скачать Tectonic "
                                                "(около 25 МБ, один раз)?")) != QMessageBox.Yes:
            return False
        dest = data_dir() / "tools"
        dest.mkdir(exist_ok=True)
        result = {}

        asset = platform.tectonic_asset()

        def work():
            try:
                if asset is None:
                    raise RuntimeError(_t("Для этой системы нет готовой сборки Tectonic — установите LaTeX "
                                          "(TeX Live, MiKTeX) или Tectonic вручную."))
                url, kind = asset
                tmp = dest / ("tectonic." + kind)
                urllib.request.urlretrieve(url, tmp)
                platform.extract_archive(tmp, kind, dest)
                tmp.unlink()
                platform.make_executable(dest / platform.executable_name("tectonic"))
                result["ok"] = True
            except Exception as e:
                result["error"] = str(e)

        th = threading.Thread(target=work, daemon=True)
        th.start()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.main.status.showMessage(_t("Загрузка Tectonic…"))
        while th.is_alive():
            QApplication.processEvents()
            time.sleep(0.05)
        QApplication.restoreOverrideCursor()
        if not result.get("ok"):
            QMessageBox.critical(self, APP_NAME, _t(f"Не удалось скачать Tectonic:\n{result.get('error')}"))
            return False
        return True

    # ------------------------------------------------ SyncTeX
    def sync_reverse(self, page, x, y):
        if not self.synctex:
            self.main.status.showMessage(_t("Нет данных SyncTeX — перекомпилируйте документ."), 4000)
            return
        r = self.synctex.reverse(page, x, y)
        if not r:
            return
        file, line = r
        if not os.path.exists(file):
            return
        if self.current is None or self._key(file) != self._key(self.current):
            self._switch(file)
        self.editor.go_to_line(line)
        self.refresh_files() if self.file_list.count() == 0 else self._mark_current()

    def sync_from_pdf_center(self):
        p = self.preview
        if not p.labels:
            return
        mid = p.verticalScrollBar().value() + p.viewport().height() / 3
        for lb in p.labels:
            if lb.y() <= mid <= lb.y() + lb.height():
                self.sync_reverse(lb.index, lb.width() / 2 / p.scale, (mid - lb.y()) / p.scale)
                return

    def sync_forward(self):
        if not self.synctex or not self.current:
            self.main.status.showMessage(_t("Сначала скомпилируйте документ."), 4000)
            return
        r = self.synctex.forward(self.current, self.editor.textCursor().blockNumber() + 1)
        if r:
            self.preview.show_location(*r)

    # ------------------------------------------------ PDF
    def open_pdf_tab(self):
        if self.pdf_path and os.path.exists(self.pdf_path):
            self.main.open_path(self.pdf_path)
        else:
            QMessageBox.information(self, APP_NAME, _t("Сначала скомпилируйте документ (F5)."))

    def save_pdf_as(self):
        if not (self.pdf_path and os.path.exists(self.pdf_path)):
            QMessageBox.information(self, APP_NAME, _t("Сначала скомпилируйте документ (F5)."))
            return
        path, _ = QFileDialog.getSaveFileName(self, _t("Сохранить PDF как"), self.pdf_path, "PDF (*.pdf)")
        if path:
            self.export_pdf(path)
            self.main.status.showMessage(_t(f"PDF сохранён: {path}"), 5000)

    def export_pdf(self, path):
        if not (self.pdf_path and os.path.exists(self.pdf_path)):
            raise RuntimeError(_t("Документ ещё не скомпилирован — нажмите F5."))
        if os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.abspath(self.pdf_path)):
            shutil.copyfile(self.pdf_path, path)

    def print_doc(self):
        if self.pdf_path and os.path.exists(self.pdf_path):
            self.main.open_path(self.pdf_path)
            self.main.print_doc()
        else:
            QMessageBox.information(self, APP_NAME, _t("Сначала скомпилируйте документ (F5)."))

    def status_text(self):
        c = self.editor.textCursor()
        parts = [_t(f"Строка {c.blockNumber() + 1}, столбец {c.positionInBlock() + 1}"),
                 os.path.basename(self.current or ""),
                 _t("Главный: ") + os.path.basename(self.main_file or ""),
                 self.engine.currentText().split(" (")[0] if hasattr(self, "engine") else ""]
        if self.process is not None:
            parts.append(_t(f"Компиляция… {time.time() - self._compile_started:.0f} с"))
        return "   |   ".join(p for p in parts if p)

    def close_document(self):
        if self.process:
            self.process.kill()
            self.process.waitForFinished(2000)
        if self.preview.doc is not None:
            self.preview._timer.stop()
            self.preview.doc.close()
            self.preview.doc = None
        super().close_document()
