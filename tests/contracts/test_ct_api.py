# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 17 «API Versioning» (A1): CT-API-001…003."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from dkpreadeditor.core import api

ROOT = Path(__file__).resolve().parents[2]


def test_ct_api_001_version_table_matches_modules():
    versions = api.module_versions()
    assert versions == {k: v for k, v in api.CONTRACTS.items() if k in versions}
    assert set(api.CONTRACT_MODULES) | {"api"} == set(api.CONTRACTS)
    assert set(api.PUBLIC_API) == set(api.CONTRACTS)


@pytest.mark.parametrize("version,spec,ok", [
    ("1.1", ">=1.0,<2", True), ("2.0", ">=1.0,<2", False), ("1.0", ">=1.1", False), ("1.1", "1.0", True),
    ("1.1", "==1.1", True), ("1.1", "!=1.1", False), ("1.0", ">1.0", False), ("1.9", "<=1.10", True),
    ("10.0", ">=9", True), ("1", ">=1.0", True),
])
def test_ct_api_002_supports_compares_ranges(version, spec, ok):
    assert api.version_matches(version, spec) is ok
    info = api.ApiInfo({"x": version})
    assert info.supports("x", spec) is ok
    assert info.supports("missing", ">=0") is False


@pytest.mark.parametrize("bad", ["", "abc", ">=", "1.0.0", "=>1", "x>=1", ",,"])
def test_ct_api_002_invalid_specs_are_rejected(bad):
    with pytest.raises(ValueError):
        api.version_matches("1.0", bad)


def test_ct_api_003_signature_snapshot_matches():
    """Изменение публичной сигнатуры без новой версии ловится снимком."""
    snap = json.loads((ROOT / "tests" / "contracts" / "api_snapshot.json").read_text(encoding="utf-8"))
    now = api.signature_snapshot()
    sys.path.insert(0, str(ROOT))
    from tools.api_snapshot import diff
    changes = diff(snap, now)
    assert changes == [], ("сигнатуры контрактов изменились: повысьте версию в core/api.py, запишите изменение в "
                           "CONTRACT_COMPATIBILITY_LOG.md и выполните python tools/api_snapshot.py --write\n"
                           + "\n".join(changes))


def test_ct_api_003_changed_signature_without_version_is_refused():
    sys.path.insert(0, str(ROOT))
    from tools.api_snapshot import diff
    old = {"x": {"version": "1.0", "signatures": {"m:f": "(a)"}}}
    assert diff(old, {"x": {"version": "1.0", "signatures": {"m:f": "(a, b)"}}})[0].startswith("!")
    assert not diff(old, {"x": {"version": "1.1", "signatures": {"m:f": "(a, b)"}}})[0].startswith("!")


def test_snapshot_tool_reports_clean_tree():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "api_snapshot.py")], capture_output=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout.decode("utf-8", "replace")


def test_contract_error_codes_are_machine_readable():
    e = api.ContractError("permission_denied", "нет", {"x": 1})
    assert e.code == "permission_denied" and e.details == {"x": 1}
    with pytest.raises(ValueError):
        api.ContractError("whatever")
