# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1.3 (поставщик) и DKP OS S-30 C2/GS-06/GS-07: сохранение, аварийные копии без pickle, недоверенные проекты.

Сохранены проверки поставщика (сохранение помечает документ чистым; копия не подменяет путь; два документа с
одинаковым именем; очистка копии), добавлены: история правок в JSON с отменой после восстановления, отказ
записи не меняет прежний файл, pickle в старой копии не исполняется, вредоносные архивы отклоняются до
выделения памяти."""
import hashlib
import io
import json
import os
import pickle
import subprocess
import sys
import zipfile

import numpy as np
import pytest

from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document
from dkpgraphics.core.text import make_text_payload
from dkpgraphics.io import atomic
from dkpgraphics.io.limits import UnsafeInput
from dkpgraphics.io.native import (ProjectCorruptionError, ProjectSaveError, RecoveryManager, load_document,
                                   save_document, write_project)


def make_doc():
    doc = Document(80, 60, name="Проект")
    l = doc.new_raster("Фон")
    l.pixels[..., :3] = 0.5
    l.pixels[..., 3] = 1.0
    return doc, EditEngine(doc)


class TestSaveSemantics:
    def test_save_marks_clean_and_path(self, tmp_path):
        doc, eng = make_doc()
        eng.fill_selection(doc.layers[0].layer_id, (1, 0, 0))
        assert doc.dirty
        p = save_document(doc, str(tmp_path / "p.dkpg"), engine=eng)
        assert doc.saved_path == p["path"] and not doc.dirty and eng.at_saved_state
        back = load_document(p["path"])
        assert np.allclose(back.layers[0].pixels[10, 10], [1, 0, 0, 1])

    def test_snapshot_keeps_state(self, tmp_path):
        doc, eng = make_doc()
        eng.fill_selection(doc.layers[0].layer_id, (0, 1, 0))
        rec = RecoveryManager(str(tmp_path / "rec"))
        rec.write_snapshot(doc, eng)
        assert doc.saved_path is None and doc.dirty

    def test_failed_write_keeps_previous_file(self, tmp_path, monkeypatch):
        doc, eng = make_doc()
        p = str(tmp_path / "keep.dkpg")
        save_document(doc, p)
        before = open(p, "rb").read()
        eng.fill_selection(doc.layers[0].layer_id, (0, 0, 1))

        def broken(path, writer, **kw):
            def half(tmp):
                writer(tmp)
                raise OSError("диск заполнен")
            return real(path, half, **kw)
        real = atomic.write_atomic
        monkeypatch.setattr(atomic, "write_atomic", broken)
        with pytest.raises(ProjectSaveError):
            save_document(doc, p)
        assert open(p, "rb").read() == before and doc.dirty
        assert sorted(os.listdir(tmp_path)) == ["keep.dkpg"]     # временный файл убран

    def test_symlink_target_refused(self, tmp_path):
        doc, _ = make_doc()
        real = tmp_path / "real.dkpg"
        save_document(doc, str(real))
        link = tmp_path / "link.dkpg"
        try:
            link.symlink_to(real)
        except OSError as e:
            pytest.skip(f"PLATFORM: символические ссылки недоступны: {e}")
        before = real.read_bytes()
        with pytest.raises(ProjectSaveError):
            write_project(doc, str(link))
        assert real.read_bytes() == before

    def test_hardlink_target_does_not_write_through(self, tmp_path):
        """Вариант с жёсткой ссылкой (работает на всех ОС): запись заменяет имя, второе имя хранит прежнее."""
        doc, eng = make_doc()
        real = tmp_path / "real.dkpg"
        save_document(doc, str(real))
        other = tmp_path / "other.dkpg"
        os.link(real, other)
        before = other.read_bytes()
        eng.fill_selection(doc.layers[0].layer_id, (1, 1, 0))
        save_document(doc, str(real))
        assert other.read_bytes() == before and real.read_bytes() != before


class TestRecovery:
    def test_recovery_restores_document_and_working_undo(self, tmp_path):
        doc, eng = make_doc()
        lid = doc.layers[0].layer_id
        eng.fill_selection(lid, (1, 0, 0))
        eng.set_layer_attr(lid, opacity=0.4)
        doc.add_layer(doc.layers[0].duplicate("L-copy"))
        rec = RecoveryManager(str(tmp_path / "rec"))
        out = rec.write_snapshot(doc, eng)
        with zipfile.ZipFile(out) as z:
            assert not any(n.endswith(".pkl") for n in z.namelist())
            m = json.loads(z.read("manifest.json"))
            assert m["history"]["version"] == 1 and len(m["history"]["undo"]) == 2
        d2, e2, warnings = rec.load_recovery(out)
        assert warnings == [] and d2.dirty and d2.recovery_id == doc.recovery_id
        assert d2.layer(lid).opacity == pytest.approx(0.4)
        assert e2.undo() and d2.layer(lid).opacity == pytest.approx(1.0)        # отмена после восстановления
        assert e2.undo() and np.allclose(d2.layer(lid).pixels[5, 5], [0.5, 0.5, 0.5, 1])
        assert e2.redo() and np.allclose(d2.layer(lid).pixels[5, 5], [1, 0, 0, 1])

    def test_two_documents_same_name_independent(self, tmp_path):
        rec = RecoveryManager(str(tmp_path / "rec"))
        a, ea = make_doc()
        b, eb = make_doc()
        ea.fill_selection(a.layers[0].layer_id, (1, 0, 0))
        eb.fill_selection(b.layers[0].layer_id, (0, 0, 1))
        rec.write_snapshot(a, ea)
        rec.write_snapshot(b, eb)
        found = rec.find_recovery()
        assert {r["recovery_id"] for r in found} == {a.recovery_id, b.recovery_id}

    def test_clear_after_save_and_discard(self, tmp_path):
        rec = RecoveryManager(str(tmp_path / "rec"))
        doc, eng = make_doc()
        eng.fill_selection(doc.layers[0].layer_id, (1, 0, 0))
        rec.write_snapshot(doc, eng)
        save_document(doc, str(tmp_path / "x.dkpg"), engine=eng)
        rec.clear_for(doc)
        assert rec.find_recovery() == []

    def test_killed_process_copy_is_recovered(self, tmp_path):
        """Аварийное завершение: дочерний процесс пишет копию и завершается принудительно (kill) — копия
        восстанавливается в другом процессе вместе с историей."""
        root = tmp_path / "rec"
        child = tmp_path / "child.py"
        child.write_text(
            "import sys, time\n"
            f"sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})\n"
            "from dkpgraphics.core.commands import EditEngine\n"
            "from dkpgraphics.core.document import Document\n"
            "from dkpgraphics.io.native import RecoveryManager\n"
            "doc = Document(40, 30, name='Аварийный')\n"
            "l = doc.new_raster('Фон')\n"
            "eng = EditEngine(doc)\n"
            "eng.fill_selection(l.layer_id, (0, 1, 0))\n"
            f"RecoveryManager({str(root)!r}).write_snapshot(doc, eng)\n"
            "print('READY', flush=True)\n"
            "time.sleep(60)\n", encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "-I", str(child)], stdout=subprocess.PIPE,
                                env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        try:
            assert proc.stdout.readline().strip() == b"READY"
        finally:
            proc.kill()
            proc.wait(20)
        found = RecoveryManager(str(root)).find_recovery()
        assert len(found) == 1 and found[0]["title"] == "Аварийный"
        d, e, _w = RecoveryManager(str(root)).load_recovery(found[0]["file"])
        assert np.allclose(d.layers[0].pixels[3, 3], [0, 1, 0, 1])
        assert e.undo() and d.layers[0].pixels[3, 3][3] == 0.0


# ------------------------------------------------------------------ недоверенные проекты (GS-07)
def _npy(arr) -> bytes:
    buf = io.BytesIO()
    np.save(buf, arr, allow_pickle=True)
    return buf.getvalue()


def _project(tmp_path, manifest, extra=None, name="bad.dkpg"):
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest) if not isinstance(manifest, (bytes, str)) else manifest)
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return str(p)


def _v4(layers, w=64, h=64, **kw):
    return {"format": "dkpg", "version": 4, "canvas": {"width": w, "height": h}, "layers": layers, **kw}


def _layer(**kw):
    return {"layer_id": "L-1", "name": "x", "kind": "raster", **kw}


class _Marker:
    """Безвредная полезная нагрузка pickle: при распаковке создала бы файл-маркер."""

    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return (open, (self.path, "w"))


class TestUntrustedProjects:
    def test_pickle_history_in_old_copy_is_never_executed(self, tmp_path):
        marker = tmp_path / "PWNED"
        legacy = _project(tmp_path, {"version": 3, "canvas": {"width": 8, "height": 8}, "layers": [],
                                     "recovery_info": {"recovery_id": "R-0123456789ab"}},
                          {"recovery/history.pkl": pickle.dumps([_Marker(str(marker))])})
        doc, history, warnings = load_document(legacy, with_history=True)
        assert not marker.exists(), "pickle из файла исполнен"
        assert history is None and any("pickle" in w for w in warnings)
        d2, e2, w2 = RecoveryManager(str(tmp_path / "r")).load_recovery(legacy)
        assert not marker.exists() and not e2.undo_stack

    def test_object_array_in_tile_rejected(self, tmp_path):
        data = _npy(np.array([_Marker(str(tmp_path / "PWNED"))], dtype=object))
        sha = hashlib.sha256(data).hexdigest()
        p = _project(tmp_path, _v4([_layer(pixels={"w": 64, "h": 64, "c": 4, "tiles": [[0, 0, sha]]})]),
                     {f"tiles/{sha}.npy": data})
        with pytest.raises(UnsafeInput):
            load_document(p)
        assert not (tmp_path / "PWNED").exists()

    @pytest.mark.parametrize("case", ["hash", "nan", "shape", "dtype", "missing"])
    def test_bad_tiles_rejected(self, tmp_path, case):
        arr = np.zeros((256, 256, 4), np.float32)
        if case == "nan":
            arr[0, 0, 0] = np.nan
        if case == "shape":
            arr = np.zeros((512, 512, 4), np.float32)
        if case == "dtype":
            arr = np.zeros((256, 256, 4), np.float64)
        data = _npy(arr)
        sha = hashlib.sha256(data).hexdigest()
        ref = "0" * 64 if case == "hash" else sha
        extra = {} if case == "missing" else {f"tiles/{ref}.npy": data}
        p = _project(tmp_path, _v4([_layer(pixels={"w": 64, "h": 64, "c": 4,
                                                   "tiles": [[0, 0, ref if case != "missing" else sha]]})]), extra)
        with pytest.raises(UnsafeInput):
            load_document(p)

    @pytest.mark.parametrize("manifest", [
        _v4([], w=10 ** 7, h=10),                                       # огромный холст: отказ до памяти
        _v4([], w=0, h=10),
        _v4([_layer(blend="evil")]),
        _v4([_layer(opacity=5.0)]),
        _v4([_layer(offset_x=10 ** 9)]),
        _v4([_layer(kind="script")]),
        _v4([_layer(layer_id="../../x")]),
        _v4([_layer(filter_stack=[{"op": "__import__", "params": {}}])]),
        _v4([_layer(pixels={"w": 64, "h": 64, "c": 4, "tiles": [[99, 0, {"const": [1, 1, 1, 1]}]]})]),
        _v4([_layer()] * 2001),
        '{"version": 4, "canvas": {"width": 8, "height": 8}, "layers": [], "x": NaN}',
    ])
    def test_malformed_manifests_rejected(self, tmp_path, manifest):
        with pytest.raises((UnsafeInput, ProjectCorruptionError)):
            load_document(_project(tmp_path, manifest))

    def test_linked_paths_outside_project_are_dropped(self, tmp_path):
        p = _project(tmp_path, _v4([_layer(linked_path="C:/Windows/win.ini"),
                                    {**_layer(), "layer_id": "L-2", "linked_path": "../../etc/passwd"},
                                    {**_layer(), "layer_id": "L-3", "linked_path": "assets/a.png"}]))
        doc = load_document(p)
        assert [l.linked_path for l in doc.layers] == [None, None, "assets/a.png"]

    def test_unknown_entries_ignored_and_unknown_history_op_refused(self, tmp_path):
        p = _project(tmp_path, _v4([_layer()], history={"version": 1, "undo": [[{"op": "exec", "code": "x"}]],
                                                        "redo": []}),
                     {"../evil.txt": b"x", "plugins/a.py": b"print(1)"})
        doc, history, warnings = load_document(p, with_history=True)
        assert history is None and any("история" in w for w in warnings)
        assert any("неизвестные записи" in w for w in warnings)

    def test_legacy_v3_project_opens(self, tmp_path):
        """Формат поставщика v3: плотный NPY слоя, маска PNG, текстовый payload."""
        from PIL import Image
        px = np.zeros((20, 30, 4), np.float32)
        px[..., 0], px[..., 3] = 1.0, 1.0
        buf = io.BytesIO()
        np.save(buf, px, allow_pickle=False)
        mbuf = io.BytesIO()
        Image.fromarray(np.full((20, 30), 255, np.uint8), "L").save(mbuf, format="PNG")
        manifest = {"version": 3, "canvas": {"width": 30, "height": 20},
                    "layers": [{"layer_id": "L-a", "name": "Фон", "kind": "raster"},
                               {"layer_id": "L-t", "name": "Текст", "kind": "text"}]}
        p = _project(tmp_path, manifest, {"layers/0000-L-a.png16": buf.getvalue(),
                                          "layers/0000-L-a.mask.png": mbuf.getvalue(),
                                          "layers/0001-L-t.payload.json": json.dumps(make_text_payload("שלום"))})
        doc = load_document(p)
        assert doc.layers[0].pixels[5, 5].tolist() == [1, 0, 0, 1]
        assert doc.layers[0].mask[5, 5] == 1.0 and doc.layers[1].payload["text"] == "שלום"
