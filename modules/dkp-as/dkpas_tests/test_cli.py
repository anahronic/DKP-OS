# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI tests — exit codes and end-to-end commands."""
import os
import sys
import pytest

from dkpas.cli import main


def run(argv):
    return main(argv)


class TestCLI:
    def test_version(self, capsys):
        rc = run(["--version"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "DKP Audio Studio" in out

    def test_doctor(self, capsys):
        rc = run(["doctor", "--json"])
        out = capsys.readouterr().out
        assert rc == 0
        import json
        d = json.loads(out)
        assert "version" in d
        assert "native_rt_engine" in d

    def test_new_and_validate(self, tmp_path, capsys):
        p = str(tmp_path / "new.dkpas")
        rc = run(["new", "--name", "T", "--path", p, "--force"])
        assert rc == 0
        capsys.readouterr()  # clear non-JSON output from `new`
        rc = run(["validate", "--project", p, "--json"])
        out = capsys.readouterr().out
        import json
        d = json.loads(out)
        assert d["valid"]

    def test_render_empty(self, tmp_path, capsys):
        p = str(tmp_path / "e.dkpas")
        run(["new", "--name", "E", "--path", p, "--force"])
        capsys.readouterr()
        out = str(tmp_path / "out.wav")
        rc = run(["render", "--project", p, "--output", out, "--force", "--tail", "0.2"])
        assert rc == 0
        assert os.path.isfile(out)

    def test_analyze(self, tmp_path, capsys):
        # render then analyze
        p = str(tmp_path / "e.dkpas")
        run(["new", "--name", "E", "--path", p, "--force"])
        out = str(tmp_path / "out.wav")
        run(["render", "--project", p, "--output", out, "--force", "--tail", "0.2"])
        capsys.readouterr()
        rc = run(["analyze", "--input", out, "--json"])
        assert rc == 0
        d = capsys.readouterr().out
        import json
        info = json.loads(d)
        assert "integrated_lufs" in info

    def test_plugins_scan_empty(self, tmp_path, capsys):
        os.makedirs(str(tmp_path / "plugins"))
        rc = run(["plugins", "scan", "--path", str(tmp_path / "plugins")])
        assert rc == 0

    def test_validate_missing_returns_invalid(self, capsys):
        rc = run(["validate", "--project", "/nonexistent.dkpas"])
        assert rc == 2  # EXIT_INVALID_INPUT
