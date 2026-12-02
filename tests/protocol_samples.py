# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Синтетические документы в стиле протоколов Дикенократии (DKP-DEV-001.19, D-030).

Это не канонические тексты, а образцы с теми же особенностями: идентификаторы и версии, иерархия
разделов, таблицы, блоки кода, формулы (Unicode и LaTeX), ссылки, многоязычие ru/en/he и RTL.
Канонические тексты проверяются инструментом ``tools/check_documents.py`` (docs/PROTOCOL_DOCUMENTS.md).
"""

PROTOCOL_ID = "DKP-0-TIME-999"
HEBREW = "פרוטוקול זמן: כל אדם רשאי לקרוא, ללמוד ולהפיץ את הטקסט."
RUSSIAN = "Протокол времени: каждый человек вправе читать, изучать и распространять текст."
GREEK = "Функция справедливости (δίκη), Δ = Σ αᵢ·xᵢ"

MARKDOWN = f"""# {PROTOCOL_ID} — Synthetic Time Protocol (TEST ONLY)

**Version:** 1.0.0 · **Status:** test fixture · **Layer:** L0

## 1. Scope
1.1. Applies to every subject; see [Code of Planetary Synergy](https://dikenocracy.com/pages/protocols/code-of-planetary-synergy.html).
1.2. {RUSSIAN}
1.3. {GREEK}

<div dir="rtl">

{HEBREW}

</div>

## 2. Formulas
Unicode: dW/dt ≥ k · E(t) · T(t) · B(t)^2.83, B_min ≤ B ≤ B₀ ± 0.5, x ∈ ℝ ⇒ y ≈ 0
Inline LaTeX: $E = mc^2$ and $\\sum_{{i=1}}^{{n}} \\alpha_i x_i \\le \\frac{{1}}{{2}}$
$$
\\int_0^{{T}} \\Delta(t)\\,dt = 0
$$

## 3. Parameters
| ID | Name | Value | Unit |
|----|------|------:|------|
| P-1 | k | 0.75 | — |
| P-2 | Δt | 86 400 | s |
| P-3 | מדד | 2.83 | α |

## 4. Genesis block
```json
{{
  "protocol": "{PROTOCOL_ID}",
  "version": "1.0.0",
  "hash": "sha256:9f2a7c8e",  // comment: not valid JSON on purpose
  "note": "Ünïcödé — ✔"
}}
```

### 4.1. Nested section
- item with `code`
  - nested item → ⇔ ∧ ∨
"""

LATEX = r"""% DKP-0-TIME-999 — synthetic protocol (TEST ONLY)
\documentclass{article}
\usepackage{fontspec}
\usepackage{amsmath}
\title{DKP-0-TIME-999: Synthetic Time Protocol}
\begin{document}
\maketitle
\section{Scope}
""" + RUSSIAN + r"""
\subsection{Formula}
\begin{equation}
  \frac{dW}{dt} \geq k \cdot E(t) \cdot T(t) \cdot B(t)^{2.83}, \quad \sum_{i=1}^{n} \alpha_i x_i \le \tfrac12
\end{equation}
\begin{tabular}{|l|r|}
\hline
ID & Value \\ \hline
P-1 & 0.75 \\ \hline
\end{tabular}
% Hebrew (RTL) in a comment-free paragraph:
""" + HEBREW + r"""
\end{document}
"""


def make_md(path, *, crlf=False, bom=False):
    text = MARKDOWN.replace("\n", "\r\n") if crlf else MARKDOWN
    data = text.encode("utf-8")
    with open(path, "wb") as f:
        f.write((b"\xef\xbb\xbf" if bom else b"") + data)
    return str(path)


def make_tex(path):
    with open(path, "wb") as f:
        f.write(LATEX.encode("utf-8"))
    return str(path)


def make_docx(path):
    """DOCX: заголовки, нумерованные пункты, таблица, абзац на иврите с направлением RTL (w:bidi)."""
    import docx
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    d = docx.Document()
    d.add_heading(f"{PROTOCOL_ID} — Synthetic Time Protocol", level=1)
    d.add_paragraph("Version 1.0.0 · Layer L0")
    d.add_heading("1. Scope", level=2)
    d.add_paragraph("1.1. " + RUSSIAN)
    d.add_paragraph("1.2. " + GREEK)
    he = d.add_paragraph(HEBREW)
    he._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
    d.add_heading("2. Formula", level=2)
    d.add_paragraph("dW/dt ≥ k · E(t) · T(t) · B(t)^2.83, B₀ ± 0.5")
    t = d.add_table(rows=3, cols=3)
    for r, row in enumerate([("ID", "Name", "Value"), ("P-1", "k", "0.75"), ("P-3", "מדד", "2.83")]):
        for c, val in enumerate(row):
            t.cell(r, c).text = val
    d.add_paragraph('{"protocol": "' + PROTOCOL_ID + '", "hash": "sha256:9f2a7c8e"}', style="No Spacing")
    assert he._p.pPr.find(qn("w:bidi")) is not None
    d.save(str(path))
    return str(path)
