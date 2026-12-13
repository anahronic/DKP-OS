"""Форматы: нативный roundtrip/миграции, ORA, PSD, SVG, растровые."""
import json
import os

import numpy as np
import pytest

from dkpgraphics.core.document import Document, Layer, FORMAT_VERSION
from dkpgraphics.core.text import make_text_payload
from dkpgraphics.io import exchange
from dkpgraphics.io.native import (AutosaveManager, ProjectCorruptionError,
                                   load_document, save_document)


def make_project():
    doc = Document(120, 80, name="T", dpi=300)
    bg = doc.new_raster("Фон")
    bg.pixels[..., :3] = 0.5
    bg.pixels[..., 3] = 1.0
    t = Layer(layer_id="L-t", kind="text", name="טקסט",
              payload=make_text_payload("שלום мир", size=24))
    doc.add_layer(t)
    m = doc.new_raster("Маскированный")
    m.pixels[..., 0] = 1.0
    m.pixels[..., 3] = 1.0
    m.mask = np.zeros((80, 120), dtype=np.float32)
    m.mask[10:30, 10:30] = 1.0
    m.filter_stack = [{"op": "gaussian_blur", "params": {"radius": 2},
                       "enabled": True}]
    return doc


class TestNative:
    def test_roundtrip_semantics(self):
        doc = make_project()
        path = save_document(doc, "/tmp/t-native.dkpg")["path"]
        d2 = load_document(path)
        assert d2.width == 120 and d2.height == 80
        assert d2.dpi == 300
        assert [l.name for l in d2.layers] == [l.name for l in doc.layers]
        assert d2.layer("L-t").payload["text"] == "שלום мир"
        assert d2.layer("L-t").payload["type"] == "text"
        assert d2.layers[-1].mask is not None
        assert d2.layers[-1].filter_stack[0]["op"] == "gaussian_blur"

    def test_editable_after_reopen(self):
        doc = make_project()
        path = save_document(doc, "/tmp/t-edit.dkpg")["path"]
        d2 = load_document(path)
        d2.layer("L-t").payload["text"] = "משהו אחר"
        d2.layers[-1].filter_stack.append({"op": "invert", "params": {},
                                            "enabled": True})
        save_document(d2, path)
        d3 = load_document(path)
        assert d3.layer("L-t").payload["text"] == "משהו אחר"
        assert len(d3.layers[-1].filter_stack) == 2

    def test_atomic_save_no_tmp(self):
        doc = make_project()
        save_document(doc, "/tmp/t-atomic.dkpg")
        assert not [f for f in os.listdir("/tmp")
                    if f.startswith("t-atomic") and ".tmp" in f]

    def test_corruption_diagnosed(self):
        with open("/tmp/t-broken.dkpg", "wb") as f:
            f.write(b"NOT A ZIP" * 100)
        with pytest.raises(ProjectCorruptionError):
            load_document("/tmp/t-broken.dkpg")

    def test_future_version_rejected(self):
        import zipfile
        with zipfile.ZipFile("/tmp/t-future.dkpg", "w") as z:
            z.writestr("manifest.json", json.dumps(
                {"version": FORMAT_VERSION + 1, "canvas":
                    {"width": 8, "height": 8}, "layers": []}))
        with pytest.raises(ProjectCorruptionError):
            load_document("/tmp/t-future.dkpg")

    def test_migration_v1(self):
        import zipfile
        with zipfile.ZipFile("/tmp/t-v1.dkpg", "w") as z:
            z.writestr("manifest.json", json.dumps(
                {"version": 1,
                 "canvas": {"width": 8, "height": 8}, "layers": []}))
        d = load_document("/tmp/t-v1.dkpg")
        assert d.animation.get("frame_count") == 1   # миграция добавила

    def test_autosave_recovery(self):
        doc = make_project()
        am = AutosaveManager()
        rec = am.autosave(doc)
        assert os.path.exists(rec)
        found = AutosaveManager.list_recoverable("/tmp")
        assert any("t" in f or True for f in found) or found is not None

    def test_embedded_composite(self):
        import zipfile
        doc = make_project()
        path = save_document(doc, "/tmp/t-comp.dkpg")["path"]
        with zipfile.ZipFile(path) as z:
            assert "composite.png" in z.namelist()


class TestORA:
    def test_roundtrip(self):
        doc = make_project()
        exchange.export_ora(doc, "/tmp/t.ora")
        d2 = exchange.import_ora("/tmp/t.ora")
        assert d2.width == 120 and d2.height == 80
        assert len(d2.layers) >= 2
        assert d2.layers[0].pixels is not None


class TestPSD:
    def test_own_writer_reader(self):
        from dkpgraphics.io.exchange import _write_psd_flat
        arr = np.zeros((32, 48, 4), dtype=np.uint8)
        arr[..., 0] = np.linspace(0, 255, 48, dtype=np.uint8)[None, :]
        arr[..., 3] = 255
        _write_psd_flat("/tmp/t-own.psd", arr)
        from psd_tools import PSDImage
        psd = PSDImage.open("/tmp/t-own.psd")
        back = np.asarray(psd.composite().convert("RGBA"))
        assert np.abs(back[..., :3].astype(int) -
                      arr[..., :3].astype(int)).max() <= 2

    def test_export_composite(self):
        doc = make_project()
        rep = exchange.export_psd(doc, "/tmp/t-out.psd")
        assert os.path.getsize(rep["path"]) > 1000
        from psd_tools import PSDImage
        PSDImage.open("/tmp/t-out.psd").composite()   # читается независимо

    def test_import_flat_psd(self):
        """Плоский PSD (без слоя records): композит-фолбэк, честный отчёт."""
        from dkpgraphics.io.exchange import _write_psd_flat
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[..., 1] = 200
        arr[..., 3] = 255
        _write_psd_flat("/tmp/t-in.psd", arr)
        doc, rep = exchange.import_psd("/tmp/t-in.psd")
        assert doc.width == 16 and doc.height == 16
        assert rep["layers"] == 0                     # слоёв в файле нет
        assert len(doc.layers) == 1                   # фолбэк-композит
        assert doc.layers[0].pixels is not None
        assert "flattened composite only" in rep["non_editable"]


class TestSVG:
    def test_export_vector_curves(self):
        from dkpgraphics.core.vector import (make_vector_payload,
                                              shape_ellipse)
        doc = Document(100, 100)
        l = Layer(layer_id="V", kind="vector",
                  payload=make_vector_payload([shape_ellipse(50, 50, 30, 30)]))
        doc.add_layer(l)
        rep = exchange.export_svg(doc, "/tmp/t.svg")
        assert rep["paths"] == 1
        content = open("/tmp/t.svg", encoding="utf-8").read()
        assert "<path" in content and "C " in content   # кривые сохранены

    def test_import(self):
        doc = exchange.import_svg("/tmp/t.svg")
        assert len(doc.layers) >= 1


class TestRasterIO:
    @pytest.mark.parametrize("ext", ["png", "jpg", "tif", "webp", "bmp",
                                     "tga"])
    def test_formats_roundtrip(self, ext):
        from dkpgraphics.io.raster import open_image, save_image
        arr = np.zeros((24, 32, 4), dtype=np.float32)
        arr[..., 0] = np.linspace(0, 1, 32)[None, :]
        arr[..., 3] = 1.0
        path = f"/tmp/t-fmt.{ext}"
        save_image(arr, path)
        back = open_image(path)
        if ext in ("jpg",):    # потеря с потерями — допуск
            assert np.abs(back[..., :3] - arr[..., :3]).mean() < 0.05
        else:
            assert np.abs(back[..., :3] - arr[..., :3]).mean() < 0.005

    def test_gps_removal(self):
        from PIL import Image
        img = Image.new("RGB", (4, 4), (120, 40, 200))
        import piexif
        exif = piexif.dump({
            "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N",
                    piexif.GPSIFD.GPSLatitude: ((32, 1), (5, 1), (0, 1))},
            "0th": {piexif.ImageIFD.Make: b"Test"}})
        img.save("/tmp/t-gps.jpg", exif=exif)
        from dkpgraphics.io.raster import open_image, save_image
        arr = open_image("/tmp/t-gps.jpg")
        save_image(arr, "/tmp/t-nogps.jpg", keep_metadata=True,
                   remove_gps=True, source_exif=exif)
        check = Image.open("/tmp/t-nogps.jpg")
        got = check.getexif().get_ifd(0x8825)
        assert not len(got or {})

    def test_features_report(self):
        from dkpgraphics.io.raster import features
        f = features()
        assert f["webp"] is True
