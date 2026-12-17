# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mutation fuzzing of the parsers of untrusted input in DKP Audio Studio and of what consumes their result
(DKP-DEV-011-R1; AT-27). Methodology 2 (audit R1-11).

    python modules/dkp-as/tools/fuzz_parsers.py TARGET --minutes 30 --out DIR [--seed N]

Targets (each an entry point that receives bytes from a file a user opens or a process sends):
  smf       — Standard MIDI File parser (dkpas.midi.smf.parse_smf_bytes)
  project   — project bundle: manifest + journal (ProjectStore.open: schema, checksums, paths)
  autosave  — autosave file of a project (dkpas.application.autosave.parse_autosave)
  audio     — audio import into a project (project_ops.import_audio: libsndfile + conversion)

Each iteration mutates a corpus entry (bit flips, byte changes, insertions, deletions, truncation, splices,
interesting integers; for JSON inputs also wrong-typed and extreme values) and runs two phases:

1. **parse** — the parser itself, never through a function that catches every exception (methodology 1 fuzzed
   ``read_autosave``, which turned every exception into "damaged", and counted ``StoreError`` from a catch-all as a
   refusal: those targets could not find anything). Only the parser's documented, explicitly raised refusals count
   as refusals (``refusals`` of the target).
2. **use** — an accepted input goes on to what consumes it in the studio: the project is opened by the controller
   and its state built, the autosave is offered and restored, the MIDI file plays as a clip, the audio is a clip;
   then the native graph is compiled, one beat is rendered (the reference engine) and the project is saved and read
   back. Only the studio's typed errors (``use_refusals``) count as refusals there.

Any other exception is a finding, as is an iteration that takes longer than 5 s. Native code runs in the fuzzing
process: by default (``main``) the loop runs in a worker process under a supervisor; the input of every iteration is
written to ``current.bin`` first, and when the worker dies (a native crash) the supervisor records that input as a
finding and starts a new worker. Findings are saved with their traceback (``DIR/<target>/crash-*``), the summary in
``DIR/<target>/summary.json`` (iterations, inputs accepted by the parser, inputs that passed every use, refusals by
phase and kind, findings). Exit code 1 if anything was found."""
from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1]
if str(MODULE) not in sys.path:
    sys.path.insert(0, str(MODULE))

METHODOLOGY = 2
FOUND = 10                     # exit code of a worker that finished with findings (1 is an uncaught exception)
SLOW_SECONDS = 5.0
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


WEIRD = [None, -1, 0, 1, 2 ** 31, 2 ** 63, -2 ** 63, 1e308, -1e308, 1e-308, float("nan"), float("inf"), "", "../../x",
         "C:/x", "a" * 5000, [], {}, [1] * 1000, True, False, "manifest.json", "LOCK", "\u0000", 0.5, -0.5]


def json_mutate(data: bytes, rnd: random.Random) -> bytes:
    """Structure-aware: replace a random JSON value with an extreme or wrong-typed one, or duplicate / drop a list
    element (several times in one input, so that combinations of odd values reach the consumers)."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except Exception:                               # noqa: BLE001 — not JSON: nothing to mutate structurally
        return data
    for _ in range(rnd.choice((1, 1, 2, 4))):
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
            break
        cur = doc
        for k in path[:-1]:
            cur = cur[k]
        op = rnd.random()
        if isinstance(cur, list) and op < 0.15 and cur:
            cur.append(json.loads(json.dumps(cur[path[-1]])))          # a duplicate (same ids twice)
        elif isinstance(cur, list) and op < 0.25:
            del cur[path[-1]]
        elif isinstance(cur, dict) and op < 0.35:
            del cur[path[-1]]                                       # a missing field
        else:
            cur[path[-1]] = copy.deepcopy(rnd.choice(WEIRD))     # never the shared constant (a cycle later)
    return json.dumps(doc, allow_nan=True).encode("utf-8")


# ------------------------------------------------------------------ the studio's use of an accepted input
def _use_refusals():
    from dkpas.application.project_ops import OpsError
    from dkpas.application.project_store import StoreError
    from dkpas.application.render_plan import EmptyProjectError, RenderRangeError
    from dkpas.application.render_service import RenderError
    from dkpas.application.session_compiler import CompileError
    from dkpas.application.studio_controller import ControllerError
    from dkpas.plugins.host import PluginError
    return (OpsError, StoreError, EmptyProjectError, RenderRangeError, RenderError, CompileError, ControllerError,
            PluginError)


def use_session(ctrl, work: Path, save_as: bool = True) -> None:
    """What the studio does with an opened session: state for the panel, the native graph, one rendered beat, Save
    As and reading the saved copy back. Typed refusals are raised as they are; anything else is a finding."""
    from dkpas.application import project_ops as ops
    from dkpas.application.project_store import ProjectStore
    from dkpas.application.render_service import render
    from dkpas.domain.model import RenderSpec
    ops.state(ctrl)
    snap, loader = ctrl.snapshot()
    try:
        from dkpas.native_bridge import is_available
        native = is_available()
    except Exception:                               # noqa: BLE001 — not built: the graph is not compiled
        native = False
    if native:
        from dkpas.application.session_compiler import compile_session
        compile_session(snap, loader, block_size=256).destroy()
    ppq = int(snap.tempo_map.ppq)
    dest = str(work / "beat.wav")
    # the export of the studio: the native engine (the Python reference engine only where it is not built)
    render(snap, loader, dest, RenderSpec(sample_rate=48000, channels=2, bit_depth=24, end_tick=ppq, tail_seconds=0.0,
                                          include_automatic_tail=False), engine="native" if native else "oracle")
    if save_as:
        out = work / "saved.dkpas"
        if out.exists():
            shutil.rmtree(out)
        ctrl.save_project_as(str(out))
        ProjectStore.open(str(out))                 # what the studio wrote, it reads back


# ------------------------------------------------------------------ targets
class Target:
    refusals: tuple = (ValueError,)

    def corpus(self, work: Path) -> list:
        raise NotImplementedError

    def parse(self, data: bytes, work: Path):
        raise NotImplementedError

    def use(self, parsed, data: bytes, work: Path) -> None:
        """The studio's use of an accepted input (default: none)."""

    def close(self) -> None:
        pass


@contextlib.contextmanager
def _deterministic_ids(seed: int = 20261217):
    """Seeds are built with the same ids on every run, so a saved finding replays against the very project it was
    found with (ids are random UUIDs in the studio)."""
    import uuid
    rng = random.Random(seed)
    real = uuid.uuid4
    uuid.uuid4 = lambda: uuid.UUID(int=rng.getrandbits(128), version=4)
    try:
        yield
    finally:
        uuid.uuid4 = real


def _seed_project(work: Path) -> Path:
    b = work / "seed.dkpas"
    if not b.exists():
        with _deterministic_ids():
            _build_seed(b, work)
    return b


def _build_seed(b: Path, work: Path) -> None:
    import numpy as np
    import soundfile as sf
    from dkpas.application import StudioController
    from dkpas.application import project_ops as ops
    c = StudioController()
    try:
        ops.new_project(c, str(b), "Fuzz seed")
        tid = ops.add_track(c, "audio")["track_id"]
        inst = ops.add_track(c, "instrument")["track_id"]
        ops.add_track(c, "aux")
        src = str(work / "s.wav")
        t = np.arange(4800) / 48000.0
        sf.write(src, np.stack([0.2 * np.sin(2 * np.pi * 440 * t)] * 2, axis=1), 48000)
        ops.import_audio(c, src, tid)
        ops.set_track(c, tid, gain_db=-3.0, pan=0.2)
        ops.set_midi_clip(c, inst, [[0, 240, 60, 100], [480, 240, 64, 90]], 960)
        c.save_project()
    finally:
        c.shutdown()


class SMF(Target):
    def __init__(self):
        from dkpas.midi.smf import MidiParseError
        self.refusals = (MidiParseError, ValueError)        # the parser's own explicit checks raise these two
        self.use_refusals = _use_refusals()
        self.ctrl = None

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

    def parse(self, data, work):
        from dkpas.midi.smf import parse_smf_bytes
        return parse_smf_bytes(data)

    def use(self, smf, data, work):
        from dkpas.application import StudioController
        from dkpas.application import project_ops as ops
        from dkpas.midi.smf import parse_smf_bytes, write_smf_bytes
        parse_smf_bytes(write_smf_bytes(smf))           # what was accepted is writable, and that reads back
        if self.ctrl is None:
            self.ctrl = StudioController()
            ops.new_project(self.ctrl, str(work / "midi.dkpas"), "MIDI")
            inst = ops.add_track(self.ctrl, "instrument")["track_id"]
            self.clip = ops.set_midi_clip(self.ctrl, inst, [[0, 240, 60, 100]], 960)["clip_id"]
        clip = next(c for c in self.ctrl.session.clips if c.id == self.clip)
        asset = next(a for a in self.ctrl.session.assets if a.id == clip.midi_asset_id)
        asset._smf_bytes = data                         # the file plays as the clip's notes
        asset.sha256, asset.size_bytes = hashlib.sha256(data).hexdigest(), len(data)
        ops.get_midi_clip(self.ctrl, self.clip)
        use_session(self.ctrl, work, save_as=False)

    def close(self):
        if self.ctrl is not None:
            self.ctrl.shutdown()


class Project(Target):
    def __init__(self):
        from dkpas.application.project_store import StoreError
        self.refusals = (StoreError,)                   # ProjectStore.open: only the parser's documented refusals
        self.use_refusals = _use_refusals()
        self.n = 0
        self.ctrl = None

    def corpus(self, work):
        return [(_seed_project(work) / "manifest.json").read_bytes()]

    def mutate_extra(self, data, rnd):
        return json_mutate(data, rnd)

    def parse(self, data, work):
        from dkpas.application.project_store import ProjectStore
        from dkpas.formats.project_io import JOURNAL_NAME, MANIFEST_NAME
        seed = _seed_project(work)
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
        return t

    def use(self, t, data, work):
        from dkpas.application import StudioController
        if self.ctrl is None:
            self.ctrl = StudioController()
        self.ctrl.open_project(str(t))
        use_session(self.ctrl, work)

    def close(self):
        if self.ctrl is not None:
            self.ctrl.shutdown()


class Autosave(Target):
    def __init__(self):
        from dkpas.application.autosave import AutosaveError
        self.refusals = (AutosaveError,)
        self.use_refusals = _use_refusals()
        self.ctrl = None

    def corpus(self, work):
        from dkpas.application import StudioController
        from dkpas.application import project_ops as ops
        from dkpas.application.autosave import autosave_path
        seed = _seed_project(work)
        root = work / "as.dkpas"
        if not root.exists():
            shutil.copytree(seed, root)
        c = StudioController()
        try:
            c.open_project(str(root))
            tid = next(t.id for t in c.session.tracks if t.kind == "audio")
            with _deterministic_ids(7):
                ops.set_track(c, tid, name="unsaved edit", gain_db=-6.0)
                inst = next(t.id for t in c.session.tracks if t.kind == "instrument")
                ops.set_midi_clip(c, inst, [[0, 120, 67, 80]], 960)        # an in-memory asset in the autosave
            c.autosave_now()
            data = Path(autosave_path(str(root))).read_bytes()
        finally:
            c.shutdown()
        os.remove(autosave_path(str(root)))
        return [data]

    def mutate_extra(self, data, rnd):
        return json_mutate(data, rnd)

    def parse(self, data, work):
        from dkpas.application.autosave import parse_autosave
        return parse_autosave(data)

    def use(self, parsed, data, work):
        from dkpas.application import StudioController
        from dkpas.application.autosave import autosave_path
        root = work / "as.dkpas"
        Path(autosave_path(str(root))).parent.mkdir(parents=True, exist_ok=True)
        Path(autosave_path(str(root))).write_bytes(data)
        if self.ctrl is None:
            self.ctrl = StudioController()
        r = self.ctrl.open_project(str(root))
        auto = (r.get("recovery") or {}).get("autosave")
        if auto and not auto.get("damaged"):
            self.ctrl.restore_autosave()                # the user accepts the offered autosave
            use_session(self.ctrl, work)
        self.ctrl.discard_autosave()

    def close(self):
        if self.ctrl is not None:
            self.ctrl.shutdown()


class Audio(Target):
    def __init__(self):
        from dkpas.application.project_ops import OpsError
        self.refusals = (OpsError,)
        self.use_refusals = _use_refusals()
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

    def parse(self, data, work):
        from dkpas.application import StudioController
        from dkpas.application import project_ops as ops
        if self.ctrl is None:
            self.ctrl = StudioController()
            ops.new_project(self.ctrl, str(work / "imp.dkpas"), "Import")
            self.tid = ops.add_track(self.ctrl, "audio")["track_id"]
        src = work / "in.bin"
        src.write_bytes(data)
        return ops.import_audio(self.ctrl, str(src), self.tid)

    def use(self, parsed, data, work):
        try:
            use_session(self.ctrl, work, save_as=False)
        finally:
            self.ctrl.undo()                            # keep the project small

    def close(self):
        if self.ctrl is not None:
            self.ctrl.shutdown()


TARGETS = {"smf": SMF, "project": Project, "autosave": Autosave, "audio": Audio}


def _record(out: Path, kind: str, data: bytes, text: str) -> str:
    h = hashlib.sha256(data).hexdigest()[:16]
    (out / f"{kind}-{h}.bin").write_bytes(data)
    (out / f"{kind}-{h}.txt").write_text(text, encoding="utf-8")
    return f"{kind}-{h}.bin"


def fuzz(name: str, minutes: float, out: Path, seed: int = 1, checkpoint: Path | None = None) -> dict:
    """The fuzzing loop in this process (``main`` runs it in a supervised worker)."""
    target = TARGETS[name]()
    out = out / name
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"fuzz-{name}-"))
    os.environ.setdefault("DKP_MODULE_STATE", str(work / "state"))
    rnd = random.Random(seed)
    corpus = target.corpus(work)
    for i, c in enumerate(corpus):
        (out / f"seed-{i}").write_bytes(c)
    # warm-up, not counted: the first use imports the export path (scipy and others, seconds in a cold process);
    # the 5-second rule measures inputs, not imports (the seeds are mutated and classified in the loop as usual)
    try:
        target.use(target.parse(corpus[0], work), corpus[0], work)
    except Exception:                               # noqa: BLE001 — only the imports matter here
        pass
    t_end = time.monotonic() + minutes * 60
    st = {"iterations": 0, "accepted": 0, "used": 0, "refusals": {}, "findings": [], "n_findings": 0}
    last_cp = time.monotonic()
    current = out / "current.bin"
    try:
        while time.monotonic() < t_end:
            base = rnd.choice(corpus)
            if hasattr(target, "mutate_extra") and rnd.random() < 0.5:
                data = target.mutate_extra(base, rnd)
            else:
                data = mutate(base, rnd.choice(corpus), rnd)
            current.write_bytes(data)                   # the breadcrumb a supervisor reads after a native crash
            t0 = time.monotonic()
            phase = "parse"
            try:
                parsed = target.parse(data, work)
                st["accepted"] += 1
                phase = "use"
                target.use(parsed, data, work)
                st["used"] += 1
                if len(corpus) < 64 and rnd.random() < 0.05:
                    corpus.append(data)                 # accepted inputs widen the corpus
            except Exception as e:                      # noqa: BLE001 — classified below: refusal or finding
                allowed = target.refusals if phase == "parse" else getattr(target, "use_refusals", ())
                if isinstance(e, allowed):
                    k = f"{phase}:{type(e).__name__}:{getattr(e, 'code', '')}"
                    st["refusals"][k] = st["refusals"].get(k, 0) + 1
                else:
                    f = _record(out, "crash", data, f"phase: {phase}\n" + traceback.format_exc())
                    st["findings"].append({"input": f, "phase": phase, "error": f"{type(e).__name__}: {e}"[:300]})
            dt = time.monotonic() - t0
            if dt > SLOW_SECONDS:
                f = _record(out, "slow", data, f"phase: {phase}\ntook {dt:.1f} s")
                st["findings"].append({"input": f, "phase": phase, "error": f"took {dt:.1f} s"})
            st["iterations"] += 1
            if checkpoint is not None and time.monotonic() - last_cp > 5.0:
                checkpoint.write_text(json.dumps(st), encoding="utf-8")
                last_cp = time.monotonic()
    finally:
        target.close()
        shutil.rmtree(work, ignore_errors=True)
        try:
            current.unlink()
        except OSError:
            pass
    st["n_findings"] = len(st["findings"])
    st["findings"] = st["findings"][:50]
    if checkpoint is not None:
        checkpoint.write_text(json.dumps(st), encoding="utf-8")
    summary = {"target": name, "methodology": METHODOLOGY, "minutes": minutes, "seed": seed, "corpus": len(corpus),
               **st}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return summary


def supervise(name: str, minutes: float, out: Path, seed: int = 1) -> dict:
    """Run ``fuzz`` in worker processes; a worker that dies (native crash) is a finding with its last input."""
    t_end = time.monotonic() + minutes * 60
    total = {"iterations": 0, "accepted": 0, "used": 0, "refusals": {}, "findings": [], "n_findings": 0}
    (out / name).mkdir(parents=True, exist_ok=True)
    workers = 0
    while True:
        left = (t_end - time.monotonic()) / 60
        if workers and left <= 0.02:
            break
        cp = out / name / f"worker-{workers}.json"
        r = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), name, "--worker", "--minutes",
                            f"{max(left, 0.005):.4f}", "--out", str(out), "--seed", str(seed + workers),
                            "--checkpoint", str(cp)], capture_output=True, text=True, errors="replace")
        workers += 1
        st = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else {}
        for k in ("iterations", "accepted", "used"):
            total[k] += int(st.get(k, 0))
        for k, v in st.get("refusals", {}).items():
            total["refusals"][k] = total["refusals"].get(k, 0) + v
        total["findings"] += st.get("findings", [])
        cur = out / name / "current.bin"
        if r.returncode not in (0, FOUND):
            data = cur.read_bytes() if cur.exists() else b""
            f = _record(out / name, "process", data, f"worker exit code {r.returncode}\n{r.stderr[-4000:]}")
            total["findings"].append({"input": f, "phase": "native", "error": f"worker died, exit code {r.returncode}"})
            try:
                cur.unlink()
            except OSError:
                pass
        cp.unlink(missing_ok=True)
    total["n_findings"] = len(total["findings"])
    summary = {"target": name, "methodology": METHODOLOGY, "minutes": minutes, "seed": seed, "workers": workers,
               **{k: total[k] for k in ("iterations", "accepted", "used", "refusals", "n_findings")},
               "findings": total["findings"][:50]}
    (out / name / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n",
                                             encoding="utf-8")
    return summary


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("target", choices=sorted(TARGETS))
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--checkpoint", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.worker:
        s = fuzz(a.target, a.minutes, Path(a.out), a.seed, Path(a.checkpoint) if a.checkpoint else None)
        return FOUND if s["n_findings"] else 0     # any other exit code: the worker itself failed (a finding)
    s = supervise(a.target, a.minutes, Path(a.out), a.seed)
    print(json.dumps({k: v for k, v in s.items() if k != "findings"}, ensure_ascii=False))
    for f in s["findings"][:10]:
        print("FINDING", f)
    return 1 if s["n_findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
