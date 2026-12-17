# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-27: the mutation fuzzer of the untrusted-input parsers (tools/fuzz_parsers.py, methodology 2 — audit R1-11)
runs every target briefly in every test run (the 30-minute runs per parser are the evidence,
docs/acceptance/evidence/fuzz_*.json): it builds its seed corpus, mutates, runs the parser and then the studio's use
of every accepted input, separates typed refusals from findings and finds nothing in a few seconds. The negative
controls prove that it can find something in either phase and in native code (a dying worker); the inputs it found
while the methodology was being corrected replay without a finding."""
import glob
import os
import sys
import tempfile
from pathlib import Path

import pytest

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGRESSIONS = os.path.join(MODULE, "fixtures", "fuzz_regressions")


@pytest.fixture(scope="module")
def fp():
    sys.path.insert(0, os.path.join(MODULE, "tools"))
    try:
        import fuzz_parsers
    finally:
        sys.path.pop(0)
    return fuzz_parsers


@pytest.mark.parametrize("target", ["smf", "project", "autosave", "audio", "marker", "note", "registry", "commands"])
def test_fuzzer_target_runs_and_finds_nothing_quickly(fp, target, tmp_path, monkeypatch):
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    s = fp.fuzz(target, 6.0 / 60, tmp_path, seed=7)
    assert s["methodology"] == 3 and s["iterations"] > 10, s
    assert s["accepted"] > 0 and s["used"] > 0, s           # inputs reach the studio's use, not only the parser
    assert s["n_findings"] == 0, s["findings"]
    assert (tmp_path / target / "summary.json").is_file()


class _Broken:
    """A target whose parser or use raises what is not its typed refusal."""
    refusals = (LookupError,)
    use_refusals = (ArithmeticError,)

    def __init__(self, phase):
        self.phase = phase

    def corpus(self, work):
        return [b"abc"]

    def parse(self, data, work):
        if self.phase == "parse":
            raise AttributeError("not a typed refusal")
        if self.phase == "refuse":
            raise KeyError("a typed refusal")
        return data

    def use(self, parsed, data, work):
        if self.phase == "use":
            raise TypeError("not a typed refusal of the use")
        if self.phase == "use-refuse":
            raise ZeroDivisionError("a typed refusal of the use")

    def close(self):
        pass


@pytest.mark.parametrize("phase,finds", [("parse", True), ("use", True), ("refuse", False), ("use-refuse", False),
                                         ("ok", False)])
def test_the_fuzzer_separates_findings_from_refusals_in_both_phases(fp, phase, finds):
    fp.TARGETS["broken"] = lambda: _Broken(phase)
    try:
        s = fp.fuzz("broken", 0.3 / 60, Path(tempfile.mkdtemp()))
        assert (s["n_findings"] > 0) == finds, s
        if finds:
            assert s["findings"][0]["phase"] == phase
        if phase == "ok":
            assert s["used"] == s["iterations"] > 0
    finally:
        del fp.TARGETS["broken"]


def test_a_worker_that_dies_in_native_code_is_a_finding(fp, tmp_path, monkeypatch):
    """The supervisor: a worker process that dies (as on a crash in native code) is reported with its last input."""
    real_run = fp.subprocess.run
    calls = []

    def dying_worker(argv, **kw):
        calls.append(argv)
        out = Path(argv[argv.index("--out") + 1]) / "smf"
        out.mkdir(parents=True, exist_ok=True)
        (out / "current.bin").write_bytes(b"the input that killed it")
        return real_run([sys.executable, "-c", "import os; os._exit(3221225477 & 0xFF)"], **kw)
    monkeypatch.setattr(fp.subprocess, "run", dying_worker)
    s = fp.supervise("smf", 0.12 / 60, tmp_path, seed=1)
    assert calls and s["n_findings"] >= 1, s
    f = s["findings"][0]
    assert f["phase"] == "native" and (tmp_path / "smf" / f["input"]).read_bytes() == b"the input that killed it"


@pytest.mark.parametrize("path", sorted(glob.glob(os.path.join(REGRESSIONS, "*", "*.bin"))),
                         ids=lambda p: os.path.relpath(p, REGRESSIONS))
def test_inputs_found_while_correcting_the_methodology_replay_cleanly(fp, path, tmp_path, monkeypatch):
    """Each was a finding of methodology 2 before its fix (deserializer type errors, values that broke the panel
    state, the compiler and the engine, a float file with NaN samples imported): now a typed refusal or a clean use."""
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    name = os.path.basename(os.path.dirname(path))
    target = fp.TARGETS[name]()
    work = tmp_path / "work"
    work.mkdir()
    data = open(path, "rb").read()
    try:
        target.corpus(work)
        phase = "parse"
        try:
            parsed = target.parse(data, work)
            phase = "use"
            target.use(parsed, data, work)
        except Exception as e:                       # noqa: BLE001 — classified as the fuzzer does
            allowed = target.refusals if phase == "parse" else target.use_refusals
            assert isinstance(e, allowed), f"{phase}: {type(e).__name__}: {e}"
    finally:
        target.close()


def test_the_regression_inputs_are_there():
    found = glob.glob(os.path.join(REGRESSIONS, "*", "*.bin"))
    assert {os.path.basename(os.path.dirname(p)) for p in found} >= {"project", "autosave", "audio"}, found


def test_structural_json_mutation_never_builds_a_cycle(fp, tmp_path):
    """A 30-minute run lost workers to "Circular reference detected": a shared empty list from the table of odd
    values ended up in a document twice and was later appended into. Each value is now a fresh copy."""
    import random
    data = (fp._seed_project(tmp_path) / "manifest.json").read_bytes()
    rnd = random.Random(3)
    for _ in range(3000):
        data = fp.json_mutate(data, rnd) if len(data) < 200_000 else fp.json_mutate(
            (tmp_path / "seed.dkpas" / "manifest.json").read_bytes(), rnd)
    assert [x for x in fp.WEIRD if isinstance(x, (list, dict)) and not x] == [[], {}]   # the table never changes


def test_seeds_are_the_same_on_every_run(fp, tmp_path):
    """A saved finding replays against the very project it was found with (asset files, ids, session id)."""
    import json
    a = fp._seed_project(tmp_path / "a")
    b = fp._seed_project(tmp_path / "b")
    assert sorted(p.name for p in (a / "assets" / "import").iterdir()) == \
        sorted(p.name for p in (b / "assets" / "import").iterdir())
    sa = json.loads((a / "manifest.json").read_bytes())["session"]
    sb = json.loads((b / "manifest.json").read_bytes())["session"]
    assert sa["id"] == sb["id"] and [x["id"] for x in sa["assets"]] == [x["id"] for x in sb["assets"]]


class _Wrapping:
    """Methodology 3 negative control: the use phase raises a typed refusal that wraps another exception."""
    refusals = (LookupError,)

    def __init__(self, inner):
        from dkpas.application.render_service import RenderError
        self.use_refusals = (RenderError,)
        self.inner = inner

    def corpus(self, work):
        return [b"abc"]

    def parse(self, data, work):
        return data

    def use(self, parsed, data, work):
        from dkpas.application.render_service import RenderError
        try:
            raise self.inner
        except BaseException as e:
            raise RenderError("failed", "export failed") from e

    def close(self):
        pass


@pytest.mark.parametrize("inner,finds", [(MemoryError("9 GiB"), True), (TypeError("None + 1"), True),
                                         (RecursionError("deep"), True), (OSError("disk full"), False)])
def test_a_typed_refusal_that_hides_a_defect_is_a_finding(fp, inner, finds):
    fp.TARGETS["wrapping"] = lambda: _Wrapping(inner)
    try:
        s = fp.fuzz("wrapping", 0.2 / 60, Path(tempfile.mkdtemp()))
        assert (s["n_findings"] > 0) == finds, s
    finally:
        del fp.TARGETS["wrapping"]


def test_the_watchdog_stops_a_hung_iteration(fp, monkeypatch):
    import threading
    import time
    exits = []
    monkeypatch.setattr(fp.os, "_exit", lambda code: exits.append(code))
    stop = threading.Event()
    t = threading.Thread(target=fp._watchdog, args=({"t0": time.monotonic() - fp.HANG_SECONDS - 1}, stop))
    t.start()
    time.sleep(1.5)
    stop.set()
    t.join(5)
    assert exits and exits[0] == fp.HUNG
