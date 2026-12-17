#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1.4: p95 задержки «событие ввода → показ изменённого холста».

Методика: на документе с N слоями выполняется серия событий; каждое
событие = сегмент мазка (10 stamp-вызовов кисти) + композит видимой
области (viewport 1600×900) + конвертация QImage/Pixmap (показ).
Прогрев: 20 событий до измерений.  Фиксация вывода: offscreen-рендер
в QImage (тот же путь, что CanvasView.refresh()).  Сырые замеры — в
benchmarks/p95_raw_*.json; сводка — p50/p95/peak RSS.

Целевая нагрузка ТЗ: 4K-документ (3840×2160) с 30 слоями.  При
нехватке памяти среды выполняется ДОСТИГНУТАЯ конфигурация (меньше
пикселей на слой — вид и размер слоёв фиксируются), целевая
запускается флагом --target (для машины с ≥8 ГБ).
"""
import argparse
import gc
import json
import os
import platform
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def rss_mb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def cpu_info():
    try:
        with open("/proc/cpuinfo") as f:
            model = ""
            cores = 0
            for line in f:
                if line.startswith("model name") and not model:
                    model = line.split(":", 1)[1].strip()
                if line.startswith("processor"):
                    cores += 1
            return {"model": model, "logical_cores": cores}
    except OSError:
        return {}


def ram_total_mb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:  # предзагрузка libEGL для headless-сред (setup_headless_egl.sh)
        import ctypes
        for cand in (os.environ.get("DKP_EGL_PATH", ""),
                     "/home/z/my-project/.tools/libegl/usr/lib/"
                     "x86_64-linux-gnu/libEGL.so.1"):
            if cand and os.path.exists(cand):
                ctypes.CDLL(cand, mode=ctypes.RTLD_GLOBAL)
                break
    except Exception:
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--target", action="store_true",
                    help="целевая нагрузка ТЗ: 30 полноразмерных 4K-слоёв")
    ap.add_argument("--mid", action="store_true",
                    help="промежуточная: 12 слоёв 1920×1080")
    ap.add_argument("--events", type=int, default=200)
    ap.add_argument("--warmup", type=int, default=20)
    ap.add_argument("--out-dir", default="benchmarks")
    args = ap.parse_args()

    from PySide6 import QtGui, QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    from dkpgraphics.core.brush import BrushEngine, BrushParams, StrokePoint
    from dkpgraphics.core.commands import EditEngine
    from dkpgraphics.core.color import f32_to_u8
    from dkpgraphics.core.document import Document

    W, H = 3840, 2160          # холст 4K (ТЗ: 4K-документ, 30 слоёв)
    if args.target:
        # целевая нагрузка ТЗ: 30 полноразмерных 4K-слоёв (нужно ≥8 ГБ)
        LW, LH, N = 3840, 2160, 30
    elif args.mid:
        # промежуточная: 12 слоёв 1920×1080
        LW, LH, N = 1920, 1080, 12
    else:
        # достигнутая в QA-среде: 30 слоёв 640×360 (счёт слоёв целевой,
        # размер пиксельных данных — по бюджету памяти среды; см. отчёт)
        LW, LH, N = 640, 360, 30
    VIEW_W, VIEW_H = 1600, 900  # видимая область (viewport)

    doc = Document(W, H, name="p95-bench")
    rng = np.random.default_rng(11)
    from dkpgraphics.core.document import Layer
    layer_ids = []
    for i in range(N):
        l = Layer(layer_id=f"PL-{i:02d}", kind="raster", name=f"L{i}",
                  pixels=rng.random((LH, LW, 4), dtype=np.float32) * 0.8,
                  offset_x=int(rng.integers(0, W - LW)),
                  offset_y=int(rng.integers(0, H - LH)))
        doc.layers.append(l)
        layer_ids.append(l.layer_id)
    # активный слой — верхний, видимый в центре вьюпорта
    top = Layer(layer_id="PL-top", kind="raster", name="top",
                pixels=np.zeros((VIEW_H, VIEW_W, 4), dtype=np.float32),
                offset_x=(W - VIEW_W) // 2, offset_y=(H - VIEW_H) // 2)
    doc.layers.append(top)
    layer_ids.append(top.layer_id)

    eng = EditEngine(doc)
    brush = BrushEngine(eng)
    brush.begin_stroke(top.layer_id,
                       BrushParams(size=40, color=(0.9, 0.5, 0.1, 1.0)),
                       StrokePoint(800, 450, 0.9))

    def one_event(k: int) -> float:
        """Событие ввода → показ изменённого холста (viewport)."""
        t0 = time.perf_counter()
        for j in range(10):    # сегмент мазка (штампы кисти)
            brush.move(StrokePoint(800 + j * 3 + (k % 7), 450 + (k % 11),
                                   0.6 + 0.3 * ((k + j) % 3) / 3))
        # композит видимой области
        from dkpgraphics.core.compositor import render
        img = render(doc, area=((W - VIEW_W) // 2, (H - VIEW_H) // 2,
                                VIEW_W, VIEW_H))
        # показ: конвертация в QImage/Pixmap (путь CanvasView.refresh)
        u8 = f32_to_u8(img)
        qimg = QtGui.QImage(u8, VIEW_W, VIEW_H, 4 * VIEW_W,
                            QtGui.QImage.Format.Format_RGBA8888)
        pix = QtGui.QPixmap.fromImage(qimg)
        assert not pix.isNull()
        return time.perf_counter() - t0

    # прогрев
    for k in range(args.warmup):
        one_event(k)
    gc.collect()

    # измерения
    samples = []
    peak = rss_mb()
    for k in range(args.events):
        dt = one_event(k)
        samples.append(round(dt * 1000, 3))
        peak = max(peak, rss_mb())

    brush.end_stroke("bench")

    arr = sorted(samples)
    p50 = arr[len(arr) // 2]
    p95 = arr[int(len(arr) * 0.95)]
    env = {
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "cpu": cpu_info(),
        "ram_total_mb": ram_total_mb(),
        "gpu": "нет (программный рендер, offscreen)",
        "qt": "PySide6 offscreen",
        "canvas": f"{W}x{H}",
        "layer_count": N,
        "layer_size": f"{LW}x{LH} float32 RGBA ({N} шт.) + активный "
                      f"{VIEW_W}x{VIEW_H}",
        "viewport": f"{VIEW_W}x{VIEW_H}",
        "events": args.events,
        "warmup": args.warmup,
        "load": ("target" if args.target else
                 "mid" if args.mid else "achieved"),
        "note": "достигнутая конфигурация QA-среды (лимит ~2 ГБ/процесс): "
                "счёт слоёв целевой (30), пиксельный размер слоёв "
                "уменьшен; целевая — --target",
    }
    result = {"environment": env,
              "p50_ms": round(p50, 3), "p95_ms": round(p95, 3),
              "min_ms": arr[0], "max_ms": arr[-1],
              "peak_rss_mb": round(peak, 1),
              "raw_ms": samples}
    os.makedirs(args.out_dir, exist_ok=True)
    tag = ("target" if args.target else
           "mid" if args.mid else "achieved")
    out = os.path.join(args.out_dir, f"p95_raw_{tag}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items()
                      if k != "raw_ms"}, ensure_ascii=False, indent=1))
    print(f"raw -> {out}")
    print("P95 MEASUREMENT: DONE")


if __name__ == "__main__":
    main()
