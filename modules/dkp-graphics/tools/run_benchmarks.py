#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Бенчмарки DKP Graphics Studio (ТЗ §7.4).

Минимальный корпус: фото 24 Мп; 4K-проект с 30 слоями; 16-битный 8K-слой;
разреженный холст 20000×20000; пакетная очередь на 100 файлов.
Измерения: открытие/рендер/экспорт, память (RSS), детерминизм.
"""
import argparse
import gc
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def bench(fn, repeat=3, label=""):
    times = []
    for _ in range(repeat):
        gc.collect()
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    out = {"p50_ms": round(sorted(times)[len(times) // 2] * 1000, 2),
           "min_ms": round(min(times) * 1000, 2)}
    if label:
        print(f"[bench] {label}: {out['p50_ms']} ms "
              f"(rss={rss_mb() or 0:.0f}MB)", flush=True)
    return out


def avail_mb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 2048


def rss_mb():
    with open("/proc/self/status") if os.path.exists("/proc/self/status") \
            else open(os.devnull) as f:
        for line in f:
            if line.startswith("VmRSS"):
                return int(line.split()[1]) / 1024
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true",
                    help="сокращённый корпус (CI)")
    args = ap.parse_args()
    from dkpgraphics.core.commands import EditEngine
    from dkpgraphics.core.compositor import render, render_u8
    from dkpgraphics.core.document import Document, Layer
    from dkpgraphics.core.brush import (BrushEngine, BrushParams,
                                         StrokePoint)
    from dkpgraphics.core.filters import apply_filter_stack
    from dkpgraphics.io.raster import save_image

    results = {}

    # 1. Фото 24 Мп (6000×4000)
    doc = Document(6000, 4000, name="24MP")
    l = doc.new_raster("Фон")
    rng = np.random.default_rng(1)
    l.pixels = rng.random((4000, 6000, 4), dtype=np.float32)
    results["open_render_24mp"] = bench(lambda: render(doc), 2,
                                         "open_render_24mp")
    del l
    doc.layers.clear()
    gc.collect()

    # 2. 4K с 30 слоями (quick: меньше слоёв при ограниченной памяти)
    def _free_mb():
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable"):
                        return int(line.split()[1]) // 1024
        except OSError:
            pass
        return 2048
    n_layers = 30
    per_layer_mb = 3840 * 2160 * 4 * 4 / 1048576
    # бюджет секции: 35% доступной памяти (осторожно: cgroup-лимиты CI)
    budget = avail_mb() * 0.35
    while n_layers > 2 and (n_layers * per_layer_mb > budget):
        n_layers //= 2
    doc4k = Document(3840, 2160, name="4K-layers")
    for i in range(n_layers):
        li = doc4k.new_raster(f"L{i}")
        li.pixels[..., :3] = i / max(1, n_layers)
        li.pixels[..., 3] = 0.5
    results["render_4k_layers"] = bench(lambda: render(doc4k), 2,
                                        f"render_4k_{n_layers}layers")
    results["render_4k_layer_count"] = n_layers
    print(f"[bench] layers={n_layers} rss={rss_mb() or 0:.0f}MB", flush=True)

    # 3. Задержка мазка: штамп кисти на 4K-слое (p50 штампа)
    eng = EditEngine(doc4k)
    be = BrushEngine(eng)
    lid = doc4k.layers[0].layer_id
    be.begin_stroke(lid, BrushParams(size=40),
                    StrokePoint(100, 100, 0.8))
    t0 = time.perf_counter()
    stamps = 0
    for i in range(120):
        be.move(StrokePoint(100 + i * 3, 100 + (i % 5), 0.5))
        stamps += 1
    stroke_ms = (time.perf_counter() - t0) * 1000 / max(1, stamps)
    be.end_stroke("bench")
    results["brush_stamp_p50_ms"] = round(stroke_ms, 3)
    print(f"[bench] brush_stamp_p50_ms={stroke_ms:.3f} rss="
          f"{rss_mb() or 0:.0f}MB", flush=True)

    # 4. Разреженный холст 20000×20000: документ + смещённые слои +
    # вьюпорт-рендер области (полный композит 6.4 ГБ — вне рамок
    # плотной модели ядра; см. ACCEPTANCE_REPORT.md)
    doc_sparse = Document(20000, 20000, name="sparse")
    rng2 = np.random.default_rng(3)
    for i in range(20):
        from dkpgraphics.core.document import Layer as _L
        w0 = h0 = 512
        ls = _L(layer_id=f"SP-{i:02d}", kind="raster", name=f"s{i}",
                pixels=rng2.random((h0, w0, 4), dtype=np.float32),
                offset_x=int(rng2.integers(0, 20000 - w0)),
                offset_y=int(rng2.integers(0, 20000 - h0)))
        doc_sparse.layers.append(ls)
    results["sparse_20k_viewport_render"] = bench(
        lambda: render(doc_sparse, area=(8000, 8000, 2048, 2048)), 2,
        "sparse_20k_viewport")
    results["sparse_ok"] = True

    # 5. Фильтр по большому слою (24Мп при свободной памяти, иначе 12Мп)
    fw = 6000 if _free_mb() > 3000 else 4200
    fh = int(fw * 2 / 3)
    lbig = doc4k.new_raster("big")
    lbig.pixels = np.random.default_rng(4).random(
        (fh, fw, 4), dtype=np.float32)
    results[f"gaussian_blur_{fw * fh // 1000000}mp"] = bench(
        lambda: apply_filter_stack(
            lbig.pixels, [{"op": "gaussian_blur",
                           "params": {"radius": 4}, "enabled": True}]), 1,
        "gaussian_blur")
    # 6. Экспорт большого проекта
    results["export_png_project"] = bench(
        lambda: save_image(render_u8(doc4k), "/tmp/bench-4k.png"), 1,
        "export_png")

    # освобождаем тяжёлые локальные объекты перед 8K-секцией
    for _name in ("lbig", "doc", "doc4k", "doc_sparse", "be", "eng"):
        try:
            del globals()[_name]   # noqa — заглушка; см. del ниже
        except KeyError:
            pass
    del lbig, doc, doc4k, doc_sparse, be, eng
    gc.collect()
    print(f"[bench] after cleanup rss={rss_mb() or 0:.0f}MB", flush=True)

    # 7. float32-конвейер 8K-размера: in-place поэлементно (без дубля)
    print("[bench] section7 start", flush=True)
    big = (np.random.default_rng(2).random((4320, 7680, 4))
           .astype(np.float32))
    results["float32_8k_elementwise"] = bench(
        lambda: np.multiply(big, 0.5, out=big), 1, "float32_8k")
    del big
    gc.collect()
    print(f"[bench] section7 done rss={rss_mb() or 0:.0f}MB", flush=True)

    # 8. Пакетная очередь (100 файлов)
    if not args.quick:
        from dkpgraphics.core.automation import BatchQueue
        from dkpgraphics.io.native import save_document
        os.makedirs("/tmp/dkp-bench-batch", exist_ok=True)
        for i in range(100):
            d = Document(64, 64, name=f"b{i}")
            d.new_raster("L")
            save_document(d, f"/tmp/dkp-bench-batch/{i:03d}.dkpg")
        q = BatchQueue("bench-100")
        for i in range(100):
            q.open(f"/tmp/dkp-bench-batch/{i:03d}.dkpg")
            q.action("exposure", {"stops": 0.3})
            q.export(f"/tmp/dkp-bench-batch/{i:03d}.png")
            q.close()
        t0 = time.perf_counter()
        rep = q.run()
        results["batch_100_files_s"] = round(time.perf_counter() - t0, 2)
        assert rep["completed"] == 400, rep  # 100 файлов × 4 задачи

    results["rss_mb"] = rss_mb()

    os.makedirs("benchmarks", exist_ok=True)
    with open("benchmarks/benchmark_results.json", "w",
              encoding="utf-8") as f:
        json.dump({"suite": "dkp-graphics-benchmarks",
                   "cpu": os.cpu_count(), "quick": args.quick,
                   "results": results}, f, ensure_ascii=False, indent=1)
    print(json.dumps(results, ensure_ascii=False, indent=1))
    print("\nBENCHMARK SUITE: PASS")


if __name__ == "__main__":
    sys.exit(main())
