# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.19 — документы протоколов Дикенократии (решение основателя D-030).

Программа должна корректно читать, показывать, редактировать и создавать такие документы и не
изменять канонические тексты: открытие ничего не меняет и не создаёт рядом с файлом, сохранение
без правок сохраняет байты текстовых форматов, многоязычный текст и RTL не теряются.
"""
import sys
from pathlib import Path

import pytest

import protocol_samples as P
from dkpreadeditor import history

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_documents as CD  # noqa: E402

sys.path.pop(0)


def assert_ok(res):
    assert res["problems"] == [], res


@pytest.mark.parametrize("variant", [{}, {"crlf": True}, {"bom": True}, {"crlf": True, "bom": True}],
                         ids=["lf", "crlf", "bom", "crlf+bom"])
def test_markdown_protocol_untouched_and_round_trips(main_window, tmp_path, variant):
    src = tmp_path / "docs"
    src.mkdir()
    path = Path(P.make_md(src / f"{P.PROTOCOL_ID}.md", **variant))
    work = tmp_path / "work"
    work.mkdir()
    res = CD.check_document(main_window, path, work)
    assert res["kind"] == "plain"
    assert_ok(res)


def test_markdown_shows_every_script_and_construct(main_window, tmp_path):
    tab = main_window.open_path(P.make_md(tmp_path / "p.md"))
    text = tab.plain_text()
    for fragment in (P.PROTOCOL_ID, P.HEBREW, P.RUSSIAN, P.GREEK, "| P-3 | מדד | 2.83 | α |", "```json",
                     "$E = mc^2$", "\\int_0^{T}", "B₀ ± 0.5", "](https://dikenocracy.com/"):
        assert fragment in text, fragment
    # направление абзаца определяется по тексту: иврит — справа налево, русский — слева направо
    from PySide6.QtCore import Qt
    directions = {}
    b = tab.editor.document().begin()
    while b.isValid():
        directions[b.text()] = b.textDirection()
        b = b.next()
    assert directions[P.HEBREW] == Qt.RightToLeft
    assert directions["1.2. " + P.RUSSIAN] == Qt.LeftToRight


def test_latex_protocol_untouched_and_round_trips(main_window, tmp_path):
    src = tmp_path / "docs"
    src.mkdir()
    path = Path(P.make_tex(src / "protocol.tex"))
    work = tmp_path / "work"
    work.mkdir()
    res = CD.check_document(main_window, path, work)
    assert res["kind"] == "latex"
    assert_ok(res)


def test_docx_protocol_text_tables_and_rtl(main_window, tmp_path):
    src = tmp_path / "docs"
    src.mkdir()
    path = Path(P.make_docx(src / "protocol.docx"))
    texts, rtl = CD.docx_texts(path)
    assert P.HEBREW in rtl and "מדד" in texts
    work = tmp_path / "work"
    work.mkdir()
    res = CD.check_document(main_window, path, work)
    assert res["kind"] == "rich"
    assert_ok(res)


def test_opening_creates_nothing_and_history_starts_at_first_save(main_window, tmp_path):
    """D-034: открытие не создаёт `.dkp-history.sqlite` рядом с документом; исходное состояние
    записывается в историю при первом сохранении, поэтому к нему по-прежнему можно вернуться."""
    path = Path(P.make_md(tmp_path / "p.md"))
    original = path.read_bytes()
    tab = main_window.open_path(str(path))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.md"]
    tab.editor.appendPlainText("1.4. Added clause.")
    assert main_window.save()
    h = history.for_dir(str(tmp_path))
    kinds = [v[2] for v in h.versions(str(path))]
    assert kinds[:2] == ["save", "open"], kinds
    open_version = h.versions(str(path))[1][0]
    assert h.data(open_version) == original


def test_existing_history_folder_keeps_1_4_behaviour(main_window, tmp_path):
    """Если история в папке уже есть, версия «при открытии» записывается сразу, как в 1.4."""
    path = Path(P.make_md(tmp_path / "p.md"))
    history.for_dir(str(tmp_path))  # история уже существует
    main_window.open_path(str(path))
    assert [v[2] for v in history.for_dir(str(tmp_path)).versions(str(path))] == ["open"]


def test_check_folder_report(main_window, tmp_path):
    src = tmp_path / "corpus"
    (src / "L0").mkdir(parents=True)
    P.make_md(src / "L0" / "a.md")
    P.make_docx(src / "L0" / "a.docx")
    results = CD.check_folder(main_window, src, tmp_path / "w")
    assert [r["path"] for r in results] == ["L0/a.docx", "L0/a.md"]
    assert all(not r["problems"] for r in results), results
    report = CD.render_report(results, "synthetic")
    assert "без замечаний: 2" in report and "| L0/a.md | plain | ok |" in report
