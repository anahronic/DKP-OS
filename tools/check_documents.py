# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка документов протоколов Дикенократии в DKPReadEditor (DKP-DEV-001.19, решение D-030).

Документы открываются так же, как в программе (``MainWindow.open_path``), и проверяются без правок:
1. файл открывается в нужном редакторе: Markdown и текст — в текстовом, LaTeX — в редакторе LaTeX,
   DOCX — в редакторе документов; вкладка не помечена изменённой;
2. показан весь текст: для текстовых форматов — посимвольно, для DOCX — каждый абзац и каждая
   ячейка таблиц из исходного файла;
3. открытие **не меняет файл** и ничего не создаёт рядом с ним — канонический текст неприкосновенен;
4. сохранение без правок в копию: для текстовых форматов — побайтно тот же файл (кодировка, BOM,
   переводы строк); для DOCX — тот же текст и направление абзацев (RTL) после повторного открытия.

Исходные документы — непроверенные данные: инструмент только читает их и пишет копии во временный
каталог.

    python tools/check_documents.py КАТАЛОГ [--report ОТЧЁТ.md] [--source ОПИСАНИЕ]
Код завершения 0 — все документы прошли проверку.
"""
import hashlib
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

TEXT_EXTS = {".md", ".markdown", ".txt"}
LATEX_EXTS = {".tex"}
RICH_EXTS = {".docx"}
EXPECTED_KIND = {**{e: "plain" for e in TEXT_EXTS}, **{e: "latex" for e in LATEX_EXTS},
                 **{e: "rich" for e in RICH_EXTS}}


def sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\u2029", " ").replace("\u2028", " ")).strip()


def docx_texts(path):
    """Абзацы и ячейки таблиц исходного DOCX (python-docx) и направление абзацев (w:bidi)."""
    import docx
    from docx.oxml.ns import qn
    d = docx.Document(str(path))
    texts, rtl = [], []
    for p in d.paragraphs:
        if p.text.strip():
            texts.append(p.text)
            ppr = p._p.pPr
            if ppr is not None and ppr.find(qn("w:bidi")) is not None:
                rtl.append(p.text)
    for table in d.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    texts.append(cell.text)
    return texts, rtl


def qt_rtl_paragraphs(qdoc):
    from PySide6.QtCore import Qt
    out, b = [], qdoc.begin()
    while b.isValid():
        if b.blockFormat().layoutDirection() == Qt.RightToLeft and b.text().strip():
            out.append(b.text())
        b = b.next()
    return out


def _close(window, tab):
    editor = getattr(tab, "editor", None)
    if editor is not None:
        editor.document().setModified(False)  # закрыть без вопроса о сохранении
    idx = window.tabs.indexOf(tab)
    if idx >= 0:
        window.close_tab(idx)


def _view_original(window, path, res):
    """Открыть оригинал, проверить показанный текст и закрыть. Возвращает исходные фрагменты DOCX."""
    ext = path.suffix.lower()
    tab = window.open_path(str(path))
    if tab is None:
        res["problems"].append("не открылся")
        return None
    try:
        res["kind"] = getattr(tab, "tab_kind", None)
        if EXPECTED_KIND.get(ext) and res["kind"] != EXPECTED_KIND[ext]:
            res["problems"].append(f"открыт как {res['kind']}, ожидалось {EXPECTED_KIND[ext]}")
        if tab.modified:
            res["problems"].append("вкладка помечена изменённой сразу после открытия")
        shown = tab.plain_text()
        if ext in RICH_EXTS:
            texts, rtl = docx_texts(path)
            flat = norm_ws(shown)
            missing = [t for t in texts if norm_ws(t) not in flat]
            if missing:
                res["problems"].append(f"не показаны {len(missing)} из {len(texts)} фрагментов: {missing[0][:60]!r}")
            shown_rtl = qt_rtl_paragraphs(tab.editor.document())
            if len(shown_rtl) < len(rtl):
                res["problems"].append(f"абзацы RTL показаны слева направо: {len(rtl) - len(shown_rtl)}")
            res["notes"].append(f"фрагментов текста: {len(texts)}, абзацев RTL: {len(rtl)}")
            return texts, rtl
        from dkpreadeditor import officeio
        source = officeio.decode_text(path.read_bytes())[0]
        if shown != source:
            res["problems"].append("показанный текст отличается от файла")
        return None
    finally:
        _close(window, tab)


def _save_unedited_copy(window, path, workdir, res, docx_expect):
    """Открыть копию, сохранить обычной командой без правок и сравнить результат с оригиналом."""
    ext = path.suffix.lower()
    sub = Path(tempfile.mkdtemp(dir=workdir))
    copy = sub / path.name
    shutil.copyfile(path, copy)
    tab = window.open_path(str(copy))
    if tab is None:
        res["problems"].append("копия не открылась")
        return
    try:
        tab.editor.document().setModified(True)  # «сохранить» без изменений текста
        if not tab.save():
            res["problems"].append("сохранение не удалось")
            return
    finally:
        _close(window, tab)
    if ext in TEXT_EXTS | LATEX_EXTS:
        if copy.read_bytes() != path.read_bytes():
            res["problems"].append("сохранение без правок меняет байты файла")
    elif ext in RICH_EXTS and docx_expect:
        texts, rtl = docx_expect
        texts2, rtl2 = docx_texts(copy)
        flat2 = norm_ws(" ".join(texts2))
        lost = [t for t in texts if norm_ws(t) not in flat2]
        if lost:
            res["problems"].append(f"после сохранения потеряно {len(lost)} фрагментов: {lost[0][:60]!r}")
        if len(rtl2) < len(rtl):
            res["problems"].append(f"после сохранения потеряно направление RTL: {len(rtl)} → {len(rtl2)}")


def check_document(window, path, workdir) -> dict:
    """Проверить один документ в открытом главном окне. Возвращает {path, kind, problems, notes}."""
    path = Path(path).resolve()
    res = {"path": path.name, "kind": None, "problems": [], "notes": []}
    folder_before = sorted(os.listdir(path.parent))
    digest = sha256(path)
    docx_expect = _view_original(window, path, res)
    if sha256(path) != digest:
        res["problems"].append("ИСХОДНЫЙ ФАЙЛ ИЗМЕНЁН")
    if sorted(os.listdir(path.parent)) != folder_before:
        res["problems"].append("рядом с файлом появились или исчезли файлы")
    if res["kind"] is not None:
        _save_unedited_copy(window, path, workdir, res, docx_expect)
    return res


def check_folder(window, folder, workdir=None):
    folder = Path(folder)
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in EXPECTED_KIND)
    own = workdir is None
    workdir = Path(workdir or tempfile.mkdtemp(prefix="dkp-docs-"))
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        results = []
        for p in files:
            r = check_document(window, p, workdir)
            r["path"] = p.relative_to(folder).as_posix()
            results.append(r)
        return results
    finally:
        if own:
            shutil.rmtree(workdir, ignore_errors=True)


def render_report(results, source="") -> str:
    ok = sum(1 for r in results if not r["problems"])
    lines = ["# Проверка документов протоколов (tools/check_documents.py)", ""]
    if source:
        lines += [f"Источник: {source}", ""]
    lines += [f"Документов: {len(results)} · без замечаний: {ok} · с замечаниями: {len(results) - ok}", "",
              "| Документ | Редактор | Результат | Примечания |", "|---|---|---|---|"]
    for r in results:
        verdict = "ok" if not r["problems"] else "; ".join(r["problems"])
        lines.append(f"| {r['path']} | {r['kind']} | {verdict} | {'; '.join(r['notes'])} |")
    return "\n".join(lines) + "\n"


def _quiet_dialogs():
    """Модальные окна в проверке не показываются: ошибки записываются в отчёт через исключение."""
    from PySide6.QtWidgets import QMessageBox

    def fail(*a, **k):
        raise RuntimeError(f"окно ошибки: {a[2] if len(a) > 2 else a}")

    QMessageBox.critical = staticmethod(fail)
    QMessageBox.warning = staticmethod(fail)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Discard)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Проверка документов протоколов Дикенократии (DKP-DEV-001.19)")
    ap.add_argument("folder")
    ap.add_argument("--report")
    ap.add_argument("--source", default="")
    a = ap.parse_args(argv)
    profile = tempfile.mkdtemp(prefix="dkp-check-profile-")
    os.environ["DKP_PROFILE_DIR"] = profile  # не трогать настройки пользователя
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.platform == "win32" and os.environ["QT_QPA_PLATFORM"] == "offscreen":
        os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    _quiet_dialogs()
    from dkpreadeditor.mainwindow import MainWindow
    w = MainWindow()
    try:
        results = check_folder(w, a.folder)
    finally:
        w.close()
        shutil.rmtree(profile, ignore_errors=True)
    report = render_report(results, a.source)
    if a.report:
        Path(a.report).write_text(report, encoding="utf-8", newline="\n")
    print(report)
    del app
    return 0 if all(not r["problems"] for r in results) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
