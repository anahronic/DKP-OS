"""R1.3: ручное сохранение и аварийные копии.

Дефекты v0.1.0, воспроизведённые здесь:
* сохранение оставляло dirty=True (test_save_marks_clean);
* аварийная копия подменяла saved_path (test_snapshot_keeps_state).
"""
import os
import pickle
import shutil
import subprocess
import sys
import time

import numpy as np
import pytest

from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document, Layer
from dkpgraphics.core.text import make_text_payload
from dkpgraphics.io.native import (ProjectSaveError, RecoveryManager,
                                    load_document, save_document,
                                    write_project, _atomic_write_zip)


def make_doc(tmpdir, name="proj.dkpg"):
    doc = Document(80, 60, name="Проект")
    l = doc.new_raster("Фон")
    l.pixels[..., :3] = 0.5
    l.pixels[..., 3] = 1.0
    eng = EditEngine(doc)
    return doc, eng


class TestSaveSemantics:
    def test_save_marks_clean_and_path(self, tmp_path):
        doc, eng = make_doc(tmp_path)
        eng.fill_selection(doc.layers[0].layer_id, (1, 0, 0))
        assert doc.dirty
        p = save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        assert doc.saved_path == p["path"]
        assert not doc.dirty                      # v0.1.0: оставалось True
        assert eng.at_saved_state

    def test_snapshot_keeps_state(self, tmp_path):
        """Аварийная копия НЕ подменяет saved_path/dirty (дефект v0.1.0)."""
        doc, eng = make_doc(tmp_path)
        save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        main_path = doc.saved_path
        eng.fill_selection(doc.layers[0].layer_id, (0, 1, 0))
        rm = RecoveryManager(root=str(tmp_path / "rec"))
        out = rm.write_snapshot(doc, eng)
        assert doc.saved_path == main_path       # v0.1.0: подменялся
        assert doc.dirty                          # правки остаются
        assert out.startswith(str(tmp_path / "rec"))

    def test_edit_during_save_stays_dirty(self, tmp_path):
        doc, eng = make_doc(tmp_path)
        eng.fill_selection(doc.layers[0].layer_id, (1, 0, 0))
        marker = doc.journal_marker()
        # правка ВО ВРЕМЯ записи (после снятия маркера, до конца записи)
        import dkpgraphics.io.native as native
        real_write = native.write_project

        def slow_write(d, p, embed_composite=True, **kw):
            rep = real_write(d, p, embed_composite, **kw)
            eng.fill_selection(d.layers[0].layer_id, (0, 0, 1))
            return rep

        native.write_project = slow_write
        try:
            save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        finally:
            native.write_project = real_write
        assert doc.journal_marker() > marker
        assert doc.dirty, "правка во время записи должна оставаться изменённой"

    def test_write_failure_keeps_previous(self, tmp_path):
        doc, eng = make_doc(tmp_path)
        p = save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        good = open(p["path"], "rb").read()
        # ошибка ДО окончательной замены: цель — каталог (replace не пройдёт)
        with pytest.raises(Exception):
            save_document(doc, str(tmp_path), engine=eng)
        # прежний файл полностью читаем
        assert open(p["path"], "rb").read() == good
        assert load_document(p["path"]).width == 80
        # путь и несохранённые правки сохранены
        eng.fill_selection(doc.layers[0].layer_id, (1, 1, 0))
        # отказ записи: родительский компонент пути — ФАЙЛ (makedirs падает)
        with pytest.raises(Exception):
            save_document(doc, str(p["path"]) + "/x/y.dkpg", engine=eng)
        assert doc.saved_path == p["path"]
        assert doc.dirty
        # повтор сохранения после ошибки — успешен
        save_document(doc, str(tmp_path / "p2.dkpg"), engine=eng)
        assert not doc.dirty

    def test_symlink_target_refused(self, tmp_path):
        doc, eng = make_doc(tmp_path)
        real = tmp_path / "real.dkpg"
        save_document(doc, str(real), engine=eng)
        link = tmp_path / "link.dkpg"
        link.symlink_to(real)
        with pytest.raises(ProjectSaveError):
            _atomic_write_zip(str(link), lambda p: None)

    def test_atomic_no_temp_left(self, tmp_path):
        doc, eng = make_doc(tmp_path)
        save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        assert not [f for f in os.listdir(tmp_path) if ".~dkpg" in f]


class TestRecovery:
    def _dirty_doc(self, name="photo.png", path=None, w=64):
        doc = Document(w, w, name=name)
        doc.new_raster("L")
        doc.saved_path = path
        eng = EditEngine(doc)
        eng.fill_selection(doc.layers[0].layer_id, (0.4, 0.6, 0.8))
        return doc, eng

    def test_same_name_independent(self, tmp_path):
        rm = RecoveryManager(root=str(tmp_path))
        d1, e1 = self._dirty_doc(name="photo.png",
                                  path=str(tmp_path / "a" / "photo.png"))
        d2, e2 = self._dirty_doc(name="photo.png",
                                  path=str(tmp_path / "b" / "photo.png"),
                                  w=48)
        rm.write_snapshot(d1, e1)
        rm.write_snapshot(d2, e2)
        found = rm.find_recovery()
        assert len(found) == 2
        assert found[0]["recovery_id"] != found[1]["recovery_id"]
        by_path = {f["original_path"]: f for f in found}
        doc1, _ = rm.load_recovery(by_path[str(tmp_path / "a" / "photo.png")]["file"])
        doc2, _ = rm.load_recovery(by_path[str(tmp_path / "b" / "photo.png")]["file"])
        assert doc1.width == 64 and doc2.width == 48   # независимы
        assert doc1.recovery_id != doc2.recovery_id

    def test_snapshot_stores_path_dirty_history(self, tmp_path):
        rm = RecoveryManager(root=str(tmp_path))
        doc, eng = self._dirty_doc(path=str(tmp_path / "p.dkpg"))
        t = Layer(layer_id="L-t", kind="text",
                  payload=make_text_payload("שלום", size=20))
        doc.add_layer(t)
        eng.fill_selection(doc.layers[0].layer_id, (1, 0, 0))
        rm.write_snapshot(doc, eng)
        found = rm.find_recovery()[0]
        assert found["original_path"] == str(tmp_path / "p.dkpg")
        assert found["dirty"] is True
        d2, txns = rm.load_recovery(found["file"])
        assert d2.layer("L-t").payload["text"] == "שלום"
        assert len(txns) == 2
        eng2 = rm.restore_engine(d2, txns)
        assert eng2.can_undo
        eng2.undo()   # undo-история работает после восстановления
        assert d2.layers[0].pixels[..., 1].max() < 0.99

    def test_unnamed_doc_recovered(self, tmp_path):
        rm = RecoveryManager(root=str(tmp_path))
        doc, eng = self._dirty_doc()          # saved_path=None → безымянный
        rm.write_snapshot(doc, eng)
        found = rm.find_recovery()
        assert len(found) == 1
        assert found[0]["title"] == "photo.png" or \
            found[0]["original_path"] is None
        d2, _ = rm.load_recovery(found[0]["file"])
        assert d2.layers[0].pixels[..., 2].max() > 0.7    # правка жива

    def test_cleanup_moments(self, tmp_path):
        rm = RecoveryManager(root=str(tmp_path))
        doc, eng = self._dirty_doc(path=str(tmp_path / "p.dkpg"))
        rm.write_snapshot(doc, eng)
        assert len(rm.find_recovery()) == 1
        # успешное сохранение — копия очищается
        save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        rm.clear_for(doc)
        assert len(rm.find_recovery()) == 0
        # отказ от правок — тоже
        doc2, eng2 = self._dirty_doc(path=str(tmp_path / "q.dkpg"))
        rm.write_snapshot(doc2, eng2)
        rm.clear_for(doc2)
        assert len(rm.find_recovery()) == 0

    def test_sigkill_separate_process(self, tmp_path):
        """A4/R1.3: принудительное завершение ОТДЕЛЬНОГО процесса после
        подтверждённой записи аварийных копий; восстановление в новом."""
        rec_root = tmp_path / "rec"
        ready = tmp_path / "ready"
        child = tmp_path / "child.py"
        proj = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        child.write_text('''
import sys, time
sys.path.insert(0, {proj!r})
from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document
from dkpgraphics.io.native import RecoveryManager
rm = RecoveryManager(root={root!r})
# 1) безымянный документ с правкой
d1 = Document(40, 40, name="Без имени")
d1.new_raster("L")
e1 = EditEngine(d1)
e1.fill_selection(d1.layers[0].layer_id, (1, 0, 0))
# 2) сохранённый документ, затем изменённый
d2 = Document(50, 50, name="saved.dkpg", )
d2.new_raster("L")
e2 = EditEngine(d2)
e2.fill_selection(d2.layers[0].layer_id, (0, 1, 0))
from dkpgraphics.io.native import save_document
save_document(d2, {saved!r}, engine=e2)
e2.fill_selection(d2.layers[0].layer_id, (0, 0, 1))
rm.write_snapshot(d1, e1)
rm.write_snapshot(d2, e2)
open({ready!r}, "w").write("ok")     # подтверждение записи обеих копий
while True:
    time.sleep(0.1)                 # «работа» до принудительного завершения
'''.format(proj=proj, root=str(rec_root), saved=str(tmp_path / "saved.dkpg"),
           ready=str(ready)))
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.Popen([sys.executable, str(child)], env=env)
        deadline = time.time() + 30
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "аварийные копии не подтверждены"
        time.sleep(0.3)   # процесс живёт после записи копий
        proc.kill()       # SIGKILL
        proc.wait()
        # НОВЫЙ процесс: обнаружение и восстановление
        rm = RecoveryManager(root=str(rec_root))
        found = rm.find_recovery()
        assert len(found) == 2
        unnamed = [f for f in found if f["original_path"] is None]
        saved = [f for f in found if f["original_path"] is not None]
        assert len(unnamed) == 1 and len(saved) == 1
        d_new, tx_new = rm.load_recovery(unnamed[0]["file"])
        assert d_new.layers[0].pixels[..., 0].max() > 0.99
        d_saved, tx_saved = rm.load_recovery(saved[0]["file"])
        assert d_saved.layers[0].pixels[..., 2].max() > 0.99
        eng = rm.restore_engine(d_saved, tx_saved)
        assert eng.can_undo
        eng.undo()   # продолжение редактирования после сбоя
        assert d_saved.layers[0].pixels[..., 1].max() > 0.99
