# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сворачиваемые области кода (2B, S-23 §2).

``regions(lines, language)`` → ``{строка-заголовок: последняя скрываемая строка}`` (строки с 0).
Области вложены естественно: каждая — отдельная запись, внутренняя лежит внутри внешней.

* **Скобки** (языки с ``{}``: C, C++, C#, Java, JavaScript, TypeScript, JSON, CSS, Go, Rust, Kotlin,
  PowerShell…): многострочная пара ``{}``, ``[]`` или ``()``; строки и комментарии пропускаются;
  строка с закрывающей скобкой остаётся видимой.
* **Отступы** (Python, YAML и остальные языки): строка, за которой идут строки с большим отступом;
  пустые строки и комментарии в конце области не скрываются, строки-комментарии структуру не меняют.
* **Заголовки Markdown**: от заголовка до следующего заголовка того же или более высокого уровня
  (вне блоков кода ```).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import re

BRACE_LANGUAGES = frozenset({"javascript", "typescript", "json", "css", "scss", "c", "cpp", "csharp", "java",
                             "kotlin", "go", "rust", "powershell", "php", "swift", "dart", "perl", "r"})
OPEN, CLOSE = "{[(", "}])"
MATCH = {"}": "{", "]": "[", ")": "("}
_HEADING = re.compile(r"^(#{1,6})\s")
_FENCE = re.compile(r"^\s*(```|~~~)")


def brace_regions(lines, line_comment="//", block=("/*", "*/"), quotes="\"'`") -> dict[int, int]:
    out: dict[int, int] = {}
    stack: list[tuple[str, int]] = []
    in_block = False
    quote = None
    for i, line in enumerate(lines):
        j, n = 0, len(line)
        while j < n:
            ch = line[j]
            if in_block:
                if block and line.startswith(block[1], j):
                    in_block = False
                    j += len(block[1])
                    continue
                j += 1
                continue
            if quote:
                if ch == "\\":
                    j += 2
                    continue
                if ch == quote:
                    quote = None
                j += 1
                continue
            if line_comment and line.startswith(line_comment, j):
                break
            if block and line.startswith(block[0], j):
                in_block = True
                j += len(block[0])
                continue
            if ch in quotes:
                quote = ch
            elif ch in OPEN:
                stack.append((ch, i))
            elif ch in CLOSE:
                # несовпадающая скобка (ошибка в коде) не разрушает остальные области
                k = len(stack) - 1
                while k >= 0 and stack[k][0] != MATCH[ch]:
                    k -= 1
                if k >= 0:
                    _op, start = stack[k]
                    del stack[k:]
                    if i - start >= 2:
                        out.setdefault(start, i - 1)
            j += 1
        if quote != "`":        # обычные строки не переходят на следующую строку
            quote = None
    return out


def indent_regions(lines, tab_width: int = 4, comment: str = "") -> dict[int, int]:
    """Строки только из комментария (например, ``#`` в колонке 0 внутри функции Python) на структуру
    отступов не влияют."""
    out: dict[int, int] = {}
    stack: list[tuple[int, int]] = []     # (отступ, строка-заголовок)
    last = None                           # последняя значимая строка
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or (comment and s.startswith(comment)):
            continue
        exp = line.expandtabs(tab_width)
        ind = len(exp) - len(exp.lstrip())
        while stack and ind <= stack[-1][0]:
            _lvl, h = stack.pop()
            if last is not None and last > h:
                out[h] = last
        stack.append((ind, i))
        last = i
    while stack:
        _lvl, h = stack.pop()
        if last is not None and last > h:
            out[h] = last
    return out


def markdown_regions(lines) -> dict[int, int]:
    heads = []
    fence = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fence = not fence
            continue
        m = None if fence else _HEADING.match(line)
        if m:
            heads.append((i, len(m.group(1))))
    out: dict[int, int] = {}
    for k, (i, lvl) in enumerate(heads):
        end = len(lines) - 1
        for j, lvl2 in heads[k + 1:]:
            if lvl2 <= lvl:
                end = j - 1
                break
        while end > i and not lines[end].strip():
            end -= 1
        if end > i:
            out[i] = end
    return out


def regions(lines, language=None, tab_width: int = 4) -> dict[int, int]:
    lid = getattr(language, "id", language) or ""
    if lid == "markdown":
        return markdown_regions(lines)
    if lid in BRACE_LANGUAGES:
        lc = getattr(language, "line_comment", "//") or ""
        blocks = getattr(language, "block_comments", ()) or ()
        return brace_regions(lines, lc.strip() or None, blocks[0] if blocks else None,
                             quotes="\"'`" if lid in ("javascript", "typescript") else "\"'")
    return indent_regions(lines, tab_width, (getattr(language, "line_comment", "") or "").strip())
