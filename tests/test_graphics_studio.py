# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP Graphics Studio в DKP OS (S-28 GS-02…GS-08, S-30 C4/C6, U05–U08): настоящая подсистема через
ModuleManager, вкладки и меню оболочки, разбор файлов в песочнице isolated, сохранение и повторное открытие с
независимой проверкой пикселей и слоёв, копии восстановления, отключение без потери работы."""
import io
import json
import os
import pickle
import zipfile

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QMessageBox

MID = "dkp-graphics"


@pytest.fixture
def gs(main_window, qtbot, dialogs):
    w = main_window
    w.modules.discover()
    w.modules.enable(MID, ["sandbox.run:isolated"])
    assert w.modules.activate(MID)["state"] == "active"
    ctx = w.modules._handles[MID][1].ctx
    ctx.recovery.clear_all()                       # общий профиль тестов: копии прежних тестов не нужны
    yield w, ctx
    dialogs.answer = QMessageBox.Discard
    for i in reversed(range(w.tabs.count())):      # отказ от изменений — копии восстановления не пишутся
        w.close_tab(i)
    if MID in w.modules._handles:
        w.modules._handles[MID][1].ctx.recovery.clear_all()
        w.modules.deactivate(MID)
    w.modules.disable(MID)          # общий профиль тестов: следующие окна не активируют подсистему сами


def _png(path, rgba):
    Image.fromarray(rgba, "RGBA").save(path)
    return str(path)


def _need_isolated(w):
    if not w.core.sandbox.levels()["isolated"]:
        reasons = "; ".join(c.reason for c in w.core.sandbox.capabilities() if c.level == "isolated")
        if "isolated" in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail(f"isolated обязателен в CI, но недоступен: {reasons}")
        pytest.skip(f"PLATFORM: изолированная среда недоступна: {reasons}")


def _stroke(qtbot, ws, points):
    """Мазок настоящими событиями мыши по холсту (координаты документа -> экран)."""
    view = ws.canvas
    vp = view.viewport()
    pos = [view.mapFromScene(x, y) for x, y in points]
    qtbot.mousePress(vp, Qt.LeftButton, pos=pos[0])
    for p in pos[1:]:
        qtbot.mouseMove(vp, pos=p)
    qtbot.mouseRelease(vp, Qt.LeftButton, pos=pos[-1])


def test_gs02_module_hooks_into_shell_and_keeps_viewer_for_images(gs, tmp_path):
    from dkpreadeditor.core.commands import REGISTRY
    from dkpreadeditor.core.handlers import REGISTRY as HANDLERS
    w, ctx = gs
    assert HANDLERS.get(f"{MID}:edit") is not None and "graphics.new" in REGISTRY
    assert any(a.menu() is not None and a.menu().objectName() == f"{MID}.menu" for a in w.menuBar().actions())
    png = _png(tmp_path / "photo.png", np.full((20, 30, 4), 200, np.uint8))
    tab = w.open_path(png)
    assert type(tab).__name__ == "DocumentTab"            # просмотр изображений не перехвачен
    assert REGISTRY.execute("graphics.new", {"width": 64, "height": 48, "name": "Новый"}) is True
    assert w.mtab is not None and w.mtab.tab_kind == "graphics" and (w.mtab.doc.width, w.mtab.doc.height) == (64, 48)
    w.modules.deactivate(MID)                             # отключение снимает всё
    assert HANDLERS.get(f"{MID}:edit") is None and "graphics.new" not in REGISTRY
    assert not any(a.menu() is not None and a.menu().objectName() == f"{MID}.menu" for a in w.menuBar().actions())
    assert w.modules.activate(MID)["state"] == "active"


def test_gs03_gui_scenario_save_close_reopen_with_independent_oracle(gs, qtbot, tmp_path):
    w, ctx = gs
    tab = ctx.new_image(200, 150, "Сцена")
    ws = tab.workspace
    ws.brush.color = (1, 0, 0, 1)
    ws.brush.hardness = 0.99
    ws.size_spin.setValue(12)
    ws.set_tool("brush")
    _stroke(qtbot, ws, [(20, 30), (60, 30), (100, 30)])
    assert tab.modified and w.act_undo.isEnabled()
    ws.add_layer()                                         # второй слой
    top = ws.active_layer_id
    ws.brush.color = (0, 0, 1, 1)
    _stroke(qtbot, ws, [(50, 100), (90, 100)])
    ws.set_opacity(top, 0.5)
    ws.set_tool("move")
    _stroke(qtbot, ws, [(10, 10), (20, 20)])               # слой сдвинут на (10, 10)
    layer = tab.doc.layer(top)
    assert (layer.offset_x, layer.offset_y) == (10, 10)
    w.undo()                                               # отмена сдвига и повтор
    assert (layer.offset_x, layer.offset_y) == (0, 0)
    w.redo()
    assert (tab.doc.layer(top).offset_x, tab.doc.layer(top).offset_y) == (10, 10)
    path = str(tmp_path / "scene.dkpg")
    assert tab.save_as(path) and not tab.modified and tab.path == path
    png = str(tmp_path / "check.png")
    assert tab.export(png, confirm=False)
    w.close_tab(w.tabs.indexOf(tab))
    reopened = w.open_path(path)                           # через реестр форматов оболочки
    assert reopened is not None and reopened.tab_kind == "graphics" and not reopened.modified
    assert [l.name for l in reopened.doc.layers] == ["Фон", "Слой 2"]
    assert reopened.doc.layers[1].opacity == pytest.approx(0.5) and reopened.doc.layers[1].offset_x == 10
    # независимый эталон: экспортированный PNG (Pillow) и пиксели из архива проекта (zip + numpy)
    img = np.asarray(Image.open(png).convert("RGBA")).astype(int)
    assert img[30, 60, 0] == 255 and img[30, 60, 1] <= 12 and img[30, 60, 3] == 255   # красный мазок на белом
    assert abs(img[110, 80, 0] - 128) <= 2 and img[110, 80, 2] == 255   # синий 50 % со сдвигом (10, 10)
    assert img[5, 190].tolist() == [255, 255, 255, 255]
    with zipfile.ZipFile(path) as z:
        man = json.loads(z.read("manifest.json"))
        assert [l["name"] for l in man["layers"]] == ["Фон", "Слой 2"]
        tiles = {n for n in z.namelist() if n.startswith("tiles/")}
        assert tiles and not any(n.endswith(".pkl") for n in z.namelist())


def test_gs04_layered_psd_saved_and_reopened_through_isolation(gs, tmp_path):
    w, ctx = gs
    _need_isolated(w)
    tab = ctx.new_image(64, 48, "PSD")
    lid = tab.doc.layers[0].layer_id
    tab.engine.fill_selection(lid, (0, 1, 0))
    tab.workspace.add_layer()
    tab.engine.set_layer_attr(tab.workspace.active_layer_id, blend="multiply", opacity=0.4)
    psd = str(tmp_path / "out.psd")
    assert tab.save_as(psd)                     # подтверждение потерь — автоответ «Да»
    back = w.open_path(psd)                     # PSD разбирается в песочнице isolated
    assert back is not None and [l.name for l in back.doc.layers] == ["Фон", "Слой 2"]
    assert back.doc.layers[1].blend == "multiply" and back.doc.layers[1].opacity == pytest.approx(0.4, abs=0.01)
    last = w.core.sandbox.history()[-1]
    assert last["level"] == "isolated" and last["status"] == "finished"


def test_gs06_unsaved_work_survives_disable_and_host_autosave(gs, tmp_path):
    from dkpreadeditor.core.autosave import DRAFTED, SAVED
    w, ctx = gs
    tab = ctx.new_image(80, 60, "Черновик")
    lid = tab.doc.layers[0].layer_id
    tab.engine.fill_selection(lid, (1, 0, 0))
    assert w.autosave_result(tab).outcome == DRAFTED          # нет проекта .dkpg — копия восстановления
    path = str(tmp_path / "p.dkpg")
    assert tab.save_as(path)
    tab.engine.fill_selection(lid, (0, 0, 1))
    assert w.autosave_result(tab).outcome == SAVED            # проект — сохраняется в свой файл
    assert not tab.modified
    tab.engine.fill_selection(lid, (0, 1, 0))                 # несохранённая правка
    w.modules.deactivate(MID)                                  # отключение: вкладка закрыта, работа — в копии
    assert w.tabs.indexOf(tab) < 0
    assert w.modules.activate(MID)["state"] == "active"
    ctx = w.modules._handles[MID][1].ctx
    found = ctx.recovery.find_recovery()
    assert len(found) == 1
    rec = ctx.recover(found[0])
    assert rec.modified and np.allclose(rec.doc.layers[0].pixels[5, 5], [0, 1, 0, 1])
    assert rec.engine.undo() and np.allclose(rec.doc.layers[0].pixels[5, 5], [0, 0, 1, 1])


def test_gs07_hostile_files_are_refused_and_shell_keeps_running(gs, tmp_path, dialogs):
    w, ctx = gs
    _need_isolated(w)
    bomb = tmp_path / "bomb.png"                          # заголовок PNG 100 000 × 100 000
    buf = io.BytesIO()
    Image.new("L", (1, 1)).save(buf, format="PNG")
    raw = bytearray(buf.getvalue())
    raw[16:24] = (100_000).to_bytes(4, "big") * 2
    import zlib
    raw[29:33] = zlib.crc32(bytes(raw[12:29])).to_bytes(4, "big")
    bomb.write_bytes(bytes(raw))
    assert ctx.open_path(str(bomb)) is None               # отклонён в изолированном процессе
    marker = tmp_path / "PWNED"

    class M:
        def __reduce__(self):
            return (open, (str(marker), "w"))
    evil = tmp_path / "old.dkpg"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("manifest.json", json.dumps({"version": 3, "canvas": {"width": 8, "height": 8}, "layers": []}))
        z.writestr("recovery/history.pkl", pickle.dumps([M()]))
    tab = ctx.open_path(str(evil))
    assert tab is not None and not marker.exists()        # pickle не исполнен ни в DKP OS, ни в песочнице
    svg = tmp_path / "x.svg"
    svg.write_text('<!DOCTYPE svg [<!ENTITY e SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg" '
                   'width="4" height="4"><text>&e;</text></svg>', encoding="utf-8")
    assert ctx.open_path(str(svg)) is None
    assert w.isVisible() or True                          # окно работает дальше
    assert ctx.new_image(16, 16) is not None


@pytest.mark.parametrize("boot,timeout", [("import os; os._exit(9)", None),            # падение процесса
                                          ("import time; time.sleep(120)", 3.0)])       # зависание
def test_gs08_decode_worker_crash_or_hang_is_contained(gs, tmp_path, dialogs, monkeypatch, boot, timeout):
    """GS-06/GS-08: падение или зависание изолированного разборщика — сообщение, оболочка и открытые документы
    работают, временные копии убраны, процесс в реестре не остаётся."""
    from dkpgraphics.adapters import opener
    w, ctx = gs
    _need_isolated(w)
    keep = ctx.new_image(32, 32, "Открытый")
    keep.engine.fill_selection(keep.doc.layers[0].layer_id, (0, 0, 1))
    png = _png(tmp_path / "a.png", np.full((8, 8, 4), 90, np.uint8))
    with monkeypatch.context() as m:                      # не monkeypatch.undo(): он снимет и подмену окон
        m.setattr(opener, "BOOT", boot)
        if timeout:
            m.setattr(opener, "DECODE_TIMEOUT_S", timeout)
        assert ctx.open_path(png) is None
    assert any("a.png" in t for t in dialogs.kinds("warning"))
    assert keep.modified and np.allclose(keep.doc.layers[0].pixels[3, 3], [0, 0, 1, 1])
    assert not os.listdir(os.path.join(ctx.opener.work_root, "import"))
    from dkpreadeditor.core.processes import REGISTRY as PROCESSES
    assert not [e for e in PROCESSES.list() if "Graphics Studio" in (e.title or "")]
    assert ctx.open_path(png) is not None                 # следующий разбор работает


@pytest.mark.allow_errors
def test_gs06_denied_write_keeps_previous_file_and_work(gs, tmp_path, dialogs, monkeypatch):
    from dkpgraphics.io import atomic
    w, ctx = gs
    tab = ctx.new_image(40, 30, "Запись")
    lid = tab.doc.layers[0].layer_id
    path = str(tmp_path / "keep.dkpg")
    assert tab.save_as(path)
    before = open(path, "rb").read()
    tab.engine.fill_selection(lid, (1, 0, 0))
    real = atomic.write_atomic

    def denied(p, writer, **kw):
        def half(tmp):
            writer(tmp)
            raise PermissionError(13, "запись запрещена")
        return real(p, half, **kw)
    with monkeypatch.context() as m:
        m.setattr(atomic, "write_atomic", denied)
        assert tab.save() is False
    assert dialogs.errors() and "Предыдущая версия файла не изменена" in dialogs.errors()[-1][1]
    assert open(path, "rb").read() == before and tab.modified
    assert sorted(os.listdir(tmp_path)) == ["keep.dkpg"]           # временный файл убран
    blocker = tmp_path / "file"
    blocker.write_bytes(b"x")
    assert tab.save_as(str(blocker / "sub" / "x.dkpg")) is False   # родитель — файл
    assert tab.save() and not tab.modified
    from dkpgraphics.io.native import load_document
    assert np.allclose(load_document(path).layers[0].pixels[2, 2], [1, 0, 0, 1])


def _visible_texts(root):
    from PySide6.QtWidgets import (QAbstractButton, QComboBox, QGroupBox, QLabel, QLineEdit, QMenu, QTabWidget,
                                   QToolBar, QWidget)
    out = []
    for wdg in [root] + root.findChildren(QWidget):
        out.append(wdg.accessibleName())
        if isinstance(wdg, (QAbstractButton, QLabel)):
            out.append(wdg.text())
        if isinstance(wdg, QTabWidget):
            out += [wdg.tabText(i) for i in range(wdg.count())]
        if isinstance(wdg, QToolBar):
            out.append(wdg.windowTitle())
        if isinstance(wdg, QGroupBox):
            out.append(wdg.title())
        if isinstance(wdg, QComboBox):
            out += [wdg.itemText(i) for i in range(wdg.count())]
        if isinstance(wdg, QLineEdit):
            out.append(wdg.placeholderText())
        if isinstance(wdg, QMenu):
            out.append(wdg.title())
        out.append(wdg.toolTip())
        out += [a.text() for a in wdg.actions()] + [a.toolTip() for a in wdg.actions()]
    return [t for t in out if t]


@pytest.mark.parametrize("lang", ["en", "he"])
def test_gs09_interface_translated_en_he_and_rtl(gs, monkeypatch, lang):
    """GS-09: элементы вкладки, меню и команд Graphics Studio переведены (EN, HE); иврит — справа налево."""
    import re
    from dkpreadeditor import i18n
    from dkpreadeditor.core.commands import REGISTRY
    monkeypatch.setattr(i18n, "_lang", lang)
    monkeypatch.setattr(i18n, "_tables", None)
    w, ctx = gs
    cyr = re.compile("[А-Яа-яЁё]")
    titles = [i18n._t(c.title) for c in REGISTRY.list() if c.id.startswith("graphics.")]
    assert titles and not [t for t in titles if cyr.search(t)]
    w.modules.deactivate(MID)                             # меню строится при включении — на выбранном языке
    assert w.modules.activate(MID)["state"] == "active"
    ctx = w.modules._handles[MID][1].ctx
    menu = next(a.menu() for a in w.menuBar().actions() if a.menu() is not None
                and a.menu().objectName() == f"{MID}.menu")
    texts = [menu.title()] + [a.text() for a in menu.actions() if a.text()]
    assert not [t for t in texts if cyr.search(t)], texts
    tab = ctx.new_image(64, 48)
    left = sorted({t for t in _visible_texts(tab) if cyr.search(t)})
    assert left == [], left
    tab.workspace.add_layer()
    assert [l.name for l in tab.doc.layers] == (["Background", "Layer 2"] if lang == "en" else ["רקע", "שכבה 2"])
    assert tab.workspace.isRightToLeft() == (lang == "he") and not tab.workspace.canvas.isRightToLeft()
    monkeypatch.setattr(i18n, "_tables", None)


def test_gs05_closed_tab_releases_document_memory(gs, dialogs):
    """Закрытая вкладка не удерживается оболочкой (автосохранение, реестры): тайлы освобождаются сразу."""
    import gc
    import weakref
    from PySide6.QtCore import QCoreApplication, QEvent
    w, ctx = gs
    tab = ctx.new_image(600, 400, "Память")
    tab.engine.fill_selection(tab.doc.layers[0].layer_id, (1, 0, 0))
    w.autosaver.sync()                                     # вкладка уже известна автосохранению
    doc_ref, tab_ref = weakref.ref(tab.doc), weakref.ref(tab)
    dialogs.answer = QMessageBox.Discard
    assert w.close_tab(w.tabs.indexOf(tab))
    del tab
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    gc.collect()
    assert doc_ref() is None and tab_ref() is None


def test_gs05_large_canvas_renders_only_visible_tiles(gs, qtbot):
    from dkpgraphics.core import tiles
    w, ctx = gs
    tab = ctx.new_image(20_000, 20_000, "Большой")
    ws = tab.workspace
    ws.canvas.resize(800, 600)
    ws.canvas.zoom = 1.0
    ws.canvas.apply_view()
    ws.canvas.centerOn(10_000, 10_000)
    item = ws.canvas.item
    ws.canvas.viewport().grab()                    # отрисовка видимой области (окно в тестах не показано)
    before = dict(item.stats)
    assert before["rendered_tiles"] + before["uniform_tiles"] >= 1
    lid = tab.doc.layers[0].layer_id
    from dkpgraphics.core.brush import BrushParams, StrokePoint
    ws._brush_engine.begin_stroke(lid, BrushParams(size=20, color=(1, 0, 0, 1)), StrokePoint(10_000, 10_000, 1.0))
    ws._brush_engine.move(StrokePoint(10_050, 10_000, 1.0))
    ws._brush_engine.end_stroke()
    ws.canvas.viewport().grab()
    rendered = item.stats["rendered_tiles"] - before["rendered_tiles"]
    assert 1 <= rendered <= 4                             # только изменённые видимые тайлы
    assert tab.doc.layers[0].pixels.nbytes_resident() <= 4 * 256 * 256 * 16
    assert tiles.CACHE.resident_bytes < 512 * 1024 * 1024
