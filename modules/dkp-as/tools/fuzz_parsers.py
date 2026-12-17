# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mutation fuzzing of the parsers of untrusted input in DKP Audio Studio (DKP-DEV-011-R1; AT-27).

    python modules/dkp-as/tools/fuzz_parsers.py TARGET --minutes 30 --out DIR [--seed N]

Targets (each an entry point that receives bytes from a file a user opens or a process sends):
  smf       — Standard MIDI File parser (dkpas.midi.smf.parse_smf_bytes)
  project   — project bundle: manifest + journal (ProjectStore.open: schema, checksums, paths)
  autosave  — autosave file of a project (dkpas.application.autosave.read_autosave)
  audio     — audio import into a project (project_ops.import_audio: libsndfile + conversion)

A seed corpus is built from valid inputs; each iteration mutates a corpus entry (bit flips, byte changes,
insertions, deletions, truncation, splices with another entry, interesting integers, JSON value swaps) and runs the
target. A typed refusal (the target's documented error) is fine; any other exception is a finding, as is an input
that takes longer than 5 s. Findings are saved with their traceback (``DIR/<target>/crash-*``), the run summary in
``DIR/<target>/summary.json`` (iterations, distinct refusal kinds, findings). Exit code 1 if anything was found."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1]
if str(MODULE) not in sys.path:
    sys.path.insert(0, str(MODULE))

INTERESTING = [0, 1, 0x7F, 0x80, 0xFF, 0x7FFF, 0x8000, 0xFFFF, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF]


def mutate(data: bytes, other: bytes, rnd: random.Random) -> bytes:
    b = bytearray(data)
    for _ in range(rnd.choice((1, 1, 2, 3, 8))):
        op = rnd.randrange(8)
        if not b:
            b = bytearray(rnd.randbytes(rnd.randrange(1, 64)))
            continue
        i = rnd.randrange(len(b))
        if op == 0:
            b[i] ^= 1 << rnd.randrange(8)
        elif op == 1:
            b[i] = rnd.randrange(256)
        elif op == 2:
            b[i:i] = rnd.randbytes(rnd.randrange(1, 16))
        elif op == 3:
            del b[i:i + rnd.randrange(1, 32)]
        elif op == 4:
            del b[rnd.randrange(len(b)):]
        elif op == 5 and other:
            j = rnd.randrange(len(other))
            b[i:i + rnd.randrange(1, 64)] = other[j:j + rnd.randrange(1, 64)]
        elif op == 6:
            v = rnd.choice(INTERESTING)
            w = rnd.choice((1, 2, 4))
            b[i:i + w] = v.to_bytes(8, rnd.choice(("big", "little")))[:w]
        else:
            b[i:i + rnd.randrange(1, 8)] = bytes(b[i:i + rnd.randrange(1, 8)]) * rnd.randrange(2, 64)
    return bytes(b[: 1 << 20])


def json_mutate(data: bytes, rnd: random.Random) -> bytes:
    """Structure-aware: replace a random JSON value with an extreme or wrong-typed one."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except Exception:                               # noqa: BLE001
        return data
    weird = [None, -1, 0, 2 ** 63, -2 ** 63, 1e308, float("nan"), "", "../../x", "C:\\x", "a" * 5000, [], {},
             [1] * 1000, True, "manifest.json", "LOCK", "\u0000"]
    paths = []

    def walk(x, path):
        paths.append(path)
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, path + [k])
        elif isinstance(x, list):
            for i, v in enumerate(x[:20]):
                walk(v, path + [i])
    walk(doc, [])
    path = rnd.choice(paths[1:] or [[]])
    if not path:
        return data
    cur = doc
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = rnd.choice(weird)
    return json.dumps(doc, allow_nan=True).encode("utf-8")


# ------------------------------------------------------------------ targets
class Target:
    refusals: tuple = (ValueError,)

    def corpus(self, work: Path) -> list:
        raise NotImplementedError

    def run(self, data: bytes, work: Path) -> None:
        raise NotImplementedError


class SMF(Target):
    def __init__(self):
        from dkpas.midi.smf import MidiParseError
        self.refusals = (MidiParseError, ValueError)

    def corpus(self, work):
        from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
        out = []
        for n in (1, 5, 40):
            ev = []
            for i in range(n):
                ev += [MidiEvent(i * 120, "note_on", i % 16, 40 + i % 40, 90), MidiEvent(i * 120 + 60, "cc", 0, 7, i % 128),
                       MidiEvent(i * 120 + 90, "note_off", i % 16, 40 + i % 40, 0)]
            ev += [MidiEvent(0, "tempo", 0, 120000, 0, 0x51, "120.0"), MidiEvent(0, "track_name", 0, 0, 0, 3, "x"),
                   MidiEvent(10, "pitch", 0, 0, 64), MidiEvent(20, "pc", 0, 5, 0)]
            ev.sort(key=lambda e: e.tick)
            out.append(write_smf_bytes(StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=ev)])))
        return out

    def run(self, data, work):
        from dkpas.midi.smf import parse_smf_bytes, write_smf_bytes
        smf = parse_smf_bytes(data)
        write_smf_bytes(smf)                       # what was accepted must also be writable


class Project(Target):
    def __init__(self):
        from dkpas.application.project_store import StoreError
        self.refusals = (StoreError,)
        self.n = 0

    def _bundle(self, work):
        import numpy as np
        from dkpas.application import StudioController
        from dkpas.application import project_ops as ops
        import soundfile as sf
        b = work / "seed.dkpas"
        if not b.exists():
            c = StudioController()
            try:
                ops.new_project(c, str(b), "Fuzz seed")
                tid = ops.add_track(c, "audio")["track_id"]
                ops.add_track(c, "instrument")
                src = str(work / "s.wav")
                sf.write(src, np.zeros((4800, 2)), 48000)
                ops.import_audio(c, src, tid)
                ops.set_track(c, tid, gain_db=-3.0, pan=0.2)
                c.save_project()
            finally:
                c.shutdown()
        return b

    def corpus(self, work):
        b = self._bundle(work)
        return [(b / "manifest.json").read_bytes()]

    def mutate_extra(self, data, rnd):
        return json_mutate(data, rnd)

    def run(self, data, work):
        from dkpas.application.project_store import ProjectStore
        from dkpas.formats.project_io import JOURNAL_NAME, MANIFEST_NAME
        seed = self._bundle(work)
        self.n += 1
        t = work / f"t{self.n % 4}.dkpas"
        if t.exists():
            shutil.rmtree(t)
        shutil.copytree(seed, t)
        (t / MANIFEST_NAME).write_bytes(data)
        jp = t / JOURNAL_NAME
        if self.n % 2 and jp.exists():                 # half the time the journal matches the mutated manifest
            jp.write_text(json.dumps({"rev": 1, "sha256": hashlib.sha256(data).hexdigest(), "ts": "x"}) + "\n")
        ProjectStore.open(str(t))


class Autosave(Target):
    def corpus(self, work):
        from dkpas.application.autosave import autosave_path, write_autosave
        from dkpas.domain.model import Session, Track, TRACK_MASTER
        s = Session(id="f", name="F", tracks=[Track(id="master", name="M", kind=TRACK_MASTER)])
        root = work / "as.dkpas"
        root.mkdir(exist_ok=True)
        write_autosave(str(root), s, 0)
        return [Path(autosave_path(str(root))).read_bytes()]

    def mutate_extra(self, data, rnd):
        return json_mutate(data, rnd)

    def run(self, data, work):
        from dkpas.application.autosave import autosave_path, read_autosave
        root = work / "as.dkpas"
        Path(autosave_path(str(root))).write_bytes(data)
        r = read_autosave(str(root))                    # a damaged autosave is reported, never raised
        assert r is None or isinstance(r, dict)


class Audio(Target):
    def __init__(self):
        from dkpas.application.project_ops import OpsError
        self.refusals = (OpsError,)
        self.ctrl = None

    def corpus(self, work):
        import io
        import numpy as np
        import soundfile as sf
        out = []
        for fmt, sub in (("WAV", "PCM_16"), ("WAV", "PCM_24"), ("WAV", "FLOAT"), ("FLAC", "PCM_16"), ("AIFF", "PCM_24")):
            buf = io.BytesIO()
            t = np.arange(2400) / 44100.0
            sf.write(buf, np.stack([0.3 * np.sin(2 * np.pi * 440 * t)] * 2, axis=1), 44100, format=fmt, subtype=sub)
            out.append(buf.getvalue())
        return out

    def run(self, data, work):
        from dkpas.application import StudioController
        from dkpas.application import project_ops as ops
        if self.ctrl is None:
            self.ctrl = StudioController()
            ops.new_project(self.ctrl, str(work / "imp.dkpas"), "Import")
            self.tid = ops.add_track(self.ctrl, "audio")["track_id"]
        src = work / "in.bin"
        src.write_bytes(data)
        ops.import_audio(self.ctrl, str(src), self.tid)
        if len(self.ctrl.session.clips) > 50:            # keep the project small
            self.ctrl.undo()


TARGETS = {"smf": SMF, "project": Project, "autosave": Autosave, "audio": Audio}


def fuzz(name: str, minutes: float, out: Path, seed: int = 1) -> dict:
    target = TARGETS[name]()
    out = out / name
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"fuzz-{name}-"))
    os.environ.setdefault("DKP_MODULE_STATE", str(work / "state"))
    rnd = random.Random(seed)
    corpus = target.corpus(work)
    for i, c in enumerate(corpus):
        (out / f"seed-{i}").write_bytes(c)
    t_end = time.monotonic() + minutes * 60
    it, refusals, findings, slow = 0, {}, [], 0
    while time.monotonic() < t_end:
        base = rnd.choice(corpus)
        if hasattr(target, "mutate_extra") and rnd.random() < 0.5:
            data = target.mutate_extra(base, rnd)
        else:
            data = mutate(base, rnd.choice(corpus), rnd)
        t0 = time.monotonic()
        try:
            target.run(data, work)
            if len(corpus) < 64 and rnd.random() < 0.02:
                corpus.append(data)                     # accepted inputs widen the corpus
        except target.refusals as e:
            k = type(e).__name__ + ":" + str(getattr(e, "code", ""))
            refusals[k] = refusals.get(k, 0) + 1
        except Exception as e:                          # noqa: BLE001 — a finding
            h = hashlib.sha256(data).hexdigest()[:16]
            (out / f"crash-{h}.bin").write_bytes(data)
            (out / f"crash-{h}.txt").write_text(traceback.format_exc(), encoding="utf-8")
            findings.append({"input": f"crash-{h}.bin", "error": f"{type(e).__name__}: {e}"[:300]})
        dt = time.monotonic() - t0
        if dt > 5.0:
            h = hashlib.sha256(data).hexdigest()[:16]
            (out / f"slow-{h}.bin").write_bytes(data)
            findings.append({"input": f"slow-{h}.bin", "error": f"took {dt:.1f} s"})
            slow += 1
        it += 1
    shutil.rmtree(work, ignore_errors=True)
    summary = {"target": name, "minutes": minutes, "iterations": it, "refusals": refusals, "findings": findings[:50],
               "n_findings": len(findings), "corpus": len(corpus), "seed": seed}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return summary


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("target", choices=sorted(TARGETS))
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    s = fuzz(a.target, a.minutes, Path(a.out), a.seed)
    print(json.dumps({k: v for k, v in s.items() if k != "findings"}, ensure_ascii=False))
    for f in s["findings"][:10]:
        print("FINDING", f)
    return 1 if s["n_findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
