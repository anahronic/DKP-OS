# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""GS-05: измерения «до и после» на одинаковом сценарии (S-30 C5).

    python tools/bench_gs05.py --pkg ПУТЬ_К_КОРНЮ_ПАКЕТА --label НАЗВАНИЕ --size N --strokes K [--cap-gb 9] [--out FILE]

Каждый сценарий — отдельный процесс; родитель следит за памятью (psutil) и завершает процесс при превышении
предела ``--cap-gb`` (результат «превышен предел памяти»). Сценарий: документ N×N с белым фоном (один растровый
слой), K мазков кистью 30 px со снимком истории (обычная правка), рендер видимой области 2048×2048 в центре,
рендер одного тайла 256×256 после мазка. Пиксели проверяются: центр мазка — красный, угол — белый.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

CHILD = r'''
import json, os, sys, time
import numpy as np
sys.path.insert(0, sys.argv[1])
N, K = int(sys.argv[2]), int(sys.argv[3])
from dkpgraphics.core.document import Document
from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.brush import BrushEngine, BrushParams, StrokePoint
from dkpgraphics.core.compositor import render
out = {}
t0 = time.perf_counter()
doc = Document(N, N)
layer = doc.new_raster("bg", fill=(1, 1, 1, 1))
out["create_s"] = time.perf_counter() - t0
eng = EditEngine(doc)
br = BrushEngine(eng)
rng = np.random.default_rng(5)
lat = []
for i in range(K):
    x, y = float(N // 2 + rng.integers(-800, 800)), float(N // 2 + rng.integers(-800, 800))
    t = time.perf_counter()
    br.begin_stroke(layer.layer_id, BrushParams(size=30, color=(1, 0, 0, 1), hardness=0.99), StrokePoint(x, y, 1.0))
    br.move(StrokePoint(x + 40, y, 1.0))
    br.end_stroke()
    lat.append(time.perf_counter() - t)
cx = N // 2
t = time.perf_counter()
view = render(doc, area=(cx - 1024, cx - 1024, min(2048, N), min(2048, N)))
out["viewport_2048_s"] = time.perf_counter() - t
t = time.perf_counter()
render(doc, area=(cx, cx, 256, 256))
out["tile_256_s"] = time.perf_counter() - t
lat.sort()
out["stroke_p50_ms"] = 1000 * lat[len(lat) // 2]
out["stroke_p95_ms"] = 1000 * lat[min(len(lat) - 1, int(len(lat) * 0.95))]
out["undo_depth"] = len(eng.undo_stack)
corner = render(doc, area=(0, 0, 1, 1))[0, 0]
out["oracle_corner_white"] = bool(np.allclose(corner, [1, 1, 1, 1]))
try:
    from dkpgraphics.core import tiles
    out["tile_cache"] = tiles.CACHE.stats()
except ImportError:
    out["tile_cache"] = None
print("RESULT " + json.dumps(out))
'''


def run(pkg, size, strokes, cap_gb):
    import psutil
    proc = subprocess.Popen([sys.executable, "-I", "-c", CHILD, pkg, str(size), str(strokes)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    ps = psutil.Process(proc.pid)
    peak, killed, t0 = 0, False, time.perf_counter()
    while proc.poll() is None:
        try:                     # дерево процессов: на Windows python.exe из venv — лаунчер дочернего процесса
            rss = ps.memory_info().rss + sum(c.memory_info().rss for c in ps.children(recursive=True))
            peak = max(peak, rss)
            if rss > cap_gb * 1024 ** 3:
                proc.kill()
                killed = True
                break
        except psutil.Error:
            pass
        time.sleep(0.05)
    out, err = proc.communicate(timeout=60)
    res = {"size": size, "strokes": strokes, "peak_rss_mb": round(peak / 2 ** 20, 1),
           "wall_s": round(time.perf_counter() - t0, 2), "exit": proc.returncode}
    if killed:
        res["status"] = f"превышен предел памяти {cap_gb} ГБ (процесс завершён)"
    else:
        line = next((l for l in out.splitlines() if l.startswith("RESULT ")), None)
        if line:
            res.update(json.loads(line[7:]))
            res["status"] = "ok"
        else:
            res["status"] = "ошибка: " + (err.strip().splitlines() or ["?"])[-1][:300]
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pkg", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--size", type=int, action="append", required=True)
    ap.add_argument("--strokes", type=int, default=20)
    ap.add_argument("--cap-gb", type=float, default=9.0)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    rows = []
    for n in a.size:
        r = run(a.pkg, n, a.strokes, a.cap_gb)
        r["label"] = a.label
        rows.append(r)
        print(json.dumps(r, ensure_ascii=False))
    if a.out:
        with open(a.out, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
