# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ядро: композитор, бленды, история, документ."""
import numpy as np
import pytest

from dkpgraphics.core.color import (BLEND_MODES, cmyk_to_rgb, composite_rgba,
                                    f32_to_u8, hsv_to_rgb, rgb_to_cmyk,
                                    rgb_to_hsv, rgb_to_lab, u8_to_f32)
from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document, Layer


def make_doc(w=64, h=48):
    doc = Document(w, h)
    l = doc.new_raster("Base")
    l.pixels[..., :3] = 1.0
    l.pixels[..., 3] = 1.0
    return doc


class TestCompositor:
    def test_opaque_over_transparent(self):
        b = np.zeros((4, 4, 4), dtype=np.float32)
        s = np.zeros((4, 4, 4), dtype=np.float32)
        s[..., 0] = 1.0
        s[..., 3] = 1.0
        out = composite_rgba(b, s)
        assert np.allclose(out[..., 0], 1.0)
        assert np.allclose(out[..., 3], 1.0)

    def test_alpha_half(self):
        b = np.zeros((1, 1, 4), dtype=np.float32)
        s = np.zeros((1, 1, 4), dtype=np.float32)
        s[..., 0], s[..., 3] = 1.0, 0.5
        out = composite_rgba(b, s)
        # numpy 2: в скаляр преобразуется только элемент, не массив формы (1, 1) (DKP OS)
        assert abs(float(out[0, 0, 3]) - 0.5) < 1e-6
        assert abs(float(out[0, 0, 0]) - 1.0) < 1e-6      # непрозрачный фон отсутствует: цвет источника

    def test_alpha_half_over_opaque_numeric(self):
        """Source-over с прямой альфой: 50 % красного поверх непрозрачного синего — (0.5, 0, 0.5, 1)."""
        b = np.zeros((2, 3, 4), dtype=np.float32)
        b[..., 2], b[..., 3] = 1.0, 1.0
        s = np.zeros((2, 3, 4), dtype=np.float32)
        s[..., 0], s[..., 3] = 1.0, 0.5
        out = composite_rgba(b, s)
        assert out.shape == (2, 3, 4) and out.dtype == np.float32
        assert np.allclose(out, np.array([0.5, 0.0, 0.5, 1.0], dtype=np.float32), atol=1e-6)

    def test_all_blend_modes_run(self):
        b = np.random.rand(3, 3, 4).astype(np.float32)
        s = np.random.rand(3, 3, 4).astype(np.float32)
        for name in BLEND_MODES:
            out = composite_rgba(b, s, mode=name)
            assert out.shape == b.shape
            assert np.isfinite(out).all()

    def test_render_document(self):
        doc = make_doc()
        red = doc.new_raster("Red")
        red.pixels[..., 0] = 1.0
        red.pixels[..., 3] = np.eye(48, 64)
        from dkpgraphics.core.compositor import render
        img = render(doc)
        assert img.shape == (48, 64, 4)
        assert img[..., 3].max() == pytest.approx(1.0)

    def test_masked_group_isolated_blend(self):
        from dkpgraphics.core.compositor import render
        doc = make_doc(32, 32)
        g = Layer(layer_id="G", kind="group", name="G")
        doc.layers.append(g)
        inner = doc.new_raster("inner")
        inner.pixels[..., 2] = 1.0
        inner.pixels[..., 3] = 1.0
        doc.layers.append(Layer(layer_id="G-end", kind="group_end"))
        img = render(doc)
        assert img[..., 2].max() > 0.9   # синий слой поверх белого

    def test_clipping_mask(self):
        from dkpgraphics.core.compositor import render
        doc = make_doc(16, 16)
        base = doc.layers[0]
        base.pixels[..., 3] = 0.0
        base.pixels[4:8, 4:8, 3] = 1.0
        top = doc.new_raster("top")
        top.pixels[..., 1] = 1.0
        top.pixels[..., 3] = 1.0
        top.clip_to_below = True
        img = render(doc)
        assert img[..., 3][2, 2] < 0.01     # вне клипа — прозрачно
        assert img[..., 3][6, 6] > 0.99     # внутри клипа — зелёный


class TestHistory:
    def test_undo_redo_pixels(self):
        doc = make_doc(32, 32)
        eng = EditEngine(doc)
        lid = doc.layers[0].layer_id
        before = doc.layers[0].pixels.copy()
        eng.fill_selection(lid, (1.0, 0.0, 0.0))
        assert not np.allclose(doc.layers[0].pixels, before)
        assert eng.undo()
        assert np.allclose(doc.layers[0].pixels, before)
        assert eng.redo()
        assert not np.allclose(doc.layers[0].pixels, before)

    def test_transaction_atomicity(self):
        doc = make_doc()
        eng = EditEngine(doc)
        lid = doc.layers[0].layer_id
        before = doc.layers[0].pixels.copy()
        with eng.transaction("два мазка"):
            eng.fill_selection(lid, (1, 0, 0))
            eng.fill_selection(lid, (0, 1, 0))
        assert len(eng.undo_stack) == 1
        eng.undo()
        assert np.allclose(doc.layers[0].pixels, before)

    def test_transaction_rollback_on_error(self):
        doc = make_doc()
        eng = EditEngine(doc)
        lid = doc.layers[0].layer_id
        before = doc.layers[0].pixels.copy()
        try:
            with eng.transaction("fail"):
                eng.fill_selection(lid, (1, 0, 0))
                raise ValueError("boom")
        except ValueError:
            pass
        assert np.allclose(doc.layers[0].pixels, before)

    def test_structural_undo(self):
        doc = make_doc()
        eng = EditEngine(doc)
        l = Layer(layer_id="X", kind="raster", pixels=np.zeros((48, 64, 4), np.float32))
        eng.add_layer(l)
        assert len(doc.layers) == 2
        eng.undo()
        assert len(doc.layers) == 1
        eng.redo()
        assert len(doc.layers) == 2


class TestColor:
    def test_hsv_roundtrip(self):
        rgb = np.array([[[0.2, 0.5, 0.8]]], dtype=np.float32)
        back = hsv_to_rgb(rgb_to_hsv(rgb))
        assert np.allclose(back, rgb, atol=1e-5)

    def test_cmyk_roundtrip(self):
        rgb = np.array([[[0.2, 0.5, 0.8]]], dtype=np.float32)
        back = cmyk_to_rgb(rgb_to_cmyk(rgb))
        assert np.allclose(back, rgb, atol=1e-5)

    def test_lab_range(self):
        lab = rgb_to_lab(np.array([[[1.0, 1.0, 1.0]]], dtype=np.float32))
        assert lab[0, 0, 0] == pytest.approx(100.0, abs=0.5)

    def test_u8_roundtrip(self):
        arr = np.full((2, 2, 4), 0.5, dtype=np.float32)
        back = u8_to_f32(f32_to_u8(arr))
        assert np.allclose(back, 0.5, atol=0.004)
