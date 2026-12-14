# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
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
    def test_roundtrip_semantics(self, tmp_path):
        doc = make_project()
        path = save_document(doc, str(tmp_path / "t-native.dkpg"))["path"]
        d2 = load_document(path)
        assert d2.width == 120 and d2.height == 80
        assert d2.dpi == 300
        assert [l.name for l in d2.layers] == [l.name for l in doc.layers]
        assert d2.layer("L-t").payload["text"] == "שלום мир"
        assert d2.layer("L-t").payload["type"] == "text"
        assert d2.layers[-1].mask is not None
        assert d2.layers[-1].filter_stack[0]["op"] == "gaussian_blur"

    def test_editable_after_reopen(self, tmp_path):
        doc = make_project()
        path = save_document(doc, str(tmp_path / "t-edit.dkpg"))["path"]
        d2 = load_document(path)
        d2.layer("L-t").payload["text"] = "משהו אחר"
        d2.layers[-1].filter_stack.append({"op": "invert", "params": {},
                                            "enabled": True})
        save_document(d2, path)
        d3 = load_document(path)
        assert d3.layer("L-t").payload["text"] == "משהו אחר"
        assert len(d3.layers[-1].filter_stack) == 2

    def test_atomic_save_no_tmp(self, tmp_path):
        doc = make_project()
        save_document(doc, str(tmp_path / "t-atomic.dkpg"))
        assert not [f for f in os.listdir(tmp_path)
                    if f.startswith("t-atomic") and ".tmp" in f]

    def test_corruption_diagnosed(self, tmp_path):
        with open(str(tmp_path / "t-broken.dkpg"), "wb") as f:
            f.write(b"NOT A ZIP" * 100)
        with pytest.raises(ProjectCorruptionError):
            load_document(str(tmp_path / "t-broken.dkpg"))

    def test_future_version_rejected(self, tmp_path):
        import zipfile
        with zipfile.ZipFile(str(tmp_path / "t-future.dkpg"), "w") as z:
            z.writestr("manifest.json", json.dumps(
                {"version": FORMAT_VERSION + 1, "canvas":
                    {"width": 8, "height": 8}, "layers": []}))
        with pytest.raises(ProjectCorruptionError):
            load_document(str(tmp_path / "t-future.dkpg"))

    def test_migration_v1(self, tmp_path):
        import zipfile
        with zipfile.ZipFile(str(tmp_path / "t-v1.dkpg"), "w") as z:
            z.writestr("manifest.json", json.dumps(
                {"version": 1,
                 "canvas": {"width": 8, "height": 8}, "layers": []}))
        d = load_document(str(tmp_path / "t-v1.dkpg"))
        assert d.animation.get("frame_count") == 1   # миграция добавила

    def test_autosave_recovery(self, tmp_path):
        """DKP OS: прежний тест был пустым (``or True``). Копия пишется в заданный каталог (не ~/.dkpgraphics),
        только при изменениях и не чаще интервала; найденная копия открывается с прежними слоями."""
        from dkpgraphics.io.native import RecoveryManager
        doc = make_project()
        am = AutosaveManager(interval_s=3600, recovery=RecoveryManager(str(tmp_path / "rec")))
        doc.dirty = False
        assert am.maybe_autosave(doc) is None                     # без изменений копия не пишется
        doc.dirty = True
        am.last_save -= 7200
        rec = am.maybe_autosave(doc)
        assert rec and os.path.dirname(rec) == str(tmp_path / "rec")
        assert am.maybe_autosave(doc) is None                     # интервал не истёк
        found = am.find_recovery()
        assert [f["recovery_id"] for f in found] == [doc.recovery_id]
        d2, _eng, _w = am.recovery.load_recovery(found[0]["file"])
        assert [l.name for l in d2.layers] == [l.name for l in doc.layers]

    def test_embedded_composite(self, tmp_path):
        import zipfile
        doc = make_project()
        path = save_document(doc, str(tmp_path / "t-comp.dkpg"))["path"]
        with zipfile.ZipFile(path) as z:
            assert "composite.png" in z.namelist()


class TestORA:
    def test_roundtrip(self, tmp_path):
        doc = make_project()
        exchange.export_ora(doc, str(tmp_path / "t.ora"))
        d2 = exchange.import_ora(str(tmp_path / "t.ora"))
        assert d2.width == 120 and d2.height == 80
        assert len(d2.layers) >= 2
        assert d2.layers[0].pixels is not None


class TestPSD:
    def test_own_writer_reader(self, tmp_path):
        from dkpgraphics.io.exchange import _write_psd_flat
        arr = np.zeros((32, 48, 4), dtype=np.uint8)
        arr[..., 0] = np.linspace(0, 255, 48, dtype=np.uint8)[None, :]
        arr[..., 3] = 255
        _write_psd_flat(str(tmp_path / "t-own.psd"), arr)
        from psd_tools import PSDImage
        psd = PSDImage.open(str(tmp_path / "t-own.psd"))
        back = np.asarray(psd.composite().convert("RGBA"))
        assert np.abs(back[..., :3].astype(int) -
                      arr[..., :3].astype(int)).max() <= 2

    def test_export_composite(self, tmp_path):
        doc = make_project()
        rep = exchange.export_psd(doc, str(tmp_path / "t-out.psd"))
        assert os.path.getsize(rep["path"]) > 1000
        from psd_tools import PSDImage
        PSDImage.open(str(tmp_path / "t-out.psd")).composite()   # читается независимо

    def test_import_flat_psd(self, tmp_path):
        """Плоский PSD (без слоя records): композит-фолбэк, честный отчёт."""
        from dkpgraphics.io.exchange import _write_psd_flat
        arr = np.zeros((16, 16, 4), dtype=np.uint8)
        arr[..., 1] = 200
        arr[..., 3] = 255
        _write_psd_flat(str(tmp_path / "t-in.psd"), arr)
        doc, rep = exchange.import_psd(str(tmp_path / "t-in.psd"))
        assert doc.width == 16 and doc.height == 16
        assert rep["layers"] == 0                     # слоёв в файле нет
        assert len(doc.layers) == 1                   # фолбэк-композит
        assert doc.layers[0].pixels is not None
        assert "только композит (слоёв нет)" in rep["non_editable"]


class TestSVG:
    def test_export_vector_curves(self, tmp_path):
        from dkpgraphics.core.vector import (make_vector_payload,
                                              shape_ellipse)
        doc = Document(100, 100)
        l = Layer(layer_id="V", kind="vector",
                  payload=make_vector_payload([shape_ellipse(50, 50, 30, 30)]))
        doc.add_layer(l)
        rep = exchange.export_svg(doc, str(tmp_path / "t.svg"))
        assert rep["paths"] == 1
        content = open(str(tmp_path / "t.svg"), encoding="utf-8").read()
        assert "<path" in content and "C " in content   # кривые сохранены

    def test_import(self, tmp_path):
        """Растр через QtSvg: красный прямоугольник на прозрачном фоне — пиксельная проверка."""
        svg = tmp_path / "t.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20">'
                       '<rect x="10" y="5" width="20" height="10" fill="#ff0000"/></svg>', encoding="utf-8")
        doc = exchange.import_svg(str(svg))
        assert (doc.width, doc.height) == (40, 20)
        px = doc.layers[0].pixels
        assert np.allclose(px[10, 20], [1, 0, 0, 1], atol=0.01)      # внутри прямоугольника
        assert px[2, 2, 3] == 0                                       # снаружи прозрачно
        assert doc.layers[-1].kind == "vector"                        # прямоугольник редактируем

    @pytest.mark.parametrize("body", [
        '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg" '
        'width="4" height="4"><text>&x;</text></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><script>alert(1)</script></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="4" height="4">'
        '<image xlink:href="file:///C:/Windows/win.ini" width="4" height="4"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><image href="https://example.com/x.png"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4" onload="x()"/>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect style="fill:url(http://x/y)"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="200000" height="10"/>',
    ])
    def test_unsafe_svg_refused(self, tmp_path, body):
        from dkpgraphics.io.limits import UnsafeInput
        svg = tmp_path / "bad.svg"
        svg.write_text(body, encoding="utf-8")
        with pytest.raises(UnsafeInput):
            exchange.import_svg(str(svg))


class TestRasterIO:
    @pytest.mark.parametrize("ext", ["png", "jpg", "tif", "webp", "bmp",
                                     "tga"])
    def test_formats_roundtrip(self, tmp_path, ext):
        from dkpgraphics.io.raster import open_image, save_image
        arr = np.zeros((24, 32, 4), dtype=np.float32)
        arr[..., 0] = np.linspace(0, 1, 32)[None, :]
        arr[..., 3] = 1.0
        path = str(tmp_path / f"t-fmt.{ext}")
        save_image(arr, path)
        back = open_image(path)
        if ext in ("jpg",):    # потеря с потерями — допуск
            assert np.abs(back[..., :3] - arr[..., :3]).mean() < 0.05
        else:
            assert np.abs(back[..., :3] - arr[..., :3]).mean() < 0.005

    def test_gps_removal(self, tmp_path):
        from PIL import Image
        img = Image.new("RGB", (4, 4), (120, 40, 200))
        ex = Image.Exif()                       # EXIF с GPS средствами Pillow (без piexif)
        ex[0x010F] = "Test"                     # Make
        gps = ex.get_ifd(0x8825)
        gps[1] = "N"                            # GPSLatitudeRef
        gps[2] = (32.0, 5.0, 0.0)               # GPSLatitude
        exif = ex.tobytes()
        img.save(str(tmp_path / "t-gps.jpg"), exif=exif)
        src_gps = Image.open(str(tmp_path / "t-gps.jpg")).getexif().get_ifd(0x8825)
        assert len(src_gps) >= 2, "в исходном файле нет GPS — тест ничего не проверяет"
        from dkpgraphics.io.raster import open_image, save_image
        arr = open_image(str(tmp_path / "t-gps.jpg"))
        save_image(arr, str(tmp_path / "t-nogps.jpg"), keep_metadata=True,
                   remove_gps=True, source_exif=exif)
        check = Image.open(str(tmp_path / "t-nogps.jpg"))
        got = check.getexif().get_ifd(0x8825)
        assert not len(got or {})
        assert check.getexif().get(0x010F) == "Test"     # остальные метаданные сохранены

    def test_features_report(self):
        from dkpgraphics.io.raster import features
        f = features()
        assert f["webp"] is True
