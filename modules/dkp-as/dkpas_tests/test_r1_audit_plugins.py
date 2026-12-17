# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit R1-4 / R1-5: which plugin binary may run. A project never decides it — inside the DKP OS sandbox only a
scanned registry entry runs, inside a plugin folder DKP OS granted (permission plugins.read), not in quarantine and
with the SHA-256 recorded by the scan; outside the sandbox only such an entry or the very file the user trusted."""
import os
import shutil
import sys

import pytest

from dkpas.application.plugin_service import ClonePlugins, LivePlugins, inside, resolve
from dkpas.domain.model import DeviceState
from dkpas.plugins.host import PluginError, PluginRegistry, file_sha256

UID = "clap:org.example.gain"


def _plugin(folder, name="gain.clap", body=b"\x7fELF fake plugin body"):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(str(folder), name)
    with open(p, "wb") as f:
        f.write(body)
    return p


def _registry(tmp_path, path, uid=UID, sha=None):
    reg = PluginRegistry(str(tmp_path / "state" / "plugins.json"))
    fmt, _, pid = uid.partition(":")
    reg.data["plugins"][uid] = {"id": pid, "format": fmt, "name": "Gain", "path": path,
                                "sha256": file_sha256(path) if sha is None else sha}
    return reg


def _dev(path=None, uid=UID):
    return DeviceState(id="d1", device_type="clap", name="Gain", plugin_id=uid, plugin_path=path)


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    """The module's view inside DKP OS: DKP_MODULE_ID set, one granted plugin folder."""
    granted = tmp_path / "granted"
    granted.mkdir()
    monkeypatch.setenv("DKP_MODULE_ID", "dkp-as")
    monkeypatch.setenv("DKPAS_PLUGIN_DIRS", str(granted))
    return granted


def test_a_plugin_shipped_inside_a_project_never_runs_in_the_sandbox(sandbox, tmp_path):
    bundle = tmp_path / "studio" / "Evil.dkpas" / "assets"
    evil = _plugin(bundle, "x.clap")
    with pytest.raises(PluginError) as e:
        resolve(_dev(evil), None)
    assert e.value.code == "missing"
    with pytest.raises(PluginError) as e:                            # an empty registry: the same
        resolve(_dev(evil), PluginRegistry(str(tmp_path / "r.json")))
    assert e.value.code == "missing"


def test_the_plugin_path_of_a_project_does_not_redirect_a_scanned_plugin(sandbox, tmp_path):
    good = _plugin(sandbox, "gain.clap")
    evil = _plugin(tmp_path / "studio" / "Evil.dkpas" / "assets", "x.clap", b"other code")
    reg = _registry(tmp_path, good)
    assert resolve(_dev(evil), reg)[1] == good


def test_a_registry_entry_outside_the_granted_folders_is_refused(sandbox, tmp_path, monkeypatch):
    outside = _plugin(tmp_path / "elsewhere", "gain.clap")
    reg = _registry(tmp_path, outside)
    with pytest.raises(PluginError) as e:
        resolve(_dev(), reg)
    assert e.value.code == "permission_denied"
    monkeypatch.delenv("DKPAS_PLUGIN_DIRS")                         # plugins.read revoked (R1-5)
    inner = _plugin(sandbox, "gain.clap")
    with pytest.raises(PluginError) as e:
        resolve(_dev(), _registry(tmp_path, inner))
    assert e.value.code == "permission_denied"


def test_a_changed_or_quarantined_plugin_is_refused(sandbox, tmp_path):
    p = _plugin(sandbox, "gain.clap")
    reg = _registry(tmp_path, p)
    assert resolve(_dev(), reg) == ("clap", p, "org.example.gain")
    with open(p, "ab") as f:
        f.write(b" replaced")
    with pytest.raises(PluginError) as e:
        resolve(_dev(), reg)
    assert e.value.code == "changed"
    reg.data["plugins"][UID]["sha256"] = file_sha256(p)               # rescanned: runs again
    assert resolve(_dev(), reg)[1] == p
    reg.data["quarantine"][p] = {"error": "crashed while being scanned", "sha256": ""}
    with pytest.raises(PluginError) as e:
        resolve(_dev(), reg)
    assert e.value.code == "quarantined"
    with pytest.raises(PluginError) as e:
        resolve(_dev(), _registry(tmp_path, p, sha=""))
    assert e.value.code == "changed"


def test_a_vst3_bundle_is_verified_file_by_file(sandbox, tmp_path):
    b = sandbox / "Gain.vst3"
    binary = _plugin(b / "Contents" / "x86_64-win", "Gain.vst3")
    reg = _registry(tmp_path, str(b), uid="vst3:ABCDEF")
    assert resolve(_dev(uid="vst3:ABCDEF"), reg)[1] == str(b)
    with open(binary, "ab") as f:
        f.write(b"!")
    with pytest.raises(PluginError) as e:
        resolve(_dev(uid="vst3:ABCDEF"), reg)
    assert e.value.code == "changed"


@pytest.mark.skipif(sys.platform == "win32", reason="PLATFORM: symbolic links need developer rights on Windows")
def test_a_symbolic_link_in_a_granted_folder_does_not_lead_out(sandbox, tmp_path):
    outside = _plugin(tmp_path / "elsewhere", "gain.clap")
    link = sandbox / "gain.clap"
    os.symlink(outside, link)
    with pytest.raises(PluginError) as e:
        resolve(_dev(), _registry(tmp_path, str(link)))
    assert e.value.code == "permission_denied"


@pytest.mark.skipif(sys.platform != "win32", reason="PLATFORM: directory junctions are a Windows feature")
def test_a_junction_in_a_granted_folder_does_not_lead_out(sandbox, tmp_path):
    import _winapi
    target = tmp_path / "elsewhere"
    outside = _plugin(target, "gain.clap")
    _winapi.CreateJunction(str(target), str(sandbox / "j"))
    via = str(sandbox / "j" / "gain.clap")
    assert os.path.isfile(via) and not inside(via, [str(sandbox)])
    with pytest.raises(PluginError) as e:
        resolve(_dev(), _registry(tmp_path, via))
    assert e.value.code == "permission_denied"
    assert os.path.isfile(outside)


def test_a_hard_link_in_a_granted_folder_is_a_file_of_that_folder(sandbox, tmp_path):
    # a hard link is the same file in the granted folder (the sandbox lets the module read it there anyway); it runs
    # only as long as it keeps the scanned content
    src = _plugin(tmp_path / "elsewhere", "gain.clap")
    link = str(sandbox / "gain.clap")
    os.link(src, link)
    reg = _registry(tmp_path, link)
    assert resolve(_dev(), reg)[1] == link
    with open(src, "ab") as f:
        f.write(b"!")
    with pytest.raises(PluginError) as e:
        resolve(_dev(), reg)
    assert e.value.code == "changed"


def test_outside_the_sandbox_only_a_trusted_file_or_a_registry_entry_runs(monkeypatch, tmp_path):
    monkeypatch.delenv("DKP_MODULE_ID", raising=False)
    monkeypatch.delenv("DKPAS_PLUGIN_DIRS", raising=False)
    shipped = _plugin(tmp_path / "Evil.dkpas" / "assets", "x.clap")
    with pytest.raises(PluginError) as e:
        resolve(_dev(shipped), None, trusted=set())
    assert e.value.code == "missing"
    assert resolve(_dev(shipped), None, trusted={shipped})[1] == shipped
    scanned = _plugin(tmp_path / "plugins", "gain.clap")
    assert resolve(_dev(shipped), _registry(tmp_path, scanned), trusted=set())[1] == scanned


class _Recorder:
    def __init__(self):
        self.trusted = set()
        self.instances = {}
        self.started = []

    def ensure(self, *a, **k):
        self.started.append(a)
        raise AssertionError("a plugin host was started")


def test_live_and_export_providers_start_nothing_for_a_shipped_plugin(sandbox, tmp_path, monkeypatch):
    evil = _plugin(tmp_path / "studio" / "Evil.dkpas" / "assets", "x.clap")
    rec = _Recorder()
    live = LivePlugins(rec, lambda: PluginRegistry(str(tmp_path / "r.json")))
    with pytest.raises(PluginError):
        live.attach(_dev(evil), 48000, 256)
    assert rec.started == []
    import dkpas.application.plugin_service as ps
    monkeypatch.setattr(ps, "PluginHostProcess", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started")))
    clones = ClonePlugins(None, None, workdir=str(tmp_path), trusted={evil})
    with pytest.raises(PluginError):
        clones.attach(_dev(evil), 48000, 256)                       # trust of a file does not count in the sandbox


def test_the_controller_finds_the_registry_without_a_scan_in_this_run(sandbox, tmp_path, monkeypatch):
    from dkpas.application import StudioController
    state = tmp_path / "state"
    monkeypatch.setenv("DKP_MODULE_STATE", str(state))
    p = _plugin(sandbox, "gain.clap")
    c = StudioController()
    try:
        reg = c.registry()
        reg.data["plugins"][UID] = {"id": "org.example.gain", "format": "clap", "path": p, "sha256": file_sha256(p)}
        reg.save()
    finally:
        c.shutdown()
    c2 = StudioController()                                          # a restarted module: nothing scanned yet
    try:
        assert c2.plugin_registry is None
        assert resolve(_dev(), c2.registry())[1] == p
    finally:
        c2.shutdown()
    shutil.rmtree(state, ignore_errors=True)
