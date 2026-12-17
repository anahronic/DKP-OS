# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""S-30 этап G (red-team): недоверенный проект .dkpas.

Детерминированные искажения manifest.json (байты, обрезка, подмена типов и значений в структуре, пути ресурсов) и
журнала: ``ProjectStore.open`` либо открывает проект, либо отказывает типизированной ``StoreError`` — без иных
исключений, без чтения файлов вне папки проекта и без зависаний."""
import json
import os
import random
import shutil
import time

import pytest

from dkpas.application.project_store import ProjectStore, StoreError

SEED = 20261214
JUNK = [None, -1, 0, 2 ** 63, 1e308, float("inf"), "", "x" * 5000, "../../outside.wav", "C:/Windows/win.ini",
        "/etc/passwd", [], {}, True, [[[[[[[]]]]]]], {"a": {"b": None}}, "assets/../manifest.json", "nul", "CON"]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    from dkpas_tests.test_as7_integration import _project_with_clip
    d = tmp_path_factory.mktemp("rt")
    bundle, _ = _project_with_clip(d)
    return d, bundle


def _paths(v, prefix=()):
    yield prefix
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _paths(x, prefix + (k,))
    elif isinstance(v, list):
        for i, x in enumerate(v[:10]):
            yield from _paths(x, prefix + (i,))


def _set(root, path, value):
    if not path:
        return value
    cur = root
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return root


def _try(bundle, failures, name):
    t0 = time.monotonic()
    try:
        ProjectStore.open(bundle)
    except StoreError:
        pass
    except Exception as e:                          # noqa: BLE001 — exactly what we look for
        failures.append(f"{name}: {type(e).__name__}: {str(e)[:160]}")
    if time.monotonic() - t0 > 5:
        failures.append(f"{name}: slow")


def test_manifest_mutations_fail_closed(base, tmp_path):
    d, bundle = base
    rnd = random.Random(SEED)
    manifest = open(os.path.join(bundle, "manifest.json"), "rb").read()
    doc = json.loads(manifest)
    paths = list(_paths(doc))
    failures = []
    work = str(tmp_path / "w.dkpas")
    for n in range(300):
        shutil.rmtree(work, ignore_errors=True)
        shutil.copytree(bundle, work)
        mode = n % 3
        if mode == 0:
            raw = bytearray(manifest)
            for _ in range(rnd.randint(1, 6)):
                raw[rnd.randrange(len(raw))] = rnd.randrange(256)
            data = bytes(raw)
        elif mode == 1:
            data = manifest[:rnd.randrange(len(manifest))]
        else:
            m = json.loads(json.dumps(doc))
            for _ in range(rnd.randint(1, 3)):
                try:
                    m = _set(m, rnd.choice(paths), rnd.choice(JUNK))
                except (KeyError, IndexError, TypeError):
                    pass
            try:
                data = json.dumps(m).encode()
            except ValueError:
                continue
        open(os.path.join(work, "manifest.json"), "wb").write(data)
        if rnd.random() < 0.3 and os.path.exists(os.path.join(work, "journal.jsonl")):
            os.remove(os.path.join(work, "journal.jsonl"))          # the manifest checksum has no journal entry
        _try(work, failures, f"case{n}")
    assert not failures, "\n".join(failures[:30])


def test_asset_path_attacks_never_reach_outside(base, tmp_path):
    d, bundle = base
    secret = tmp_path / "secret.wav"
    secret.write_bytes(b"RIFF secret")
    doc = json.loads(open(os.path.join(bundle, "manifest.json"), "rb").read())
    for rel in ("../secret.wav", str(secret), str(secret).replace("\\", "/"), "assets/../../secret.wav",
                "assets/x.wav:secret", "\\\\?\\" + str(secret)):
        work = str(tmp_path / "p.dkpas")
        shutil.rmtree(work, ignore_errors=True)
        shutil.copytree(bundle, work)
        m = json.loads(json.dumps(doc))
        m["session"]["assets"][0]["rel_path"] = rel
        open(os.path.join(work, "manifest.json"), "w", encoding="utf-8").write(json.dumps(m))
        os.remove(os.path.join(work, "journal.jsonl"))
        with pytest.raises(StoreError) as e:
            ProjectStore.open(work)
        assert e.value.code in ("unsafe_path", "invalid_project"), (rel, e.value.code)
