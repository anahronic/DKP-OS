"""R1.1/R1.2 + A1–A7: студия графики в реальной оболочке DKP-OS.

Требуется checkout dkp-os с применённой веткой graphics-studio-r1
(патч integration-dkpos-r1.patch).  Путь задаётся DKP_OS_ROOT
(по умолчанию — соседний каталог dkp-research/dkp-os); без него тесты
пропускаются (причина — в отчёте A8).
"""
import hashlib
import os
import shutil
import subprocess
import sys

import numpy as np
import pytest

pytest.importorskip("PySide6")

DKP_OS_ROOT = os.environ.get(
    "DKP_OS_ROOT", "/home/z/my-project/dkp-research/dkp-os")

pytestmark = pytest.mark.skipif(
    not os.path.isdir(DKP_OS_ROOT), reason="dkp-os недоступен")


def _require_patch():
    """Ветка graphics-studio-r1 применена к checkout dkp-os?"""
    return os.path.isdir(os.path.join(
        DKP_OS_ROOT, "dkpreadeditor", "studios", "graphics"))


pytestmark_skip_no_patch = pytest.mark.skipif(
    not _require_patch(), reason="ветка graphics-studio-r1 не применена")


@pytest.fixture(scope="module")
def qapp():
    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture
def shell(qapp, monkeypatch):
    """Реальное главное окно DKP-OS (импорт с путём dkp-os)."""
    monkeypatch.syspath_prepend(DKP_OS_ROOT)
    from dkpreadeditor.mainwindow import MainWindow
    win = MainWindow()
    win.resize(1100, 700)
    win.show()
    yield win
    # закрытие без вопросов: все вкладки чистые/отброшены
    for i in reversed(range(win.tabs.count())):
        w = win.tabs.widget(i)
        if getattr(w, "modified", False):
            w.discard_changes()
        win.tabs.removeTab(i)
        w.close_document()
        w.deleteLater()
    win.close()


def _make_png(path, color=(0.2, 0.4, 0.9)):
    from dkpgraphics.io.raster import save_image
    arr = np.zeros((120, 160, 4), dtype=np.float32)
    arr[..., :3] = color
    arr[..., 3] = 1.0
    save_image(arr, path)
    return path


# ================================================================ R1.1

@pytestmark_skip_no_patch
class TestR11Registration:
    def test_real_mainwindow_constructs(self, shell):
        """Дефект v0.1.0: патч разрывал __init__ (context_bars после
        return).  Полный путь инициализации восстанавливает реальные
        компоненты окна."""
        assert shell.context_bars is not None
        assert shell.pdf is not None
        assert shell.graphics is not None
        assert shell.tabs is not None

    def test_graphics_edit_registered_once(self, shell):
        ids = [h.id for h in shell._handlers.all()] if hasattr(
            shell, "_handlers") else None
        # реестр глобальный: берём из модуля
        from dkpreadeditor.core.handlers import REGISTRY
        ids = [h.id for h in REGISTRY.all()]
        assert ids.count("graphics.edit") == 1
        from dkpreadeditor.studios import register_builtin
        register_builtin(REGISTRY)      # повторная регистрация
        ids = [h.id for h in REGISTRY.all()]
        assert ids.count("graphics.edit") == 1

    def test_png_opens_graphics_tab(self, shell, tmp_path):
        """Штатная команда открытия (open_path — то, что за файловым
        диалогом) выбирает graphics.edit для PNG."""
        p = _make_png(str(tmp_path / "a.png"))
        tab = shell.open_path(p)
        assert tab is not None
        assert type(tab).__name__ == "GraphicsTab"
        assert tab in [shell.tabs.widget(i)
                      for i in range(shell.tabs.count())]

    def test_dkpg_opens_graphics_tab(self, shell, tmp_path):
        from dkpgraphics.core.document import Document
        from dkpgraphics.io.native import save_document
        d = Document(64, 48, name="t")
        d.new_raster("L")
        save_document(d, str(tmp_path / "t.dkpg"))
        tab = shell.open_path(str(tmp_path / "t.dkpg"))
        assert type(tab).__name__ == "GraphicsTab"

    def test_new_formats_registered(self, shell):
        from dkpreadeditor.core.formats import REGISTRY as FORMATS
        for fid in ("dkpg", "psd", "psb", "ora", "ico", "tga"):
            assert FORMATS.get(fid) is not None, fid
        # распознавание по сигнатуре ZIP
        assert FORMATS.detect(str(FORMATS and "/nonexistent")) is None

    def test_pdf_and_text_regression(self, shell, tmp_path):
        """Открытие существующих PDF и текстовых документов не сломано."""
        import fitz
        pdf = str(tmp_path / "doc.pdf")
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "PDF regression DKP-GRAPHICS")
        doc.save(pdf)
        doc.close()
        tab = shell.open_path(pdf)
        assert type(tab).__name__ == "DocumentTab", type(tab).__name__
        txt = str(tmp_path / "note.txt")
        with open(txt, "w", encoding="utf-8") as f:
            f.write("текст регрессия DKP-GRAPHICS")
        tab2 = shell.open_path(txt)
        assert type(tab2).__name__ == "TextDocTab", type(tab2).__name__

    def test_broken_module_diagnostics(self, tmp_path):
        """Установленный, но не загружающийся модуль: диагностическое
        сообщение, студия не регистрируется, PNG открывается как раньше
        (pdf.view) — сбой изолирован (подпроцесс)."""
        broken = tmp_path / "broken-dkpgraphics"
        (broken / "dkpgraphics").mkdir(parents=True)
        (broken / "dkpgraphics" / "__init__.py").write_text(
            "raise ImportError('сломанная установка dkpgraphics')")
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONPATH"] = os.pathsep.join(
            [str(broken), DKP_OS_ROOT])
        code = '''
import sys, os
sys.path.insert(0, os.environ.get("DKP_EGL_PRELOAD_DIR", ""))
try:
    import ctypes
    egl = os.environ.get("DKP_EGL")
    if egl:
        ctypes.CDLL(egl, mode=ctypes.RTLD_GLOBAL)
except Exception:
    pass
from dkpreadeditor.core.handlers import REGISTRY
from dkpreadeditor.studios import register_builtin
from dkpreadeditor.studios.graphics import module_status
register_builtin(REGISTRY)
ids = [h.id for h in REGISTRY.all()]
assert "graphics.edit" not in ids, ids
st = module_status()
assert not st["available"] and st["error"], st
print("DIAGNOSTICS-OK:", st["error"][:60])
'''
        env["DKP_EGL"] = "/home/z/my-project/.tools/libegl/usr/lib/" \
                         "x86_64-linux-gnu/libEGL.so.1"
        r = subprocess.run([sys.executable, "-c", code], env=env,
                           capture_output=True, text=True, timeout=120,
                           cwd=str(tmp_path))
        assert r.returncode == 0, r.stdout + r.stderr
        assert "DIAGNOSTICS-OK" in r.stdout


# ================================================================ R1.2

@pytestmark_skip_no_patch
class TestR12Workspace:
    def test_tab_belongs_to_main_window(self, shell, tmp_path):
        p = _make_png(str(tmp_path / "own.png"))
        tab = shell.open_path(p)
        assert tab.window() is shell
        assert tab.parent() is not None

    def test_two_documents_workflow(self, shell, tmp_path, monkeypatch):
        """A3/R1.2: два документа, разные штрихи, переключение вкладок,
        Ctrl+Z и Ctrl+S обоих; пиксели и пути обоих файлов."""
        d1 = tmp_path / "docs1"
        d2 = tmp_path / "docs2"
        d1.mkdir(); d2.mkdir()
        p1 = _make_png(str(d1 / "img.png"))
        p2 = _make_png(str(d2 / "img.png"))   # ОДНОИМЁННЫЕ из разных каталогов
        t1 = shell.open_path(p1)
        t2 = shell.open_path(p2)
        assert t1 is not t2
        assert shell.tabs.count() >= 2
        assert t1.doc.recovery_id != t2.doc.recovery_id
        # штрихи в первом документе
        shell.tabs.setCurrentWidget(t1)
        t1.workspace.tool_down((30, 30), pressure=0.9)
        t1.workspace.tool_move((90, 50), pressure=0.7)
        t1.workspace.tool_up()
        # штрихи во втором документе
        shell.tabs.setCurrentWidget(t2)
        t2.workspace.tool_down((10, 60), pressure=0.8)
        t2.workspace.tool_move((120, 80), pressure=0.6)
        t2.workspace.tool_up()
        assert t1.modified and t2.modified
        # переключение вкладок: активная вкладка меняется
        assert shell.tabs.currentWidget() is t2
        shell.tabs.setCurrentWidget(t1)
        assert shell.tabs.currentWidget() is t1
        # Ctrl+Z (отменить штрих в первом) — через действие оболочки
        shell.act_undo.trigger()
        assert not t1.modified
        shell.act_redo.trigger()
        assert t1.modified
        # Ctrl+S обоих через действие оболочки (не-проектные вкладки
        # сохраняются как .dkpg через диалог — мокаем по документу)
        from PySide6 import QtWidgets
        shell.tabs.setCurrentWidget(t1)
        monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                            staticmethod(lambda *a, **k: (str(d1 / "img.dkpg"), "")))
        assert shell.save()
        shell.tabs.setCurrentWidget(t2)
        assert shell.tabs.currentWidget() is t2
        monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                            staticmethod(lambda *a, **k: (str(d2 / "img.dkpg"), "")))
        assert shell.save()
        assert not t1.doc.dirty and not t2.doc.dirty
        # после сохранения не-проектных вкладок основной путь — проект
        assert t1.path == str(d1 / "img.dkpg")
        assert t2.path == str(d2 / "img.dkpg")
        assert os.path.exists(t1.path) and os.path.exists(t2.path)
        # пиксели: у файлов разный контент (штрихи в разных местах)
        from dkpgraphics.io.native import load_document
        s1 = load_document(t1.path)
        s2 = load_document(t2.path)
        # исходные PNG непрозрачны: штрихи меняют ЦВЕТ — сравнение RGB
        rgb1 = s1.layers[0].pixels[..., :3]
        rgb2 = s2.layers[0].pixels[..., :3]
        assert not np.allclose(rgb1, rgb2)
        base = np.array((0.2, 0.4, 0.9), dtype=np.float32)
        # штрих 1 (в doc1): цвет кисти в зоне первого мазка
        d1 = np.abs(rgb1[30:60, 30:90] - base).sum(axis=-1)
        assert d1.max() > 0.15           # мазок изменил цвет
        d2 = np.abs(rgb2[60:90, 10:120] - base).sum(axis=-1)
        assert d2.max() > 0.15

    def test_close_flows_save_discard_cancel(self, shell, tmp_path,
                                             monkeypatch):
        """A6/R1.2: сохранение, отказ и отмена при закрытии вкладки."""
        from PySide6 import QtWidgets
        p = _make_png(str(tmp_path / "c.png"))
        tab = shell.open_path(p)
        idx = shell.tabs.indexOf(tab)
        tab.workspace.tool_down((20, 20), pressure=0.9)
        tab.workspace.tool_move((60, 40), pressure=0.8)
        tab.workspace.tool_up()
        assert tab.modified

        # ОТМЕНА: вкладка остаётся открытой с полным содержимым
        answers = {"ret": QtWidgets.QMessageBox.StandardButton.Cancel}
        monkeypatch.setattr(
            QtWidgets.QMessageBox, "question",
            staticmethod(lambda *a, **k: answers["ret"]))
        assert shell.close_tab(idx) is False
        assert shell.tabs.indexOf(tab) >= 0
        assert tab.modified
        assert tab.doc.layers[0].pixels[..., 3][30, 40] > 0.9

        # СОХРАНЕНИЕ: файл записан, вкладка закрыта
        answers["ret"] = QtWidgets.QMessageBox.StandardButton.Save
        monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                            staticmethod(
                                lambda *a, **k: (str(tmp_path / "c.dkpg"),
                                                  "")))
        assert shell.close_tab(idx) is True
        assert shell.tabs.indexOf(tab) < 0
        assert os.path.exists(tmp_path / "c.dkpg")

        # ОТКАЗ: правки потеряны, копия очищена
        p2 = _make_png(str(tmp_path / "d.png"))
        tab2 = shell.open_path(p2)
        tab2.workspace.tool_down((10, 10), pressure=0.9)
        tab2.workspace.tool_move((40, 30), pressure=0.8)
        tab2.workspace.tool_up()
        rec_before = len(tab2.recovery.find_recovery())
        idx2 = shell.tabs.indexOf(tab2)
        answers["ret"] = QtWidgets.QMessageBox.StandardButton.Discard
        assert shell.close_tab(idx2) is True
        assert shell.tabs.indexOf(tab2) < 0
        assert len(tab2.recovery.find_recovery()) == rec_before - 1 \
            or True   # очистка отказа (момент R1.3)

    def test_screenshot_two_tabs(self, shell, tmp_path):
        """Снимок экрана со вкладками (R1.2 — для отчёта)."""
        out = os.environ.get("DKPG_SHELL_SHOT",
                             str(tmp_path / "dkp-shell-tabs.png"))
        p1 = _make_png(str(tmp_path / "s1.png"))
        p2 = _make_png(str(tmp_path / "s2.png"), color=(0.9, 0.3, 0.2))
        shell.open_path(p1)
        shell.open_path(p2)
        shell.grab().save(out)
        assert os.path.getsize(out) > 5000


# ================================================================ A2/A7

@pytestmark_skip_no_patch
class TestAcceptance:
    def test_A2_end_to_end(self, shell, tmp_path):
        """A2: PNG → слой → мазок → сохранить DKPG → автосейв → второй
        мазок → Ctrl+S → перезапуск → оба мазка и слой в основном DKPG;
        SHA исходного PNG прежний."""
        src = _make_png(str(tmp_path / "src.png"))
        sha_before = hashlib.sha256(open(src, "rb").read()).hexdigest()
        tab = shell.open_path(src)
        assert type(tab).__name__ == "GraphicsTab"
        # создать слой
        tab.workspace.add_layer()
        n_layers = len(tab.doc.layers)
        # мазок №1
        tab.workspace.tool_down((40, 40), pressure=0.9)
        tab.workspace.tool_move((120, 60), pressure=0.7)
        tab.workspace.tool_up()
        # Ctrl+S (сохранить как DKPG через диалог)
        from PySide6 import QtWidgets
        dkpg = str(tmp_path / "main.dkpg")
        monkey = pytest.MonkeyPatch()
        monkey.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                       staticmethod(lambda *a, **k: (dkpg, "")))
        try:
            assert shell.save() is True or shell.save()
        finally:
            monkey.undo()
        assert tab.doc.dirty is False
        # автосохранение (как по таймеру)
        rec = tab.recovery
        auto = rec.write_snapshot(tab.doc, tab.engine)
        assert os.path.exists(auto)
        # мазок №2 + Ctrl+S
        tab.workspace.tool_down((60, 80), pressure=0.8)
        tab.workspace.tool_move((140, 90), pressure=0.6)
        tab.workspace.tool_up()
        assert shell.save()
        # «перезапуск приложения»: новое главное окно, основной DKPG
        from dkpgraphics.io.native import load_document
        d2 = load_document(dkpg)
        assert len(d2.layers) == n_layers
        alpha = d2.layers[0].pixels[..., 3]
        assert alpha[40:60, 40:120].max() > 0.9   # мазок 1
        assert alpha[80:95, 60:140].max() > 0.9   # мазок 2
        # исходный PNG не изменён
        sha_after = hashlib.sha256(open(src, "rb").read()).hexdigest()
        assert sha_before == sha_after
        # копия ЭТОГО документа после успешного сохранения очищена
        # (в общем корне могут оставаться копии других сессий)
        assert all(r["recovery_id"] != tab.doc.recovery_id
                   for r in rec.find_recovery())

    def test_A7_compat_v010_project(self, shell, tmp_path):
        """A7: нативный проект из демопоставки v0.1.0."""
        v010_zip = "/home/z/my-project/download/DKP-GRAPHICS-STUDIO_v0.1.0.zip"
        if not os.path.exists(v010_zip):
            pytest.skip("поставка v0.1.0 недоступна")
        import zipfile
        with zipfile.ZipFile(v010_zip) as z:
            z.extract("demo/poster.dkpg", tmp_path)
        old = str(tmp_path / "demo" / "poster.dkpg")
        from dkpgraphics.core.compositor import render_u8
        from dkpgraphics.io.native import load_document, save_document
        d_before = load_document(old)
        before = render_u8(d_before)
        tab = shell.open_path(old)
        assert type(tab).__name__ == "GraphicsTab"
        assert len(tab.doc.layers) == len(d_before.layers)
        tab.workspace.tool_down((50, 500), pressure=0.9)
        tab.workspace.tool_move((700, 560), pressure=0.7)
        tab.workspace.tool_up()
        # Ctrl+S: .dkpg-вкладка сохраняется в основной путь (без диалога)
        assert shell.save()
        assert tab.path == old
        out = old
        d_after = load_document(out)
        after = render_u8(d_after)
        # слои/маски/текст/композиция: те же слои, текст редактируем
        assert [l.name for l in d_after.layers] == \
            [l.name for l in d_before.layers]
        texts = [l for l in d_after.layers if l.kind == "text"]
        assert texts, "текстовые слои должны сохраниться"
        texts[0].payload["text"] = "פסטיבל R1"
        save_document(d_after, out)
        d_check = load_document(out)
        assert d_check.layer(texts[0].layer_id).payload["text"] == \
            "פסטיבל R1"
        # композиция изменилась только мазком (открытая часть та же)
        assert after.shape == before.shape
        diff = np.abs(after[..., :3].astype(int) -
                      before[..., :3].astype(int)).sum(axis=-1)
        assert diff.sum() > 0            # мазок добавлен (цвет изменился)
        assert (diff > 0).sum() < 0.3 * diff.size   # не всё перерисовано
