#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Эталонные сценарии приёмки (ТЗ §7.2) — демо-артефакты в demo/.

Приоритетные первые сценарии ТЗ §6: афиша RU+HE, ретушь RAW-фото,
иллюстрация с планшета (эталонные мазки), импорт многослойного PSD.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEMO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo")


def scenario_poster():
    """Афиша на русском и иврите с печатным PDF (сценарий 2)."""
    from dkpgraphics.core.document import Document, Layer
    from dkpgraphics.core.text import make_text_payload
    from dkpgraphics.core.vector import (make_vector_payload, shape_ellipse,
                                          shape_star)
    from dkpgraphics.io.pdfx import export_print_pdf
    from dkpgraphics.io.raster import save_image
    from dkpgraphics.core.compositor import render_u8
    doc = Document(800, 1130, name="Афиша Дикенократии", dpi=300)
    bg = doc.new_raster("Фон")
    yy, xx = np.mgrid[0:1130, 0:800]
    bg.pixels[..., 0] = 0.07 + 0.05 * (yy / 1130)
    bg.pixels[..., 1] = 0.08 + 0.07 * (xx / 800)
    bg.pixels[..., 2] = 0.28 - 0.12 * (yy / 1130)
    bg.pixels[..., 3] = 1.0
    sun = Layer(layer_id="L-sun", kind="vector", name="שמש",
                payload=make_vector_payload([shape_ellipse(640, 180, 70, 70)]))
    sun.payload["paths"][0]["fill_color"] = [1.0, 0.82, 0.25, 1.0]
    doc.add_layer(sun)
    star = Layer(layer_id="L-star", kind="vector", name="כוכב",
                 payload=make_vector_payload([shape_star(150, 200, 60, 25, 5)]))
    star.payload["paths"][0]["fill_color"] = [1.0, 0.4, 0.15, 1.0]
    doc.add_layer(star)
    he = Layer(layer_id="L-he", kind="text", name="עברית",
               payload=make_text_payload("פסטיבל דיקנוקרטיה 2027", size=54,
                                          color=(1, 0.95, 0.35, 1)))
    he.offset_x, he.offset_y = 60, 60
    doc.add_layer(he)
    ru = Layer(layer_id="L-ru", kind="text", name="Русский",
               payload=make_text_payload("ФЕСТИВАЛЬ ДИКЕНОКРАТИИ", size=44,
                                        color=(1, 1, 1, 1)))
    ru.offset_x, ru.offset_y = 60, 320
    doc.add_layer(ru)
    ru2 = Layer(layer_id="L-ru2", kind="text", name="Детали",
                payload=make_text_payload("Иерусалим · 14–16 мая · вход свободный",
                                           size=30, color=(0.85, 0.85, 0.9, 1)))
    ru2.offset_x, ru2.offset_y = 60, 480
    doc.add_layer(ru2)
    mix = Layer(layer_id="L-mix", kind="text", name="Смешанный",
                payload=make_text_payload("שלום мир peace שלום", size=34,
                                           color=(0.7, 0.9, 1, 1)))
    mix.offset_x, mix.offset_y = 60, 620
    doc.add_layer(mix)
    save_image(render_u8(doc), f"{DEMO}/poster.png")
    export_print_pdf(doc, f"{DEMO}/poster-print.pdf", dpi=300,
                     bleed_mm=3.0, crop_marks=True)
    from dkpgraphics.io.native import save_document
    save_document(doc, f"{DEMO}/poster.dkpg")
    # SVG-логотип (сценарий 7)
    from dkpgraphics.io import exchange
    exchange.export_svg(doc, f"{DEMO}/poster-logo.svg")
    return "poster: PNG + печатный PDF + .dkpg + SVG"


def scenario_retouch():
    """Ретушь: выделение объекта + удаление + заливка (сценарии 1/8)."""
    from dkpgraphics.core import ai
    from dkpgraphics.io.raster import save_image
    h, w = 480, 640
    px = np.zeros((h, w, 4), dtype=np.float32)
    px[..., 3] = 1.0
    yy, xx = np.mgrid[0:h, 0:w]
    rng = np.random.default_rng(5)
    grad = np.clip(0.25 + 0.15 * (yy / h) + 0.1 * rng.random((h, w)), 0, 1)
    px[..., :3] = grad[..., None]
    obj = ((xx - 420) ** 2 + (yy - 120) ** 2) < 60 ** 2
    px[..., 0][obj], px[..., 1][obj], px[..., 2][obj] = 0.15, 0.5, 0.8
    save_image(px, f"{DEMO}/retouch-before.png")
    sel = ai.select_object(px, (340, 50, 170, 160))
    alpha = ai.matting(px, sel * 0.999)
    px2 = px.copy()
    px2[..., 3] = alpha          # объект на отдельной маске
    save_image(px2, f"{DEMO}/retouch-matted.png")
    mask = np.zeros((h, w), dtype=np.float32)
    mask[100:180, 380:460] = 1.0
    removed = ai.remove_objects(px, mask)
    save_image(removed, f"{DEMO}/retouch-removed.png")
    return "retouch: выделение+маттинг+удаление (локально, без сети)"


def scenario_tablet_strokes():
    """Иллюстрация с планшета: эталонные мазки (сценарий 6 — логика)."""
    from dkpgraphics.core.brush import BrushParams, StrokePoint, reference_stroke
    from dkpgraphics.core.compositor import render
    from dkpgraphics.core.document import Document, Layer
    from dkpgraphics.io.raster import save_image
    from dkpgraphics.core.color import f32_to_u8
    doc = Document(900, 500)
    canvas = doc.new_raster("Бумага")
    canvas.pixels[..., :3] = 0.98
    canvas.pixels[..., 3] = 1.0
    layers = []
    for color, size in (((0.9, 0.4, 0.1, 1), 26), ((0.2, 0.3, 0.8, 1), 14),
                        ((0.1, 0.6, 0.3, 1), 34)):
        l = Layer(layer_id=f"L-{len(layers)}", kind="raster",
                  name="мазок", pixels=np.zeros((500, 900, 4), np.float32))
        doc.add_layer(l)
        layers.append((l, color, size))
    for (l, color, size) in layers:
        pts = [StrokePoint(80 + i * 28, 120 + 90 * np.sin(i / 3.2) * 0.9,
                            pressure=0.25 + 0.55 * abs(np.sin(i / 4)),
                            tilt=0.2)
               for i in range(28)]
        from dkpgraphics.core.brush import BrushEngine
        from dkpgraphics.core.commands import EditEngine
        be = BrushEngine(EditEngine(doc))
        be.begin_stroke(l.layer_id, BrushParams(size=size, color=color,
                                                hardness=0.6,
                                                stabilizer=0.3), pts[0])
        for p in pts[1:]:
            be.move(p)
        be.end_stroke("демо-мазок")
    save_image(render(doc), f"{DEMO}/tablet-strokes.png")
    return "tablet: детерминированные мазки с динамикой нажима"


def scenario_psd_animation():
    """Многослойный PSD-обмен + анимация (сценарии 3/6)."""
    from dkpgraphics.core.document import Document, Layer
    from dkpgraphics.core import anim
    from dkpgraphics.io import exchange
    from dkpgraphics.io.raster import save_apng, save_png_sequence
    doc = Document(480, 320, name="PSD+Anim")
    sky = doc.new_raster("Небо")
    sky.pixels[..., :3] = (0.4, 0.6, 0.9)
    sky.pixels[..., 3] = 1.0
    cloud = doc.new_raster("Облако")
    yy, xx = np.mgrid[0:320, 0:480]
    cloud.pixels[..., :3] = 1.0
    cloud.pixels[..., 3] = (((xx - 120) ** 2 + (yy - 110) ** 2) < 55 ** 2)
    doc.add_layer(Layer(layer_id="G", kind="group", name="Сцена"))
    ball = doc.new_raster("Мяч")
    ball.pixels[..., 0] = 1.0
    ball.pixels[..., 3] = ((xx - 60) ** 2 + (yy - 250) ** 2) < 28 ** 2
    doc.layers.append(Layer(layer_id="G-end", kind="group_end"))
    # PSD-экспорт (композит) и повторный импорт
    rep = exchange.export_psd(doc, f"{DEMO}/scene.psd")
    doc2, _ = exchange.import_psd(f"{DEMO}/scene.psd")
    # анимация: 6 кадров движения мяча
    anim.ensure_frames(doc, 6)
    for f in range(6):
        anim.set_layer_frame(doc, ball.layer_id, f, offset_x=f * 72)
        anim.set_exposure(doc, f, 2)
    anim.set_loop(doc, 0, 5)
    frames = anim.render_all_frames(doc)
    save_png_sequence(frames, f"{DEMO}/anim-frames")
    save_apng(frames, f"{DEMO}/anim.apng", fps=10)
    return f"psd+anim: экспорт {rep['path']} + 6 кадров (PNG-последовательность + APNG)"


def scenario_batch():
    """Пакетная очередь + водяной знак (сценарий 9)."""
    from dkpgraphics.core.automation import BatchQueue
    from dkpgraphics.core.document import Document
    from dkpgraphics.io.native import save_document
    from dkpgraphics.io.raster import save_image
    from dkpgraphics.core.color import u8_to_f32
    import time
    for i in range(5):
        doc = Document(160, 120, name=f"b{i}")
        l = doc.new_raster("L")
        l.pixels[..., :3] = i / 8
        l.pixels[..., 3] = 1.0
        save_document(doc, f"{DEMO}/batch-{i}.dkpg", embed_composite=False)
        save_image(l.pixels, f"{DEMO}/batch-{i}.png")
    q = BatchQueue("demo")
    for i in range(5):
        q.open(f"{DEMO}/batch-{i}.dkpg") \
         .action("exposure", {"stops": 0.3}) \
         .action("watermark", {"text": "© DKP", "size": 16}) \
         .export(f"{DEMO}/batch-out-{i}.png").close()
    t0 = time.perf_counter()
    rep = q.run()
    return f"batch: {rep['completed']}/{rep['total']} задач за " \
           f"{time.perf_counter() - t0:.2f} с"


def main():
    os.makedirs(DEMO, exist_ok=True)
    for fn in (scenario_poster, scenario_retouch, scenario_tablet_strokes,
               scenario_psd_animation, scenario_batch):
        print("[demo]", fn.__name__, "->", fn(), flush=True)
    print("\nDEMO SCENARIOS: OK")


if __name__ == "__main__":
    main()
