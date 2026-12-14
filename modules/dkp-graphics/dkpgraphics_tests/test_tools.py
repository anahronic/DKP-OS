# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Инструменты: выделения, кисти, текст (RTL), вектор, фильтры, геометрия."""
import numpy as np
import pytest

from dkpgraphics.core.brush import (BrushEngine, BrushParams, StrokePoint,
                                     reference_stroke)
from dkpgraphics.core.color import composite_rgba
from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document, Layer
from dkpgraphics.core.filters import (OPERATIONS, apply_adjustment,
                                        apply_filter_stack)
from dkpgraphics.core.selection import Selection
from dkpgraphics.core.text import (detect_paragraph_direction, find_font,
                                     render_text, render_text_payload)
from dkpgraphics.core.transform import (flip, rotate, scale, skew, translate,
                                          perspective)
from dkpgraphics.core.vector import (boolean_op, deserialize_path,
                                       flatten_path, rasterize_path,
                                       serialize_path, shape_ellipse,
                                       shape_rect, stroke_to_path, trace_bitmap)


class TestSelection:
    def test_shapes(self):
        r = Selection.rectangle(100, 80, 10, 20, 30, 40)
        assert r.area == 30 * 40
        e = Selection.ellipse(100, 80, 0, 0, 40, 40)
        assert 300 < e.area < 1600
        p = Selection.polygon(100, 80, [(10, 10), (50, 10), (50, 50),
                                          (10, 50)])
        assert p.area == pytest.approx(1600, rel=0.05)

    def test_boolean_ops(self):
        a = Selection.rectangle(100, 100, 0, 0, 50, 50)
        b = Selection.rectangle(100, 100, 25, 25, 50, 50)
        assert a.unite(b).area == 50 * 50 * 2 - 25 * 25
        assert a.intersect(b).area == 25 * 25
        assert a.subtract(b).area == 50 * 50 - 25 * 25
        assert a.invert().area == 100 * 100 - 50 * 50

    def test_grow_shrink_feather(self):
        s = Selection.rectangle(100, 100, 40, 40, 20, 20)
        assert s.grow(5).area > s.area
        assert s.shrink(5).area < s.area
        f = s.feather(3)
        assert f.area == pytest.approx(s.area, rel=0.1)
        assert f.mask.max() == pytest.approx(1.0)

    def test_wand(self):
        img = np.zeros((50, 50, 4), dtype=np.float32)
        img[..., 3] = 1.0
        img[20:30, 20:30, 0] = 1.0
        w = Selection.wand(img, 25, 25, tolerance=0.1)
        assert w.area == 100

    def test_luminance_range(self):
        img = np.linspace(0, 1, 64 * 8).reshape(8, 64, 1).repeat(3, -1)
        img = np.concatenate([img, np.ones((8, 64, 1))], -1).astype(np.float32)
        sel = Selection.by_luminance(img, 0.0, 0.5)
        assert 0 < sel.area < 64 * 8

    def test_alpha_channel_save_load(self):
        doc = Document(64, 64)
        s = Selection.ellipse(64, 64, 10, 10, 30, 30)
        s.save_to_alpha(doc)
        back = Selection.load_from_alpha(doc)
        assert np.allclose(back.mask, s.mask)


class TestBrush:
    def _doc(self):
        doc = Document(128, 128)
        doc.new_raster("L1")
        return doc

    def test_stroke_paints_and_undo(self):
        doc = self._doc()
        eng = EditEngine(doc)
        be = BrushEngine(eng)
        lid = doc.layers[0].layer_id
        p = BrushParams(size=20)
        be.begin_stroke(lid, p, StrokePoint(20, 20, 0.8))
        for i in range(10):
            be.move(StrokePoint(20 + i * 8, 20 + i * 3, 0.5))
        be.end_stroke("мазок")
        assert doc.layers[0].pixels[..., 3].max() > 0.1
        assert eng.undo()
        assert doc.layers[0].pixels[..., 3].max() == pytest.approx(0.0)

    def test_eraser(self):
        doc = self._doc()
        eng = EditEngine(doc)
        lid = doc.layers[0].layer_id
        eng.fill_selection(lid, (1, 0, 0))
        be = BrushEngine(eng)
        be.begin_stroke(lid, BrushParams(size=30, mode="erase"),
                        StrokePoint(64, 64, 1.0))
        be.move(StrokePoint(70, 64, 1.0))
        be.end_stroke()
        a = doc.layers[0].pixels[..., 3]
        assert a[64, 64] < 0.99          # центр штампа стёрт
        assert a[5, 5] == 1.0            # далеко от штампа — нетронуто

    def test_symmetry_x(self):
        out = reference_stroke(BrushParams(size=20, symmetry="x"),
                               [StrokePoint(40, 64, 0.9),
                                StrokePoint(60, 64, 0.9)])
        # зеркальный штамп на 256-40=216
        assert out[..., 3][:, :128].sum() > 0
        assert out[..., 3][:, 128:].sum() > 0

    def test_reference_deterministic(self):
        pts = [StrokePoint(20 + i * 10, 128, 0.5 + i * 0.02)
               for i in range(10)]
        a = reference_stroke(BrushParams(size=16), pts)
        b = reference_stroke(BrushParams(size=16), pts)
        assert np.allclose(a, b)

    def test_pressure_dynamics(self):
        light = reference_stroke(BrushParams(size=30, size_pressure=True,
                                              opacity_pressure=True),
                                  [StrokePoint(64, 64, 0.1)])
        hard = reference_stroke(BrushParams(size=30, size_pressure=True,
                                            opacity_pressure=True),
                                [StrokePoint(64, 64, 1.0)])
        assert hard[..., 3].sum() > light[..., 3].sum()

    def test_multi_tip(self):
        single = reference_stroke(BrushParams(size=40, tips=1),
                                  [StrokePoint(64, 64, 1.0)])
        triple = reference_stroke(BrushParams(size=40, tips=3),
                                 [StrokePoint(64, 64, 1.0)])
        assert not np.allclose(single, triple)


class TestText:
    def test_font_found(self):
        path = find_font()
        assert path and path.endswith((".ttf", ".otf"))

    def test_direction_detection(self):
        assert detect_paragraph_direction("שלום עולם") == "rtl"
        assert detect_paragraph_direction("Привет мир") == "ltr"
        assert detect_paragraph_direction("Hello") == "ltr"

    def test_hebrew_render(self):
        r = render_text("שלום", size=40, color=(1, 0, 0, 1))
        assert r["rgba"] is not None and not r["missing_font"]
        assert r["direction"] == "rtl"
        assert r["rgba"].shape[0] > 10

    def test_russian_render(self):
        r = render_text("Привет мир", size=40, color=(0, 0, 1, 1))
        assert r["rgba"] is not None
        assert r["rgba"][..., 3].max() > 0.9

    def test_mixed_rtl_ltr(self):
        r = render_text("שלום Привет Hello", size=36)
        assert r["rgba"] is not None and not r["missing_font"]

    def test_payload_roundtrip_rasterization(self):
        payload = {"type": "text", "text": "мир עולם", "size": 32,
                   "color": [0, 0, 0, 1], "align": "left",
                   "direction": None, "line_spacing": 1.2,
                   "tracking": 0, "bold": False, "italic": False,
                   "family": "", "max_width": None}
        px = render_text_payload(payload, 200, 100)
        assert px is not None
        assert px[..., 3].max() > 0.9

    def test_different_sizes(self):
        small = render_text("Тест", size=20)["rgba"]
        big = render_text("Тест", size=60)["rgba"]
        assert big.shape[0] > small.shape[0]


class TestVector:
    def test_shapes_rasterize(self):
        for path in (shape_rect(10, 10, 50, 30),
                     shape_ellipse(40, 30, 25, 20)):
            rgba = rasterize_path(path, 80, 60)
            assert rgba[..., 3].max() == pytest.approx(1.0)
            assert rgba[..., 3].mean() > 0.02

    def test_shape_position_and_gradient_oracle(self):
        """DKP OS: фигура на своём месте (прежде сдвигалась на свою рамку и обрезалась), градиент рисуется."""
        from dkpgraphics.core.vector import make_vector_payload, rasterize_payload
        e = shape_ellipse(40, 30, 25, 20)
        e.stroke_width = 0
        px = rasterize_payload(make_vector_payload([e]), 80, 60)
        assert px[30, 40, 3] == pytest.approx(1.0)          # центр
        assert px[30, 40 + 23, 3] > 0.99                     # внутри у правого края
        assert px[30, 40 + 27, 3] == 0.0                     # снаружи
        assert px[30, 40 - 27, 3] == 0.0
        g = shape_rect(0, 0, 100, 10)
        g.stroke_width = 0
        g.fill_gradient = {"p0": (0, 0), "p1": (100, 0),
                           "stops": [(0.0, (1, 0, 0, 1)), (1.0, (0, 0, 1, 1))]}
        gp = rasterize_payload(make_vector_payload([g]), 100, 10)
        assert gp[5, 1, 0] > 0.9 and gp[5, 1, 2] < 0.1      # слева красный
        assert gp[5, 98, 2] > 0.9 and gp[5, 98, 0] < 0.1    # справа синий
        assert 0.4 < gp[5, 50, 0] < 0.6

    def test_boolean_union_area_exact(self):
        from dkpgraphics.core.vector import boolean_op_paths
        a, b = shape_rect(10, 10, 40, 40), shape_rect(30, 30, 40, 40)
        u = boolean_op_paths(a, b, "union")
        i = boolean_op_paths(a, b, "intersect")
        assert len(u) == 1 and len(i) == 1

        def area(p):                                          # площадь многоугольника (формула Гаусса)
            pts = [(n.x, n.y) for n in p.nodes]
            return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))) / 2
        assert area(u[0]) == pytest.approx(40 * 40 * 2 - 20 * 20)
        assert area(i[0]) == pytest.approx(20 * 20)

    def test_bezier_nodes(self):
        p = shape_ellipse(50, 50, 40, 40)
        pts = flatten_path(p, steps=12)
        assert len(pts) == 4 * 12 + 1   # замкнутый контур повторяет 1-ю

    def test_serialize_roundtrip(self):
        p = shape_ellipse(30, 40, 10, 20)
        p.stroke_width = 3.5
        p.stroke_dash = [4, 2]
        p.fill_color = (0.5, 0.1, 0.2, 1.0)
        d = deserialize_path(serialize_path(p))
        assert d.stroke_width == 3.5
        assert d.stroke_dash == [4, 2]
        assert d.fill_color == (0.5, 0.1, 0.2, 1.0)
        assert len(d.nodes) == len(p.nodes)

    def test_boolean_ops(self):
        a = shape_rect(10, 10, 40, 40)
        b = shape_rect(30, 30, 40, 40)
        u = boolean_op(a, b, "union", 100, 100)
        i = boolean_op(a, b, "intersect", 100, 100)
        assert len(u.nodes) > 0 and len(i.nodes) > 0

    def test_stroke_to_path(self):
        line = shape_rect(20, 20, 60, 60)
        out = stroke_to_path(line, 6)
        assert len(out.nodes) >= 4

    def test_trace_bitmap(self):
        from dkpgraphics.core.color import f32_to_u8
        rgba = np.zeros((64, 64, 4), dtype=np.float32)
        rgba[..., 3] = 1.0
        rgba[20:40, 20:40, :3] = 1.0
        paths = trace_bitmap(f32_to_u8(rgba), threshold=0.5)
        assert len(paths) == 1
        assert len(paths[0].nodes) >= 4


class TestFilters:
    def _img(self):
        img = np.zeros((48, 48, 4), dtype=np.float32)
        img[..., 3] = 1.0
        img[10:38, 10:38, :3] = 0.8
        return img

    def test_all_operations_run(self):
        img = self._img()
        for name, fn in OPERATIONS.items():
            kwargs = {"kernel": [[0, 1, 0], [1, 4, 1], [0, 1, 0]]} \
                if name == "convolve" else \
                {"points": [(0, 0), (128, 255)]} if name == "curves" else {}
            out = fn(img.copy(), **kwargs)
            assert out.shape == img.shape
            assert np.isfinite(out).all(), name

    def test_reversible_stack_with_mask_and_order(self):
        img = self._img()
        # нелинейная (threshold) + линейная (blur): порядок влияет
        stack = [{"op": "gaussian_blur", "params": {"radius": 3},
                  "enabled": True},
                 {"op": "threshold", "params": {"level": 0.5},
                  "enabled": True}]
        a = apply_filter_stack(img, stack)
        stack.reverse()   # порядок влияет
        b = apply_filter_stack(img, stack)
        assert not np.allclose(a, b)
        stack[0]["enabled"] = False
        c = apply_filter_stack(img, stack)
        assert not np.allclose(a, c)

    def test_filter_mask_limits_area(self):
        img = self._img()
        mask = np.zeros((48, 48), dtype=np.float32)
        mask[:24] = 1.0
        stack = [{"op": "invert", "params": {}, "enabled": True,
                  "mask": mask}]
        out = apply_filter_stack(img, stack)
        assert np.allclose(out[40], img[40])     # вне маски не тронуто
        assert not np.allclose(out[10], img[10])

    def test_adjustment_layer_payload(self):
        img = self._img()
        out = apply_adjustment(img, {"op": "exposure",
                                     "params": {"stops": 1.0},
                                     "opacity": 1.0})
        assert out[..., :3].max() > img[..., :3].max()

    def test_stack_survives_save_reopen(self, tmp_path):
        from dkpgraphics.io.native import load_document, save_document
        doc = Document(32, 32)
        l = doc.new_raster("L")
        l.filter_stack = [{"op": "gaussian_blur",
                            "params": {"radius": 2}, "enabled": True}]
        p = save_document(doc, str(tmp_path / "t-filters.dkpg"))["path"]
        d2 = load_document(p)
        assert d2.layers[0].filter_stack[0]["params"]["radius"] == 2
        d2.layers[0].filter_stack[0]["params"]["radius"] = 5   # правка
        assert d2.layers[0].filter_stack[0]["params"]["radius"] == 5


class TestTransform:
    def _img(self):
        img = np.zeros((40, 60, 4), dtype=np.float32)
        img[..., 3] = 1.0
        img[:, :30] = 1.0
        return img

    def test_translate(self):
        img = self._img()
        out = translate(img, 10, 5)
        assert out.shape == (40, 60, 4)
        # сдвиг (10,5): в кадре остаётся (60-10)×(40-5) пикселей
        assert out[..., 3].sum() == pytest.approx(50 * 35, abs=1e-3)

    def test_scale(self):
        out = scale(self._img(), 2, 0.5)
        assert out.shape == (20, 120, 4)

    def test_rotate_and_flip(self):
        r = rotate(self._img(), 90, expand=False)
        assert r.shape == (40, 60, 4)
        f = flip(self._img())
        assert np.allclose(f[:, ::-1], self._img())

    def test_skew_perspective_run(self):
        img = self._img()
        assert skew(img, 0.2, 0).shape == (40, 60, 4)
        assert perspective(img,
                           [(0, 0), (60, 0), (60, 40), (0, 40)],
                           [(5, 0), (55, 0), (60, 40), (0, 40)]).shape == \
            (40, 60, 4)

    def test_resample_choice_changes_result(self):
        near = scale(self._img(), 3, 3, resample="nearest")
        lanczos = scale(self._img(), 3, 3, resample="lanczos")
        assert not np.allclose(near, lanczos)
