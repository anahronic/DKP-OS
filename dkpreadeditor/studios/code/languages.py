# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Языки Code Studio: определение по имени файла, лексер Pygments, комментарии, ключевые слова.

Подсветка — через Pygments (BSD-2-Clause, ~600 лексеров). Здесь перечислены языки, для которых
Code Studio заявляет больше, чем подсветку: переключение комментария, блочные комментарии,
ключевые слова для автодополнения. Подсветка ≠ поддержка языка (S-11 §2B): анализ кода, переход
к определению и диагностика — задача слоя LSP.
"""
from __future__ import annotations

import keyword
import os
from dataclasses import dataclass, field

C_KEYWORDS = ("auto break case char const continue default do double else enum extern float for goto if "
              "inline int long register restrict return short signed sizeof static struct switch typedef "
              "union unsigned void volatile while bool true false nullptr").split()
CPP_EXTRA = ("class namespace template typename public private protected virtual override final "
             "constexpr using new delete operator this throw try catch noexcept static_cast "
             "dynamic_cast reinterpret_cast const_cast include define ifdef ifndef endif pragma").split()
JS_KEYWORDS = ("await break case catch class const continue debugger default delete do else export extends "
               "finally for function if import in instanceof let new return super switch this throw try "
               "typeof var void while with yield async of null undefined true false console document window "
               "require module exports Promise Array Object String Number Boolean Map Set JSON Math").split()
TS_EXTRA = "interface type enum implements namespace declare readonly private public protected abstract as".split()
SHELL_KEYWORDS = "if then else elif fi for while do done case esac function return local export echo exit in".split()
PS_KEYWORDS = ("Begin Process End param function if else elseif switch foreach for while do until return "
               "try catch finally throw Write-Host Write-Output Get-ChildItem Set-Location Get-Content "
               "Set-Content Test-Path New-Item Remove-Item").split()
SQL_KEYWORDS = ("SELECT FROM WHERE INSERT INTO VALUES UPDATE SET DELETE CREATE TABLE ALTER DROP INDEX JOIN "
                "LEFT RIGHT INNER OUTER ON GROUP BY ORDER HAVING LIMIT DISTINCT AS AND OR NOT NULL PRIMARY "
                "KEY FOREIGN REFERENCES").split()


@dataclass(frozen=True)
class Language:
    id: str
    name: str
    lexer: str                       # псевдоним лексера Pygments
    line_comment: str = ""
    block_comments: tuple = ()       # пары (начало, конец) для многострочных комментариев
    keywords: tuple = ()
    indent_after: tuple = ()         # окончание строки, после которого отступ увеличивается
    extensions: tuple = ()
    filenames: tuple = ()
    indent: str = "    "
    pairs: dict = field(default_factory=lambda: {"(": ")", "[": "]", "{": "}"})


C_BLOCK = (("/*", "*/"),)
OPENERS = ("{", "[", "(")

LANGUAGES = [
    Language("python", "Python", "python", "#", (), tuple(keyword.kwlist) + ("self", "print", "len", "range"),
             (":",) + OPENERS, (".py", ".pyw", ".pyi"), ("SConstruct",)),
    Language("javascript", "JavaScript", "javascript", "//", C_BLOCK, tuple(JS_KEYWORDS), OPENERS,
             (".js", ".mjs", ".cjs", ".jsx")),
    Language("typescript", "TypeScript", "typescript", "//", C_BLOCK, tuple(JS_KEYWORDS + TS_EXTRA), OPENERS,
             (".ts", ".tsx", ".mts", ".cts")),
    Language("json", "JSON", "json", "", (), ("true", "false", "null"), OPENERS, (".json", ".jsonc", ".code-workspace"),
             indent="  "),
    Language("html", "HTML", "html", "", (("<!--", "-->"),), (), (">",), (".htm", ".html", ".xhtml", ".vue", ".svelte"),
             indent="  "),
    Language("xml", "XML", "xml", "", (("<!--", "-->"),), (), (">",),
             (".xml", ".xsd", ".xsl", ".xslt", ".svg", ".xaml", ".csproj", ".vcxproj", ".props", ".targets", ".resx",
              ".plist", ".ui", ".qrc"), indent="  "),
    Language("css", "CSS", "css", "", C_BLOCK, (), OPENERS, (".css",), indent="  "),
    Language("scss", "SCSS", "scss", "//", C_BLOCK, (), OPENERS, (".scss", ".sass", ".less"), indent="  "),
    Language("yaml", "YAML", "yaml", "#", (), ("true", "false", "null"), (":",), (".yaml", ".yml"),
             (".clang-format",), indent="  "),
    Language("toml", "TOML", "toml", "#", (), ("true", "false"), OPENERS, (".toml",), ("Pipfile",)),
    Language("ini", "INI / config", "ini", ";", (), (), (), (".ini", ".cfg", ".conf", ".properties", ".editorconfig",
                                                         ".gitconfig", ".desktop", ".reg")),
    Language("markdown", "Markdown", "markdown", "", (("<!--", "-->"),), (), (), (".md", ".markdown")),
    Language("bash", "Bash / Shell", "bash", "#", (), tuple(SHELL_KEYWORDS), ("then", "do", "{", "("),
             (".sh", ".bash", ".zsh", ".ksh"), (".bashrc", ".profile", ".zshrc")),
    Language("powershell", "PowerShell", "powershell", "#", (("<#", "#>"),), tuple(PS_KEYWORDS), OPENERS,
             (".ps1", ".psm1", ".psd1")),
    Language("batch", "Batch (cmd)", "batch", "REM ", (), (), ("(",), (".bat", ".cmd")),
    Language("c", "C", "c", "//", C_BLOCK, tuple(C_KEYWORDS), OPENERS, (".c", ".h")),
    Language("cpp", "C++", "cpp", "//", C_BLOCK, tuple(C_KEYWORDS + CPP_EXTRA), OPENERS,
             (".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".ino", ".ipp")),
    Language("csharp", "C#", "csharp", "//", C_BLOCK, tuple(C_KEYWORDS + CPP_EXTRA), OPENERS, (".cs", ".csx")),
    Language("java", "Java", "java", "//", C_BLOCK, (), OPENERS, (".java",)),
    Language("kotlin", "Kotlin", "kotlin", "//", C_BLOCK, (), OPENERS, (".kt", ".kts", ".gradle")),
    Language("go", "Go", "go", "//", C_BLOCK, (), OPENERS, (".go",), indent="\t"),
    Language("rust", "Rust", "rust", "//", C_BLOCK, (), OPENERS, (".rs",)),
    Language("sql", "SQL", "sql", "--", C_BLOCK, tuple(SQL_KEYWORDS), ("(",), (".sql",)),
    Language("lua", "Lua", "lua", "--", (), (), ("then", "do", "(", "{"), (".lua",)),
    Language("ruby", "Ruby", "ruby", "#", (), (), ("do", "(", "{", "["), (".rb", ".rake", ".gemspec"), ("Gemfile", "Rakefile")),
    Language("php", "PHP", "php", "//", C_BLOCK, (), OPENERS, (".php",)),
    Language("perl", "Perl", "perl", "#", (), (), OPENERS, (".pl", ".pm")),
    Language("swift", "Swift", "swift", "//", C_BLOCK, (), OPENERS, (".swift",)),
    Language("dart", "Dart", "dart", "//", C_BLOCK, (), OPENERS, (".dart",)),
    Language("r", "R", "r", "#", (), (), OPENERS, (".r",)),
    Language("vb", "VBScript", "vbscript", "'", (), (), (), (".vbs",)),
    Language("cmake", "CMake", "cmake", "#", (), (), ("(",), (".cmake",), ("CMakeLists.txt",)),
    Language("make", "Makefile", "make", "#", (), (), (":",), (".mk", ".mak"), ("Makefile", "makefile", "GNUmakefile"),
             indent="\t"),
    Language("docker", "Dockerfile", "docker", "#", (), (), (), (".dockerfile",), ("Dockerfile", "Containerfile")),
    Language("diff", "Diff / Patch", "diff", "", (), (), (), (".diff", ".patch")),
    Language("tex", "TeX", "tex", "%", (), (), ("{",), ()),
    Language("text", "Текст", "text", "", (), (), (), (".env", ".gitignore", ".gitattributes", ".dockerignore"),
             ("LICENSE", "COPYING", "AUTHORS", "CODEOWNERS")),
]
BY_ID = {lang.id: lang for lang in LANGUAGES}
TEXT = BY_ID["text"]

# расширения, которые открываются в Code Studio (формат «source»)
SOURCE_EXTENSIONS = tuple(sorted({e for lang in LANGUAGES for e in lang.extensions
                                  if lang.id not in ("html", "markdown", "tex")}))
SOURCE_FILENAMES = tuple(sorted({n for lang in LANGUAGES for n in lang.filenames}))


def for_path(path: str | None) -> Language:
    if not path:
        return BY_ID["python"]
    name = os.path.basename(path)
    for lang in LANGUAGES:
        if name in lang.filenames:
            return lang
    ext = os.path.splitext(name)[1].lower()
    for lang in LANGUAGES:
        if ext in lang.extensions:
            return lang
    return TEXT


def detect_indent(text: str, default: str = "    ") -> str:
    """Единица отступа файла: табуляция или 2/4 пробела (по первым строкам с отступом)."""
    tabs = spaces = 0
    widths = {}
    for line in text.splitlines()[:2000]:
        if line.startswith("\t"):
            tabs += 1
        elif line.startswith(" ") and line.strip():
            n = len(line) - len(line.lstrip(" "))
            spaces += 1
            widths[n] = widths.get(n, 0) + 1
    if tabs > spaces:
        return "\t"
    if not spaces:
        return default
    two = sum(c for n, c in widths.items() if n % 4 == 2)
    return "  " if two * 3 > spaces else "    "
