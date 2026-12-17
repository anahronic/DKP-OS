# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-27: the mutation fuzzer of the untrusted-input parsers (tools/fuzz_parsers.py) runs every target briefly in
every test run (the 30-minute runs per parser are the evidence, docs/acceptance/evidence/fuzz_*.json): it builds
its seed corpus, mutates, separates typed refusals from findings and finds nothing in a few seconds."""
import os
import sys

import pytest

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("target", ["smf", "project", "autosave", "audio"])
def test_fuzzer_target_runs_and_finds_nothing_quickly(target, tmp_path, monkeypatch):
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    sys.path.insert(0, os.path.join(MODULE, "tools"))
    try:
        import fuzz_parsers
    finally:
        sys.path.pop(0)
    s = fuzz_parsers.fuzz(target, 4.0 / 60, tmp_path, seed=7)
    assert s["iterations"] > 10, s
    assert s["n_findings"] == 0, s["findings"]
    assert (tmp_path / target / "summary.json").is_file()


def test_the_fuzzer_reports_a_finding():
    """Negative control: an exception that is not a typed refusal is a finding, not a pass."""
    sys.path.insert(0, os.path.join(MODULE, "tools"))
    try:
        import fuzz_parsers
    finally:
        sys.path.pop(0)

    class Broken(fuzz_parsers.Target):
        def corpus(self, work):
            return [b"abc"]

        def run(self, data, work):
            raise KeyError("not a typed refusal")
    fuzz_parsers.TARGETS["broken"] = Broken
    try:
        import tempfile
        from pathlib import Path
        s = fuzz_parsers.fuzz("broken", 0.5 / 60, Path(tempfile.mkdtemp()))
        assert s["n_findings"] > 0 and "KeyError" in s["findings"][0]["error"]
    finally:
        del fuzz_parsers.TARGETS["broken"]
