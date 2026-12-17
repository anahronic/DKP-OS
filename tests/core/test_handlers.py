# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.04 — реестр обработчиков; открытие файлов через реестр без правки главного окна."""
import pytest

import samples as S
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.formats import REGISTRY as FORMATS, FormatInfo, FormatRegistry
from dkpreadeditor.core.handlers import REGISTRY as HANDLERS, Handler, HandlerRegistry
from dkpreadeditor.studios import (BOOK_FORMATS, CODE_FORMATS, MODULE_FORMATS, MUPDF_FORMATS, TEXT_FORMATS,
                                   register_builtin)


def test_choose_by_priority_and_fallback(tmp_path):
    fr = FormatRegistry()
    fr.register(FormatInfo("alpha", "A", "document", (".a",), caps={"detect": "tested"}))
    hr = HandlerRegistry(fr, EventBus())
    hr.register(Handler("a.low", "low", ("alpha",), lambda h, p, d: "low", priority=1))
    hr.register(Handler("a.high", "high", ("alpha",), lambda h, p, d: "high", priority=5))
    hr.register(Handler("any", "fallback", (), lambda h, p, d: "fallback", fallback=True))
    f = tmp_path / "x.a"
    f.write_text("x")
    b = tmp_path / "x.unknownbin"
    b.write_bytes(b"\x00\x01\x02" * 50)
    assert hr.open(None, str(f)) == "high"
    assert hr.open(None, str(b)) == "fallback"


def test_open_publishes_document_opened(tmp_path):
    bus = EventBus()
    hr = HandlerRegistry(FORMATS, bus)
    hr.register(Handler("t", "t", ("text",), lambda h, p, d: "tab"))
    got = []
    bus.subscribe("document.opened", got.append)
    path = S.make(tmp_path, ".txt")
    hr.open(None, path)
    assert got[0].data == {"path": path, "format": "text", "method": "extension", "handler": "t"}


def test_register_validation():
    hr = HandlerRegistry(FORMATS, EventBus())
    with pytest.raises(ValueError, match="неизвестные форматы"):
        hr.register(Handler("x", "x", ("nope",), lambda *a: None))
    hr.register(Handler("x", "x", ("pdf",), lambda *a: None))
    with pytest.raises(ValueError, match="уже"):
        hr.register(Handler("x", "x", ("pdf",), lambda *a: None))


def test_builtin_studios_cover_every_readable_format():
    hr = HandlerRegistry(FORMATS, EventBus())
    register_builtin(hr)
    register_builtin(hr)  # идемпотентно
    for f in FORMATS.all():
        assert hr.for_format(f.id), f"нет обработчика для {f.id}"
    assert hr.fallback().id == "pdf.view"
    assert (set(BOOK_FORMATS) | set(TEXT_FORMATS) | set(MUPDF_FORMATS) | set(CODE_FORMATS) | {"latex"}
            | set(MODULE_FORMATS) == {f.id for f in FORMATS.all()})
    assert hr.for_format("psd")[0].id == "module.required"   # без подсистемы — объяснение, не просмотрщик


def test_new_format_and_studio_without_mainwindow_changes(main_window, tmp_path):
    """ТЗ §6: подключение обработчика формата без изменения центрального ядра и главного окна."""
    from dkpreadeditor.texttab import TextDocTab
    fmt = FORMATS.register(FormatInfo("dkpnote", "Заметка DKP", "document", (".dkpnote",),
                                      caps={"detect": "tested", "read": "tested"},
                                      sniff=lambda p: p.head.startswith(b"DKPNOTE"), priority=95))
    opened = []

    def open_note(host, path, detection):
        opened.append(detection.format.id)
        tab = TextDocTab.new_document(host, rich=False)
        tab.editor.setPlainText(open(path, encoding="utf-8").read())
        return host.add_text_tab(tab)

    HANDLERS.register(Handler("note.view", "Заметки", ("dkpnote",), open_note))
    try:
        p = tmp_path / "plan.dkpnote"
        p.write_text("DKPNOTE\nПлан: שלום", encoding="utf-8")
        tab = main_window.open_path(str(p))
        assert opened == ["dkpnote"] and isinstance(tab, TextDocTab)
        assert "שלום" in tab.editor.toPlainText()
    finally:
        HANDLERS.unregister("note.view")
        FORMATS._formats.pop(fmt.id)


def test_misnamed_pdf_opens_as_pdf(main_window, tmp_path):
    """Улучшение 1.5: PDF с расширением .txt открывается как PDF (в 1.4 — как «текст» из мусора)."""
    import shutil
    from dkpreadeditor.doctab import DocumentTab
    src = S.make(tmp_path, ".pdf")
    wrong = tmp_path / "report.txt"
    shutil.copy(src, wrong)
    assert isinstance(main_window.open_path(str(wrong)), DocumentTab)
