# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""GS-07 (S-28) / S-30 C7: фаззинг строгого разбора проекта .dkpg v4.

Проект версии 4 разбирается в процессе DKP OS (без песочницы, D-095), поэтому любой испорченный файл
обязан завершаться только типизированным отказом (``UnsafeInput`` или ``ProjectCorruptionError``), а не
произвольным исключением, зависанием или выделением памяти по заголовку. Мутации детерминированы (seed):
перестановка байтов архива, обрезка, мутации структуры manifest.json и содержимого тайлов NPY."""
import io
import json
import random
import time
import zipfile

import numpy as np
import pytest

from dkpgraphics.core.commands import EditEngine
from dkpgraphics.core.document import Document
from dkpgraphics.io.limits import UnsafeInput
from dkpgraphics.io.native import ProjectCorruptionError, load_document, write_project

ALLOWED = (UnsafeInput, ProjectCorruptionError)
SEED = 20261214


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    d = tmp_path_factory.mktemp("fuzz")
    doc = Document(300, 200, name="Fuzz")
    bg = doc.new_raster("Фон")
    noise = np.random.default_rng(SEED).random((200, 300, 4), dtype=np.float32)
    noise[..., 3] = 1.0
    bg.pixels = noise                                   # несплошные тайлы — записи tiles/*.npy
    top = doc.new_raster("Верх")
    eng = EditEngine(doc)
    eng.fill_selection(top.layer_id, (1, 0, 0))
    eng.set_layer_attr(top.layer_id, opacity=0.5, blend="multiply")
    p = d / "base.dkpg"
    write_project(doc, str(p), recovery_info={"reason": "fuzz"}, engine=eng)
    load_document(str(p), with_history=True)            # исходный файл корректен
    return d, p.read_bytes()


def _entries(raw: bytes):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return [(i.filename, z.read(i.filename)) for i in z.infolist()]


def _rezip(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:          # без сжатия: быстро, мутации видны разбору
        for name, data in entries:
            z.writestr(name, data)
    return buf.getvalue()


_JUNK = [None, -1, 0, 2 ** 63, -2 ** 63, 1e308, float("inf"), float("nan"), "", "x" * 5000, "../../etc/passwd",
         "C:/Windows/win.ini", [], {}, True, [[[[[[[[[[[]]]]]]]]]]], {"a": {"b": {"c": None}}}, "R-000000000000",
         100_000, 1 << 20, -0.0, ["tiles/" + "0" * 64]]


def _paths(v, prefix=()):
    yield prefix
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _paths(x, prefix + (k,))
    elif isinstance(v, list):
        for i, x in enumerate(v[:20]):
            yield from _paths(x, prefix + (i,))


def _set(root, path, value):
    if not path:
        return value
    cur = root
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return root


def _check(tmp, name, raw, failures):
    p = tmp / name
    p.write_bytes(raw)
    t0 = time.monotonic()
    try:
        load_document(str(p), with_history=True)
    except ALLOWED:
        pass
    except Exception as e:                               # noqa: BLE001 — именно это и ищем
        failures.append(f"{name}: {type(e).__name__}: {str(e)[:160]}")
    dt = time.monotonic() - t0
    if dt > 5.0:
        failures.append(f"{name}: разбор {dt:.1f} с")
    p.unlink()


def test_byte_flips_and_truncation_fail_closed(base):
    tmp, raw = base
    rnd = random.Random(SEED)
    failures = []
    for n in range(200):
        b = bytearray(raw)
        for _ in range(rnd.randint(1, 8)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        _check(tmp, f"flip{n}.dkpg", bytes(b), failures)
    for n in range(40):
        _check(tmp, f"cut{n}.dkpg", raw[: rnd.randrange(len(raw))], failures)
    assert not failures, "\n".join(failures)


def test_manifest_mutations_fail_closed(base):
    tmp, raw = base
    rnd = random.Random(SEED + 1)
    entries = _entries(raw)
    man = json.loads(dict(entries)["manifest.json"])
    paths = list(_paths(man))
    failures = []
    for n in range(400):
        m = json.loads(json.dumps(man))
        for _ in range(rnd.randint(1, 3)):
            path = rnd.choice(paths)
            try:
                m = _set(m, path, rnd.choice(_JUNK))
            except (KeyError, IndexError, TypeError):
                continue
        try:
            text = json.dumps(m, ensure_ascii=False)
        except ValueError:
            continue
        out = [(k, text.encode() if k == "manifest.json" else v) for k, v in entries]
        _check(tmp, f"man{n}.dkpg", _rezip(out), failures)
    assert not failures, "\n".join(failures)


def test_tile_payload_mutations_fail_closed(base):
    tmp, raw = base
    rnd = random.Random(SEED + 2)
    entries = _entries(raw)
    tiles = [i for i, (k, _v) in enumerate(entries) if k.startswith("tiles/")]
    assert tiles
    failures = []
    for n in range(200):
        out = list(entries)
        i = rnd.choice(tiles)
        k, v = out[i]
        b = bytearray(v)
        mode = n % 4
        if mode == 0:                                     # заголовок NPY
            for _ in range(rnd.randint(1, 6)):
                b[rnd.randrange(min(len(b), 128))] = rnd.randrange(32, 127)
        elif mode == 1:                                   # данные (адрес тайла перестаёт совпадать)
            b[rnd.randrange(len(b))] ^= 0xFF
        elif mode == 2:                                   # обрезка
            b = b[: rnd.randrange(len(b))]
        else:                                             # чужой массив с объектами Python
            buf = io.BytesIO()
            np.save(buf, np.array([object()] * 4, dtype=object), allow_pickle=True)
            b = bytearray(buf.getvalue())
        out[i] = (k, bytes(b))
        _check(tmp, f"tile{n}.dkpg", _rezip(out), failures)
    assert not failures, "\n".join(failures)


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_entry_level_mutations_fail_closed(base):
    tmp, raw = base
    entries = _entries(raw)
    failures = []
    names = [k for k, _v in entries]
    for n, k in enumerate(names):                        # каждой записи по очереди нет
        _check(tmp, f"drop{n}.dkpg", _rezip([(a, b) for a, b in entries if a != k]), failures)
    extra = [("../evil.txt", b"x"), ("tiles/../../x.npy", b"x"), ("/abs.npy", b"x"), ("C:/x.npy", b"x"),
             ("manifest.json", b"{}"), ("recovery/history.pkl", b"\x80\x04K\x01.")]
    for n, e in enumerate(extra):
        _check(tmp, f"extra{n}.dkpg", _rezip(entries + [e]), failures)
    assert not failures, "\n".join(failures)
