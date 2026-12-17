# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тайловое ядро Graphics Studio (S-30 C5, GS-05, U07): точность против плотного эталона, копирование при
записи, разреженность, выгрузка на диск по бюджету, большой холст, изменённые области."""
import copy
import gc
import os
import time

import numpy as np
import pytest

from dkpgraphics.core import tiles as T
from dkpgraphics.core.brush import BrushEngine, BrushParams, StrokePoint
from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.compositor import render
from dkpgraphics.core.document import Document
from dkpgraphics.core.tiles import TILE, TiledImage


@pytest.fixture
def cache(tmp_path):
    saved = (T.CACHE.budget, T.CACHE.spill_dir)
    yield T.CACHE
    T.CACHE.budget, T.CACHE.spill_dir = saved


def test_random_writes_match_dense_reference():
    rng = np.random.default_rng(7)
    w, h = 700, 530                                   # не кратно тайлу
    img, ref = TiledImage(w, h, 4), np.zeros((h, w, 4), np.float32)
    for _ in range(60):
        x, y = int(rng.integers(-100, w)), int(rng.integers(-100, h))
        bw, bh = int(rng.integers(1, 300)), int(rng.integers(1, 300))
        if rng.random() < 0.3:
            val = rng.random(4).astype(np.float32)
            img.fill_rect(x, y, bw, bh, val)
            ref[max(0, y):max(0, y + bh), max(0, x):max(0, x + bw)] = val
        else:
            block = rng.random((bh, bw, 4)).astype(np.float32)
            img.write(x, y, block)
            x0, y0 = max(0, x), max(0, y)
            x1, y1 = min(w, x + bw), min(h, y + bh)
            if x1 > x0 and y1 > y0:
                ref[y0:y1, x0:x1] = block[y0 - y:y1 - y, x0 - x:x1 - x]
    assert np.array_equal(img.to_dense(), ref)
    for _ in range(20):
        x, y = int(rng.integers(-50, w)), int(rng.integers(-50, h))
        rw, rh = int(rng.integers(1, 400)), int(rng.integers(1, 400))
        got = img.read(x, y, rw, rh)
        exp = np.zeros((rh, rw, 4), np.float32)
        x0, y0, x1, y1 = max(0, x), max(0, y), min(w, x + rw), min(h, y + rh)
        if x1 > x0 and y1 > y0:
            exp[y0 - y:y1 - y, x0 - x:x1 - x] = ref[y0:y1, x0:x1]
        assert np.array_equal(got, exp)


def test_snapshot_is_copy_on_write_and_shares_untouched_tiles():
    img = TiledImage(1024, 1024, 4)
    img.fill_rect(0, 0, 1024, 1024, (0.2, 0.3, 0.4, 1.0))
    img.write(10, 10, np.ones((20, 20, 4), np.float32))
    snap = copy.deepcopy(img)
    before = snap.to_dense().copy()
    assert snap.tile_identity() == img.tile_identity()          # копия делит все тайлы
    img.write(300, 300, np.zeros((5, 5, 4), np.float32) + 0.5)
    changed = {k for k in img.tile_identity() if img.tile_identity()[k] != snap.tile_identity().get(k)}
    assert changed == {(1, 1)}                                   # новый только изменённый тайл
    assert np.array_equal(snap.to_dense(), before)               # снимок не изменился


def test_owned_tile_is_modified_in_place_after_first_copy():
    img = TiledImage(512, 512, 4)
    img.write(0, 0, np.ones((4, 4, 4), np.float32))
    _ = img.snapshot()                                           # тайлы стали общими
    img.write(1, 1, np.full((2, 2, 4), 0.5, np.float32))
    first = img.tile_identity()[(0, 0)]
    img.write(2, 2, np.full((2, 2, 4), 0.25, np.float32))       # тот же «свой» тайл — без новой копии
    assert img.tile_identity()[(0, 0)] == first
    assert img.read(2, 2, 1, 1)[0, 0, 0] == pytest.approx(0.25)


def test_sparse_and_constant_tiles_use_no_pixel_memory():
    img = TiledImage.filled(20_000, 20_000, (1, 1, 1, 1))
    assert img.tile_count == 79 * 79 and img.nbytes_resident() == 0    # сплошная заливка — значения, не пиксели
    empty = TiledImage(20_000, 20_000, 4)
    empty.write(19_990, 19_990, np.ones((10, 10, 4), np.float32))
    assert empty.tile_count == 1 and empty.nbytes_resident() == TILE * TILE * 4 * 4
    empty.fill_rect(19_990, 19_990, 10, 10, (0, 0, 0, 0))
    assert empty.tile_count == 0                                        # прозрачный тайл не хранится


def test_spill_to_disk_respects_budget_and_restores_exactly(cache, tmp_path):
    spill = tmp_path / "spill"
    cache.configure(budget_bytes=4 * TILE * TILE * 4 * 4, spill_dir=str(spill))
    rng = np.random.default_rng(1)
    img = TiledImage(TILE * 6, TILE * 4, 4)
    ref = rng.random((TILE * 4, TILE * 6, 4)).astype(np.float32)
    img.write(0, 0, ref)
    assert cache.resident_bytes <= cache.budget + TILE * TILE * 16
    assert cache.spills > 0 and any(spill.iterdir())
    assert np.array_equal(img.to_dense(), ref)                         # выгруженные тайлы читаются точно
    cache._enforce()                                                    # часть тайлов снова на диске
    own = {t._path for t in img._tiles.values() if t._path}
    assert own and all(os.path.isfile(p) for p in own)
    del img
    gc.collect()
    # файлы выгрузки удалены вместе с тайлами (в общем кэше могут быть тайлы других живых документов)
    assert not [p for p in own if os.path.exists(p)]


def test_large_sparse_document_paint_viewport_and_undo_cost():
    """20 000 × 20 000: мазок затрагивает только свои тайлы; рендер области 2048² — без кадра целиком;
    история хранит изменённые тайлы, а не кадр."""
    doc = Document(20_000, 20_000)
    layer = doc.new_raster("Фон", fill=(1, 1, 1, 1))
    regions = []
    doc.region_listeners.append(regions.append)
    eng = EditEngine(doc)
    brush = BrushEngine(eng)
    before_ids = layer.pixels.tile_identity()
    t0 = time.perf_counter()
    brush.begin_stroke(layer.layer_id, BrushParams(size=30, color=(1, 0, 0, 1)), StrokePoint(10_100, 10_100, 1.0))
    brush.move(StrokePoint(10_300, 10_150, 1.0))
    brush.end_stroke()
    stroke_s = time.perf_counter() - t0
    after_ids = layer.pixels.tile_identity()
    changed = {k for k in after_ids if after_ids[k] != before_ids.get(k)}
    assert 1 <= len(changed) <= 4 and layer.pixels.nbytes_resident() <= 4 * TILE * TILE * 16
    assert regions and all(r is not None and r[2] <= 512 and r[3] <= 512 for r in regions)   # без «весь холст»
    t0 = time.perf_counter()
    view = render(doc, area=(9_200, 9_200, 2048, 2048))
    view_s = time.perf_counter() - t0
    assert view.shape == (2048, 2048, 4)
    assert view[10_125 - 9_200, 10_200 - 9_200, 0] > 0.9 and view[10_125 - 9_200, 10_200 - 9_200, 1] < 0.1
    assert np.allclose(view[5, 5], [1, 1, 1, 1])
    snap = eng.undo_stack[-1][0]._before["pixels"]
    shared = sum(1 for k, v in snap.tile_identity().items() if after_ids.get(k) == v)
    assert shared >= len(after_ids) - len(changed)              # история делит неизменённые тайлы
    assert eng.undo() and layer.pixels.tile_identity() == before_ids
    assert stroke_s < 5.0 and view_s < 10.0, (stroke_s, view_s)
