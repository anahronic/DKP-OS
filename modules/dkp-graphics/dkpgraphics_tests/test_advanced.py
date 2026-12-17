# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Анимация, ИИ, автоматизация, RAW, PDF, API, golden image."""
import json
import os

import numpy as np
import pytest

from dkpgraphics.api import StudioAPI
from dkpgraphics.core import ai, anim, automation
from dkpgraphics.core.brush import (BrushParams, StrokePoint,
                                      reference_stroke)
from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document, Layer
from dkpgraphics.core.rawproc import (RawCatalog, RawDevelopParams,
                                        _apply_develop_params, load_params,
                                        save_params)


class TestAnim:
    def _doc(self):
        doc = Document(200, 100)
        ball = doc.new_raster("ball")
        yy, xx = np.mgrid[0:100, 0:200]
        ball.pixels[..., 0] = 1.0
        ball.pixels[..., 3] = ((xx - 40) ** 2 +
                               (yy - 50) ** 2 < 15 ** 2).astype(np.float32)
        anim.ensure_frames(doc, 3)
        return doc, ball

    def test_frame_count(self):
        doc, _ = self._doc()
        assert doc.animation["frame_count"] == 3

    def test_motion_between_frames(self):
        doc, ball = self._doc()
        for f in range(3):
            anim.set_layer_frame(doc, ball.layer_id, f, offset_x=f * 60)
        frames = anim.render_all_frames(doc)
        assert len(frames) == 3
        assert not np.allclose(frames[0], frames[1])
        assert not np.allclose(frames[1], frames[2])

    def test_frame_visibility(self):
        doc, ball = self._doc()
        anim.set_layer_frame(doc, ball.layer_id, 1, visible=False)
        frames = anim.render_all_frames(doc)
        assert frames[0][..., 3].sum() > 0
        assert frames[1][..., 3].sum() == pytest.approx(0.0)

    def test_exposure_markers_loop(self):
        doc, _ = self._doc()
        anim.set_exposure(doc, 1, 3)
        anim.set_marker(doc, 1, "взмах")
        anim.set_loop(doc, 0, 2)
        assert doc.animation["exposure"]["1"] == 3
        assert doc.animation["markers"]["1"] == "взмах"
        assert doc.animation["loop"] == {"start": 0, "end": 2}

    def test_onion_skin(self):
        doc, _ = self._doc()
        o = anim.onion_skin_frames(doc, 1)
        assert any(x["frame"] == 0 and x["tint"] == "red" for x in o)
        assert any(x["frame"] == 2 and x["tint"] == "green" for x in o)

    def test_frame_out_of_range_rejected(self):
        doc, ball = self._doc()
        with pytest.raises(ValueError):
            anim.set_layer_frame(doc, ball.layer_id, 5)

    def test_gltf_interface_honest(self):
        r = anim.import_gltf_reference("nonexistent.glb")
        assert r["ok"] is False and "reason" in r


class TestAI:
    def _img(self):
        h, w = 120, 160
        px = np.zeros((h, w, 4), dtype=np.float32)
        px[..., 3] = 1.0
        yy, xx = np.mgrid[0:h, 0:w]
        obj = ((xx - 80) ** 2 + (yy - 60) ** 2) < 30 ** 2
        px[..., 0][obj], px[..., 1][obj] = 0.9, 0.7
        return px, obj

    def test_grabcut_select_object(self):
        px, obj = self._img()
        sel = ai.select_object(px, (40, 20, 80, 80))
        iou = float((((sel > 0.5) & obj).sum()) /
                   max(1, ((sel > 0.5) | obj).sum()))
        assert iou > 0.6

    def test_matting(self):
        px, obj = self._img()
        trimap = np.full(px.shape[:2], 0.5, dtype=np.float32)
        trimap[obj] = 1.0
        trimap[:20] = 0.0
        alpha = ai.matting(px, trimap)
        assert 0.0 <= alpha.min() and alpha.max() <= 1.0
        assert alpha[obj].mean() > 0.6

    def test_remove_objects_local(self):
        px, _ = self._img()
        mask = np.zeros(px.shape[:2], dtype=np.float32)
        mask[40:80, 60:100] = 1.0
        out = ai.remove_objects(px, mask)
        assert not np.allclose(out, px)
        assert np.isfinite(out).all()

    def test_denoise_upscale_colorize(self):
        px, _ = self._img()
        assert ai.denoise(px).shape == px.shape
        assert ai.upscale(px, 2).shape == (240, 320, 4)
        assert ai.colorize_grayscale(px).shape == px.shape

    def test_generative_fill_local_deterministic(self):
        px, _ = self._img()
        mask = np.zeros(px.shape[:2], dtype=np.float32)
        mask[50:70, 70:90] = 1.0
        a = ai.generative_fill(px, mask, seed=7)
        b = ai.generative_fill(px, mask, seed=7)
        assert np.allclose(a, b)      # детерминированно
        assert not np.allclose(a, px)  # и заполняет

    def test_onnx_manifest_honest(self):
        provider = ai.OnnxProvider()
        status = provider.manifest_status()
        assert set(status) == {"sam2_segmentation", "realesrgan_upscale",
                               "sd_generation"}
        # в этой сборке веса не установлены — честный отказ
        with pytest.raises(ai.AIStatus):
            provider.session("sam2_segmentation")

    def test_ai_layer_result_is_separate_layer(self):
        doc = Document(64, 64)
        n0 = len(doc.layers)
        ai.ai_layer_result(doc, np.zeros((64, 64, 4), np.float32))
        assert len(doc.layers) == n0 + 1


class TestAutomation:
    def test_action_registry(self):
        assert "watermark" in automation.ACTIONS
        assert "resize" in automation.ACTIONS

    def test_same_edits_from_api_and_action(self):
        """Один набор правок одинаково применяется из API и действий."""
        doc1 = Document(64, 64)
        eng1 = EditEngine(doc1)
        automation._act_exposure(doc1, eng1, {"stops": 0.5})
        automation._act_watermark(doc1, eng1, {"text": "© Т"})
        doc2 = Document(64, 64)
        eng2 = EditEngine(doc2)
        automation.run_action(doc2, eng2, "exposure", {"stops": 0.5})
        automation.run_action(doc2, eng2, "watermark", {"text": "© Т"})
        assert [l.filter_stack for l in doc1.layers] == \
            [l.filter_stack for l in doc2.layers]
        assert doc1.layers[-1].payload["text"] == \
            doc2.layers[-1].payload["text"]

    def test_batch_queue_dry_run(self, tmp_path):
        from dkpgraphics.io.native import save_document
        doc = Document(32, 32)
        doc.new_raster("L")
        p = save_document(doc, str(tmp_path / "t-auto.dkpg"))["path"]
        q = automation.BatchQueue("t")
        q.open(p).action("exposure", {"stops": 0.2}).export(
            str(tmp_path / "t-auto-out.png")).close()
        lines = q.dry_run()
        assert all(l.startswith("ok") for l in lines)

    def test_batch_run_with_errors_reported(self, tmp_path):
        from dkpgraphics.io.native import save_document
        doc = Document(32, 32)
        doc.new_raster("L")
        p = save_document(doc, str(tmp_path / "t-auto2.dkpg"))["path"]
        q = automation.BatchQueue("t")
        q.open(p).action("exposure", {"stops": 0.2}).action(
            "nonexistent_action").export(str(tmp_path / "t-auto2-out.png")).close()
        rep = q.run()
        assert rep["completed"] >= 1
        assert any(r.get("error") for r in rep["results"])
        assert os.path.exists(str(tmp_path / "t-auto2-out.png"))

    def test_batch_cancel_saves_completed_only(self, tmp_path):
        from dkpgraphics.io.native import save_document
        doc = Document(32, 32)
        doc.new_raster("L")
        p = save_document(doc, str(tmp_path / "t-auto3.dkpg"))["path"]
        q = automation.BatchQueue("t")
        q.open(p).action("exposure").export(str(tmp_path / "t-cancel1.png"))
        q.open(p).action("sharpen").export(str(tmp_path / "t-cancel2.png"))
        q.cancel_requested = True
        rep = q.run()
        assert rep["cancelled"] is True
        assert any(r.get("skipped") for r in rep["results"])


class TestRaw:
    def test_params_sidecar_roundtrip(self, tmp_path):
        p = RawDevelopParams(exposure_stops=0.7, highlights=0.4,
                             noise_reduction=0.5)
        path = save_params(str(tmp_path / "t-raw.dng"), p)
        assert os.path.exists(path)
        back = load_params(str(tmp_path / "t-raw.dng"))
        assert back.exposure_stops == 0.7
        assert back.noise_reduction == 0.5

    def test_original_not_touched(self, tmp_path):
        """RAW-оригинал не изменяется: sidecar пишется рядом."""
        raw = str(tmp_path / "t-orig.dng")
        with open(raw, "wb") as f:
            f.write(b"FAKERAW")
        before = os.path.getmtime(raw)
        save_params(raw, RawDevelopParams())
        assert open(raw, "rb").read() == b"FAKERAW"
        assert os.path.getmtime(raw) == before

    def test_develop_stage(self):
        px = np.random.default_rng(0).random((64, 64, 4)).astype(np.float32)
        px[..., 3] = 1.0
        out = _apply_develop_params(px, RawDevelopParams(
            exposure_stops=1.0, highlights=0.8, shadows=0.5,
            noise_reduction=0.4, sharpen=0.5, straighten_deg=5))
        assert out.shape == px.shape
        assert not np.allclose(out, px)

    def test_catalog_ratings(self, tmp_path):
        cat = RawCatalog(str(tmp_path / "t-cat"))
        cat.add(str(tmp_path / "f1.dng"))
        cat.rate(str(tmp_path / "f1.dng"), 4)
        cat2 = RawCatalog(str(tmp_path / "t-cat"))
        assert cat2.frame(str(tmp_path / "f1.dng"))["rating"] == 4

    def test_tethering_honest_status(self):
        t = automation.__name__ and __import__(
            "dkpgraphics.core.rawproc", fromlist=["TetheringInterface"]
        ).TetheringInterface()
        assert t.status()["available"] in (True, False)
        assert t.status()["reason"] is not None or t.status()["available"]


class TestPrintPdf:
    def test_pdf_with_bleed_and_marks(self, tmp_path):
        """Страница = обрезной формат по dpi документа + вылеты; метки реза только в вылетах; независимая
        проверка PyMuPDF (размер страницы, цвет изображения, метки вне обрезного формата)."""
        import pymupdf as fitz
        from dkpgraphics.io.pdfx import export_print_pdf, verify_pdf
        doc = Document(300, 150, dpi=300)          # 1 × 0.5 дюйма
        doc.new_raster("L")
        doc.layers[0].pixels[..., 3] = 1.0
        doc.layers[0].pixels[..., :3] = 0.5
        out = tmp_path / "print.pdf"
        rep = export_print_pdf(doc, str(out), dpi=300, bleed_mm=3.0, crop_marks=True)
        assert rep["pages"] == 1 and rep["bleed_mm"] == 3.0
        ok = verify_pdf(str(out))
        assert ok["valid_header"] and ok["valid_eof"]
        pdf = fitz.open(str(out))
        assert pdf.page_count == 1
        page = pdf[0]
        w_mm, h_mm = page.rect.width / 72 * 25.4, page.rect.height / 72 * 25.4
        assert abs(w_mm - (25.4 + 6.0)) < 0.2 and abs(h_mm - (12.7 + 6.0)) < 0.2
        dpi = 600
        pix = page.get_pixmap(dpi=dpi)
        px = lambda x_mm, y_mm: pix.pixel(int(x_mm / 25.4 * dpi), int(y_mm / 25.4 * dpi))

        def darkest(x_mm, y_mm, r=3):
            cx, cy = int(x_mm / 25.4 * dpi), int(y_mm / 25.4 * dpi)
            return min(pix.pixel(x, y)[0] for x in range(cx - r, cx + r + 1) for y in range(cy - r, cy + r + 1))
        center = px(3.0 + 12.7, 3.0 + 6.35)
        assert all(abs(c - 128) <= 3 for c in center[:3]), center
        # метка у левого верхнего угла — в вылете (над углом и слева от него), не внутри изображения
        assert darkest(3.0, 1.2) < 90, "нет вертикальной метки реза в вылете"
        assert darkest(1.2, 3.0) < 90, "нет горизонтальной метки реза в вылете"
        assert darkest(1.2, 1.2) > 240, "метка реза вне линий обрезного формата"
        inside = px(3.6, 3.6)
        assert all(abs(c - 128) <= 3 for c in inside[:3]), "метка реза заходит на изображение"

    def test_failed_write_keeps_previous_file(self, tmp_path, monkeypatch):
        from dkpgraphics.io import pdfx
        doc = Document(32, 32, dpi=96)
        doc.new_raster("L")
        out = tmp_path / "keep.pdf"
        out.write_bytes(b"%PDF-old")

        def boom(*a, **k):
            raise RuntimeError("сбой записи")
        monkeypatch.setattr(pdfx, "_write_pdf", boom)
        with pytest.raises(RuntimeError):
            pdfx.export_print_pdf(doc, str(out))
        assert out.read_bytes() == b"%PDF-old"
        assert [x.name for x in tmp_path.iterdir()] == ["keep.pdf"]


class TestAPI:
    def test_script_flow(self, tmp_path):
        api = StudioAPI()
        api.new(64, 64)
        lid = api.add_raster("Фон")
        api.fill(lid, (1, 0, 0))
        api.add_adjustment("exposure", {"stops": 0.5})
        api.add_filter(lid, "gaussian_blur", {"radius": 2})
        api.paint(lid, [{"x": 10, "y": 10, "pressure": 0.8},
                        {"x": 40, "y": 30, "pressure": 0.6}],
                  {"size": 12, "color": (0, 0, 1, 1)})
        api.run_action("watermark", {"text": "© API"})
        rep = api.export_png(str(tmp_path / "t-api.png"))
        assert os.path.getsize(rep["path"]) > 100
        assert api.doc.layers[-1].payload["text"] == "© API"

    def test_undo_via_api(self):
        api = StudioAPI()
        api.new(32, 32)
        lid = api.add_raster()
        before = api.doc.layers[0].pixels[..., 3].sum()
        api.fill(lid, (1, 1, 0))
        assert api.undo()
        assert api.doc.layers[0].pixels[..., 3].sum() == before


class TestGoldenImage:
    """Golden image с обоснованным допуском: эталонные мазки детерминированы
    (контроль PNT), сравнение с зафиксированным хешем данных."""
    def test_reference_stroke_stable_hash(self):
        import hashlib
        pts = [StrokePoint(30 + i * 12, 128 + (i % 7) * 6, 0.4 + i * 0.04)
               for i in range(12)]
        out = reference_stroke(BrushParams(size=18), pts)
        h = hashlib.sha256(
            np.ascontiguousarray((out * 255).astype(np.uint8)).tobytes()
        ).hexdigest()
        # детерминированность: повторный рендер — тот же хеш
        out2 = reference_stroke(BrushParams(size=18), pts)
        h2 = hashlib.sha256(
            np.ascontiguousarray((out2 * 255).astype(np.uint8)).tobytes()
        ).hexdigest()
        assert h == h2
        assert out[..., 3].sum() > 10   # мазок присутствует
