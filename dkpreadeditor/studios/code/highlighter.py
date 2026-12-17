# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Подсветка синтаксиса Code Studio на лексерах Pygments — построчно и с состоянием.

``QSyntaxHighlighter`` подсвечивает блок (строку) и хранит целое состояние для следующей строки.
Для ``RegexLexer`` состоянием служит стек состояний Pygments (многострочные строки Python, шаблоны
JavaScript и т. п.): при правке пересчитываются только строки, у которых состояние изменилось.
Многострочные комментарии, которые Pygments распознаёт одним выражением (``/* … */``, ``<!-- … -->``),
досчитываются по парам из ``Language.block_comments``. Лексеры другого устройства подсвечиваются
построчно без состояния. Файлы больше ``MAX_HIGHLIGHT_CHARS`` не подсвечиваются (производительность).
"""
from __future__ import annotations

from pygments.lexer import ExtendedRegexLexer, RegexLexer
from pygments.lexers import get_lexer_by_name
from pygments.token import (Comment, Error, Generic, Keyword, Literal, Name, Number, Operator, String, Text,
                            Token, Whitespace, _TokenType)
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

from ... import theme
from .languages import Language

MAX_HIGHLIGHT_CHARS = 3_000_000

LIGHT = {
    Keyword: ("#0033b3", True), Keyword.Constant: ("#0033b3", True), Keyword.Type: ("#0033b3", False),
    Name.Builtin: ("#000080", False), Name.Builtin.Pseudo: ("#94558d", False),
    Name.Function: ("#00627a", False), Name.Class: ("#00627a", True), Name.Decorator: ("#9e880d", False),
    Name.Tag: ("#0033b3", False), Name.Attribute: ("#174ad4", False), Name.Variable: ("#871094", False),
    Name.Namespace: ("#000000", False), Name.Exception: ("#00627a", True), Name.Label: ("#871094", False),
    String: ("#067d17", False), String.Doc: ("#8c8c8c", False), String.Escape: ("#0037a6", False),
    String.Interpol: ("#0037a6", False), Number: ("#1750eb", False), Comment: ("#8c8c8c", False),
    Comment.Preproc: ("#9e880d", False), Operator.Word: ("#0033b3", True), Literal: ("#067d17", False),
    Generic.Heading: ("#0033b3", True), Generic.Subheading: ("#0033b3", True), Generic.Inserted: ("#067d17", False),
    Generic.Deleted: ("#c41a16", False), Generic.Emph: ("#000000", False), Generic.Strong: ("#000000", True),
    Error: ("#c41a16", False),
}
DARK = {
    Keyword: ("#cf8e6d", True), Keyword.Constant: ("#cf8e6d", True), Keyword.Type: ("#cf8e6d", False),
    Name.Builtin: ("#8888c6", False), Name.Builtin.Pseudo: ("#94558d", False),
    Name.Function: ("#56a8f5", False), Name.Class: ("#56a8f5", True), Name.Decorator: ("#b3ae60", False),
    Name.Tag: ("#d5b778", False), Name.Attribute: ("#bababa", False), Name.Variable: ("#c77dbb", False),
    Name.Namespace: ("#bcbec4", False), Name.Exception: ("#56a8f5", True), Name.Label: ("#c77dbb", False),
    String: ("#6aab73", False), String.Doc: ("#7a7e85", False), String.Escape: ("#cf8e6d", False),
    String.Interpol: ("#cf8e6d", False), Number: ("#2aacb8", False), Comment: ("#7a7e85", False),
    Comment.Preproc: ("#b3ae60", False), Operator.Word: ("#cf8e6d", True), Literal: ("#6aab73", False),
    Generic.Heading: ("#56a8f5", True), Generic.Subheading: ("#56a8f5", True), Generic.Inserted: ("#6aab73", False),
    Generic.Deleted: ("#f75464", False), Generic.Emph: ("#bcbec4", False), Generic.Strong: ("#bcbec4", True),
    Error: ("#f75464", False),
}


def _formats(dark: bool) -> dict:
    out = {}
    for tok, (color, bold) in (DARK if dark else LIGHT).items():
        f = QTextCharFormat()
        f.setForeground(QColor(color))
        if bold:
            f.setFontWeight(QFont.Bold)
        if tok is Comment or tok is String.Doc or tok is Generic.Emph:
            f.setFontItalic(True)
        out[tok] = f
    return out


def lex_line(lexer, text: str, stack: tuple):
    """Токены строки ``text`` (с завершающим ``\\n``) от состояния ``stack``; возвращает
    ``([(начало, тип, значение)], новый_стек)``. Повторяет цикл ``RegexLexer`` Pygments, но отдаёт стек."""
    tokendefs = lexer._tokens
    statestack = list(stack)
    statetokens = tokendefs[statestack[-1]]
    pos = 0
    out = []
    while True:
        for rexmatch, action, new_state in statetokens:
            m = rexmatch(text, pos)
            if m:
                if action is not None:
                    if type(action) is _TokenType:
                        out.append((pos, action, m.group()))
                    else:
                        out.extend(action(lexer, m))
                pos = m.end()
                if new_state is not None:
                    if isinstance(new_state, tuple):
                        for state in new_state:
                            if state == "#pop":
                                if len(statestack) > 1:
                                    statestack.pop()
                            elif state == "#push":
                                statestack.append(statestack[-1])
                            else:
                                statestack.append(state)
                    elif isinstance(new_state, int):
                        if abs(new_state) >= len(statestack):
                            del statestack[1:]
                        else:
                            del statestack[new_state:]
                    elif new_state == "#push":
                        statestack.append(statestack[-1])
                    statetokens = tokendefs[statestack[-1]]
                break
        else:
            if pos >= len(text):
                break
            if text[pos] == "\n":
                pos += 1  # конец строки: состояние переносится на следующую (в отличие от Pygments)
                continue
            out.append((pos, Error, text[pos]))
            pos += 1
        if pos >= len(text):
            break
    return out, tuple(statestack)


class CodeHighlighter(QSyntaxHighlighter):
    def __init__(self, document, language: Language):
        super().__init__(document)
        self._states = {}      # состояние -> номер (номер хранится в блоке)
        self._keys = []
        self.enabled = True
        self.set_language(language, rehighlight=False)

    def set_language(self, language: Language, rehighlight=True):
        self.language = language
        try:
            self.lexer = get_lexer_by_name(language.lexer, stripnl=False, ensurenl=False)
        except Exception:
            self.lexer = get_lexer_by_name("text")
        self.stateful = (isinstance(self.lexer, RegexLexer) and not isinstance(self.lexer, ExtendedRegexLexer)
                         and hasattr(self.lexer, "_tokens"))
        self.formats = _formats(theme.is_dark())
        self._cache = {}
        self.enabled = len(self.document().toPlainText()) <= MAX_HIGHLIGHT_CHARS if self.document() else True
        if rehighlight:
            self.rehighlight()

    def refresh_theme(self):
        self.formats = _formats(theme.is_dark())
        self._cache = {}
        self.rehighlight()

    def _state_id(self, key) -> int:
        n = self._states.get(key)
        if n is None:
            n = self._states[key] = len(self._keys)
            self._keys.append(key)
        return n

    def _fmt(self, ttype):
        f = self._cache.get(ttype)
        if f is None:
            t = ttype
            while t is not None and t not in self.formats:
                t = t.parent
            f = self._cache[ttype] = self.formats.get(t) if t is not None else None
        return f

    def highlightBlock(self, text):
        if not self.enabled or self.language.lexer == "text":
            self.setCurrentBlockState(-1)
            return
        prev = self.previousBlockState()
        stack, in_comment = self._keys[prev] if 0 <= prev < len(self._keys) else (("root",), None)
        start = 0
        comment_fmt = self._fmt(Comment.Multiline)
        if in_comment is not None:
            end = text.find(in_comment[1])
            if end < 0:
                self.setFormat(0, len(text), comment_fmt)
                self.setCurrentBlockState(self._state_id((stack, in_comment)))
                return
            start = end + len(in_comment[1])
            self.setFormat(0, start, comment_fmt)
            in_comment = None
        rest = text[start:] + "\n"
        try:
            if self.stateful:
                tokens, stack = lex_line(self.lexer, rest, stack)
            else:
                tokens = list(self.lexer.get_tokens_unprocessed(rest))
        except Exception:  # лексер не должен ломать редактор
            tokens, stack = [], ("root",)
        cut, pair = self._unclosed_block_comment(rest, tokens)
        last = None
        for pos, ttype, value in tokens:
            if not value or ttype in (Text, Whitespace) or ttype is Token:
                continue
            if cut is not None and pos >= cut:
                break
            f = self._fmt(ttype)
            if f is not None:
                n = min(len(value), len(text) - start - pos, (cut - pos) if cut is not None else len(value))
                self.setFormat(start + pos, n, f)
            last = (ttype, value)
        if cut is not None:
            self.setFormat(start + cut, len(text) - start - cut, comment_fmt)
            in_comment = pair
        elif last is not None and last[0] in Comment:
            # лексер сам отметил незакрытый многострочный комментарий до конца строки
            body = last[1].rstrip("\n")
            for opener, closer in self.language.block_comments:
                if body.startswith(opener) and not (len(body) >= len(opener) + len(closer) and body.endswith(closer)):
                    in_comment = (opener, closer)
                    break
        self.setCurrentBlockState(self._state_id((stack, in_comment)))

    def _unclosed_block_comment(self, rest, tokens):
        """Начало многострочного комментария, который не закрыт в этой строке и который лексер не
        распознал (выражение Pygments охватывает несколько строк): (позиция, пара) или (None, None).
        Открывающие знаки внутри строк и однострочных комментариев не учитываются."""
        if not self.language.block_comments:
            return None, None
        spans = [(pos, pos + len(value), ttype) for pos, ttype, value in tokens if value]
        for opener, closer in self.language.block_comments:
            i = rest.find(opener)
            while i >= 0:
                ttype = next((t for a, b, t in spans if a <= i < b), Error)
                inside = ttype in String or (ttype in Comment and ttype is not Comment.Multiline)
                if not inside:
                    if ttype in Comment.Multiline:
                        break  # лексер распознал комментарий сам
                    if rest.find(closer, i + len(opener)) < 0:
                        return i, (opener, closer)
                    break
                i = rest.find(opener, i + 1)
        return None, None
