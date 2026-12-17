# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Плагины CLAP в DKP Audio Studio внутри песочницы isolated (DKP-DEV-011-R1, этап D, право ``plugins.read``).

* Без права ``plugins.read`` студия папок плагинов не видит: поиск — типизированный отказ ``permission_denied``.
* С правом DKP OS открывает модулю на чтение стандартные папки плагинов (здесь — подменённая папка с испытательным
  плагином) и передаёт их список; поиск внутри песочницы находит плагины, плагин вставляется на дорожку, его
  параметр меняется, экспорт идёт через процесс плагина (усиление 0,5 → −6 дБ) — всё в процессе модуля.
* Системная папка (``Common Files``), где права меняет только администратор, открывается без выдачи прав:
  она и так доступна на чтение каждому AppContainer; папка пользователя без такой записи — нет.
"""
import os
import shutil
import sys
import time

import numpy as np
import pytest

from tests.test_audio_studio import MID, ROOT, _need_isolated

TESTPLUG = os.path.join(ROOT, "modules", "dkp-as", "native", "build", "dkpas_testplug.clap")
HOSTEXE = os.path.join(ROOT, "modules", "dkp-as", "native", "build",
                       "dkpas_plugin_host.exe" if os.name == "nt" else "dkpas_plugin_host")


def _activate(w, granted):
    w.modules.discover()
    w.modules.enable(MID, granted)
    info = w.modules.activate(MID)
    assert info["state"] == "active", info
    return w.modules._handles[MID][1]


def _stop(w):
    if MID in w.modules._handles:
        w.modules.deactivate(MID)
    w.modules.disable(MID)


def test_plugin_scan_needs_the_plugins_read_permission(main_window):
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w = main_window
    _need_isolated(w)
    handle = _activate(w, [])
    try:
        assert handle.plugin_dirs() == ()
        assert "DKPAS_PLUGIN_DIRS" not in dict(handle.profile().env)
        with pytest.raises(CommandError) as e:
            REGISTRY.execute("as.plugin.scan")
        assert e.value.code == "permission_denied"
    finally:
        _stop(w)


@pytest.mark.skipif(not (os.path.isfile(TESTPLUG) and os.path.isfile(HOSTEXE)),
                    reason="PLATFORM: test plugins / plugin host not built")
def test_granted_plugin_folder_scan_insert_and_export_inside_the_sandbox(main_window, tmp_path, monkeypatch):
    import soundfile as sf
    from dkpreadeditor.core import module_host
    from dkpreadeditor.core.commands import REGISTRY
    w = main_window
    _need_isolated(w)
    folder = tmp_path / "Common" / "CLAP"
    folder.mkdir(parents=True)
    shutil.copy2(TESTPLUG, folder / "dkpas_testplug.clap")
    monkeypatch.setattr(module_host, "standard_plugin_dirs", lambda: (str(folder),))
    handle = _activate(w, ["plugins.read"])
    try:
        prof = handle.profile()
        assert str(folder) in prof.read_only and dict(prof.env)["DKPAS_PLUGIN_DIRS"] == str(folder)
        res = REGISTRY.execute("as.plugin.scan")
        assert res["dirs"] == [str(folder)] and not res["failed"], res
        keys = {p["key"]: p for p in REGISTRY.execute("as.plugin.list")["plugins"]}
        assert {"clap:org.dkp-os.test.gain", "clap:org.dkp-os.test.sine"} <= set(keys)
        assert keys["clap:org.dkp-os.test.sine"]["instrument"]
        # a project with a tone on an audio track and the gain plugin on it
        shutil.rmtree(os.path.join(str(handle.state_dir), "PlugTest.dkpas"), ignore_errors=True)
        REGISTRY.execute("as.project.new", {"name": "PlugTest"})
        tid = REGISTRY.execute("as.track.add", {"kind": "audio"})["track_id"]
        inbox = os.path.join(str(handle.state_dir), "inbox")
        os.makedirs(inbox, exist_ok=True)
        t = np.arange(48000) / 48000.0
        sf.write(os.path.join(inbox, "tone.wav"), np.stack([0.2 * np.sin(2 * np.pi * 1000 * t)] * 2, axis=1), 48000,
                 subtype="FLOAT")
        REGISTRY.execute("as.clip.import", {"path": "inbox/tone.wav", "track_id": tid})
        REGISTRY.execute("as.render", {"path": "dry.wav", "format": "WAV", "bit_depth": 32})
        dev = REGISTRY.execute("as.plugin.add", {"track_id": tid, "key": "clap:org.dkp-os.test.gain"})["device_id"]
        params = REGISTRY.execute("as.plugin.params", {"device_id": dev})["params"]
        assert params, "the plugin reports its parameters from inside the sandbox"
        pid = params[0]["id"]
        REGISTRY.execute("as.plugin.set", {"device_id": dev, "param_id": pid, "value": 0.5})
        REGISTRY.execute("as.render", {"path": "wet.wav", "format": "WAV", "bit_depth": 32})
        dry, _ = sf.read(os.path.join(str(handle.state_dir), "dry.wav"), always_2d=True)
        wet, _ = sf.read(os.path.join(str(handle.state_dir), "wet.wav"), always_2d=True)
        a, b = dry[4800:43200, 0], wet[4800:43200, 0]
        ratio_db = 20 * np.log10(np.sqrt(np.mean(b ** 2)) / np.sqrt(np.mean(a ** 2)))
        assert abs(ratio_db - 20 * np.log10(0.5)) < 0.05, ratio_db
        st = REGISTRY.execute("as.plugin.status")
        assert st["devices"][dev]["plugin"] == "clap:org.dkp-os.test.gain" and st["devices"][dev]["crashed"] is None
        st = REGISTRY.execute("as.plugin.restart", {"device_id": dev})      # the panel's "restart" button
        assert st["devices"][dev]["running"] is False                         # stopped; started again on demand
        assert REGISTRY.execute("as.plugin.params", {"device_id": dev})["params"]
        assert REGISTRY.execute("as.plugin.status")["devices"][dev]["running"] is True
        # a plugin without an editor for this platform (the test gain has none; on Linux no editor is shown yet):
        # a typed refusal, not a failure
        from dkpreadeditor.core.commands import CommandError
        with pytest.raises(CommandError) as e:
            REGISTRY.execute("as.plugin.gui", {"device_id": dev})
        assert e.value.code == "context_unavailable" and "editor" in e.value.message, (e.value.details, e.value.message)
    finally:
        try:
            REGISTRY.execute("as.transport.stop")
        except Exception:                                   # noqa: BLE001
            pass
        _stop(w)


@pytest.mark.skipif(sys.platform != "win32", reason="PLATFORM: Windows ACL")
def test_system_folder_is_readable_without_a_grant_user_folder_is_not(tmp_path):
    from dkpreadeditor.core import sandbox_win as W
    common = os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")
    assert W.readable_by_all_app_packages(common)
    assert not W.readable_by_all_app_packages(str(tmp_path))
    assert not W.readable_by_all_app_packages(str(tmp_path / "missing"))


def test_standard_plugin_folders_of_the_system(tmp_path, monkeypatch):
    from dkpreadeditor.core import module_host
    if sys.platform == "win32":
        local = tmp_path / "local"
        for d in ("CLAP", "VST3"):
            (local / "Programs" / "Common" / d).mkdir(parents=True)
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        dirs = module_host.standard_plugin_dirs()
        assert str(local / "Programs" / "Common" / "CLAP") in dirs and str(local / "Programs" / "Common" / "VST3") in dirs
    else:
        home = tmp_path / "home"
        (home / ".clap").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        assert str(home / ".clap") in module_host.standard_plugin_dirs()
        assert str(home / ".vst3") not in module_host.standard_plugin_dirs()     # only existing folders


@pytest.mark.skipif(not (os.path.isfile(TESTPLUG) and os.path.isfile(HOSTEXE)),
                    reason="PLATFORM: test plugins / plugin host not built")
def test_revoking_a_grant_of_a_running_module_takes_effect_at_once(main_window, tmp_path, monkeypatch):
    """AT-26: the permissions of a running module live in its process (folders opened to it, the audio broker, the
    granted list it was started with). Changing them in «Subsystems» stops it; the next start has only the new
    grants — a revoked plugins.read means no plugin folder and a typed refusal of the scan."""
    from dkpreadeditor.core import module_host
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w = main_window
    _need_isolated(w)
    folder = tmp_path / "CLAP"
    folder.mkdir()
    shutil.copy2(TESTPLUG, folder / "dkpas_testplug.clap")
    monkeypatch.setattr(module_host, "standard_plugin_dirs", lambda: (str(folder),))
    first = _activate(w, ["plugins.read"])
    try:
        assert REGISTRY.execute("as.plugin.scan")["dirs"] == [str(folder)]
        w.modules.enable(MID, [])                           # the user revokes plugins.read
        assert MID not in w.modules._handles and not first.service.alive
        assert w.modules.get(MID).granted == []
        info = w.modules.activate(MID)
        assert info["state"] == "active"
        second = w.modules._handles[MID][1]
        assert second.plugin_dirs() == () and str(folder) not in second.profile().read_only
        with pytest.raises(CommandError) as e:
            REGISTRY.execute("as.plugin.scan")
        assert e.value.code == "permission_denied"
        w.modules.enable(MID, [])                           # the same grants again: the module keeps running
        assert MID in w.modules._handles and second.service.alive
    finally:
        _stop(w)


def test_a_permission_change_during_a_recording_loses_nothing(main_window):
    """Audit R1-3: changing the permissions of the running studio restarts it. The recording in progress is finished
    into the project and the unsaved edits go to the autosave before the process ends; reopening the project offers
    them and restores the take."""
    from dkpreadeditor.core.commands import REGISTRY
    w = main_window
    _need_isolated(w)
    handle = _activate(w, [])
    try:
        shutil.rmtree(os.path.join(str(handle.state_dir), "Restart.dkpas"), ignore_errors=True)
        REGISTRY.execute("as.project.new", {"name": "Restart"})
        tid = REGISTRY.execute("as.track.add", {"kind": "audio", "name": "Take here"})["track_id"]
        REGISTRY.execute("as.track.set", {"track_id": tid, "name": "Renamed, unsaved"})
        REGISTRY.execute("as.track.arm", {"track_id": tid, "armed": True})
        REGISTRY.execute("as.record.start", {})
        time.sleep(1.0)
        w.modules.enable(MID, ["plugins.read"])            # the user changes a permission while recording
        assert MID not in w.modules._handles
        w.modules.activate(MID)
        r = REGISTRY.execute("as.project.open", {"path": "Restart.dkpas"})
        assert r["recovery"]["autosave"] and not r["recovery"]["autosave"].get("damaged"), r
        REGISTRY.execute("as.project.recover", {"action": "autosave"})
        st = REGISTRY.execute("as.project.state")
        assert any(t["name"] == "Renamed, unsaved" for t in st["tracks"])
        takes = [c for c in st["clips"] if c["track_id"] == tid]
        assert len(takes) == 1 and takes[0]["length_s"] > 0.5
    finally:
        try:
            REGISTRY.execute("as.transport.stop")
        except Exception:                                   # noqa: BLE001
            pass
        _stop(w)


@pytest.mark.skipif(not (os.path.isfile(TESTPLUG) and os.path.isfile(HOSTEXE)),
                    reason="PLATFORM: test plugins / plugin host not built")
def test_a_project_cannot_make_the_studio_run_a_plugin_it_ships(main_window, tmp_path, monkeypatch):
    """Audit R1-4: a project that carries a plugin library and points a device's plugin_path at it. The studio never
    runs it: only a scanned plugin of a granted folder runs. Playback keeps a silent placeholder, the plugin's
    parameters and export are typed refusals, and no plugin process ever starts."""
    import json
    from dkpreadeditor.core import module_host
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w = main_window
    _need_isolated(w)
    folder = tmp_path / "CLAP"
    folder.mkdir()
    monkeypatch.setattr(module_host, "standard_plugin_dirs", lambda: (str(folder),))
    handle = _activate(w, ["plugins.read"])
    try:
        bundle = os.path.join(str(handle.state_dir), "Shipped.dkpas")
        shutil.rmtree(bundle, ignore_errors=True)
        REGISTRY.execute("as.project.new", {"name": "Shipped"})
        tid = REGISTRY.execute("as.track.add", {"kind": "audio"})["track_id"]
        REGISTRY.execute("as.project.save")
        shutil.rmtree(os.path.join(str(handle.state_dir), "ShippedOther.dkpas"), ignore_errors=True)
        REGISTRY.execute("as.project.new", {"name": "ShippedOther"})
        # the crafted project: a library in assets/ and a device pointing at it (no journal: as a downloaded project)
        shipped = os.path.join(bundle, "assets", "x.clap")
        os.makedirs(os.path.dirname(shipped), exist_ok=True)
        shutil.copy2(TESTPLUG, shipped)
        mp = os.path.join(bundle, "manifest.json")
        data = json.load(open(mp, encoding="utf-8"))
        for t in data["session"]["tracks"]:
            if t["id"] == tid:
                t["devices"] = [{"id": "evil", "device_type": "clap", "name": "Gain", "enabled": True,
                                 "plugin_id": "clap:org.dkp-os.test.gain", "plugin_path": shipped, "params": {}}]
        with open(mp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.remove(os.path.join(bundle, "journal.jsonl"))
        REGISTRY.execute("as.project.open", {"path": "Shipped.dkpas", "discard_changes": True})
        st = REGISTRY.execute("as.plugin.status")
        assert st["devices"]["evil"]["running"] is False, st
        with pytest.raises(CommandError):
            REGISTRY.execute("as.plugin.params", {"device_id": "evil"})
        with pytest.raises(CommandError):
            REGISTRY.execute("as.render", {"path": "shipped.wav", "format": "WAV", "bit_depth": 24})
        assert REGISTRY.execute("as.plugin.status")["devices"]["evil"]["running"] is False
        assert not os.path.exists(os.path.join(str(handle.state_dir), "shipped.wav"))
        streams = os.path.join(str(handle.state_dir), "plugin-streams")
        assert not [n for n in os.listdir(streams) if n.endswith(".shm")] if os.path.isdir(streams) else True
    finally:
        _stop(w)


@pytest.mark.skipif(sys.platform != "win32", reason="PLATFORM: Windows ACL")
def test_system_plugin_folders_are_open_even_to_a_less_privileged_app_container():
    """Audit R1-5, why the sandbox cannot hide the system plugin folders on Windows: Common Files grants read to ALL
    APPLICATION PACKAGES and to ALL RESTRICTED APPLICATION PACKAGES (what an LPAC process sees) — only an administrator
    could change that. plugins.read is therefore enforced by the studio itself there (the next tests)."""
    from dkpreadeditor.core import sandbox_win as W
    common = os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")
    assert W.readable_by_all_app_packages(common)
    assert W.readable_by_all_app_packages(common, W.ALL_RESTRICTED_APP_PACKAGES)


def test_the_sandbox_hides_a_user_plugin_folder_without_the_grant(tmp_path):
    """Audit R1-5: what the sandbox does enforce. A process with the studio's isolation reads a user plugin folder only
    when it is opened to it (plugins.read); on Windows it can list Common Files either way (see above)."""
    from dkpreadeditor.core import sandbox as S
    from dkpreadeditor.core.audit import AuditService
    from dkpreadeditor.core.processes import ProcessRegistry
    m = S.SandboxManager(tmp_path / "sandbox", audit=AuditService(tmp_path / "audit", fsync=False),
                         registry=ProcessRegistry(), backends=S.default_backends())
    try:
        if not m.levels()[S.ISOLATED]:
            if "isolated" in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
                pytest.fail("the isolated level is required here")
            pytest.skip("PLATFORM: the isolated sandbox level is not available")
        folder = tmp_path / "user" / "CLAP"
        folder.mkdir(parents=True)
        (folder / "gain.clap").write_bytes(b"plugin bytes")
        code = ("import os,sys\n"
                "for p in sys.argv[1:]:\n"
                " try:\n  open(p,'rb').read() if os.path.isfile(p) else os.listdir(p);print('READ')\n"
                " except Exception as e:\n  print('denied')")
        args = [S.python_executable(), "-I", "-c", code, str(folder / "gain.clap")]
        common = os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")
        if sys.platform == "win32":
            args.append(common)
        res = m.run(S.Profile("plugins-none", S.ISOLATED, S.Limits(), runtime=S.python_runtime()), args, owner="t")
        assert res.ok, res.stderr
        lines = res.stdout.split()
        assert lines[0] == "denied", res.stdout
        if sys.platform == "win32":
            assert lines[1] == "READ", res.stdout                     # the OS limitation, stated in the manifest
        res = m.run(S.Profile("plugins-read", S.ISOLATED, S.Limits(), runtime=S.python_runtime(),
                              read_only=(str(folder),)), args[:5], owner="t")
        assert res.ok and res.stdout.split() == ["READ"], (res.stdout, res.stderr)
    finally:
        m.stop_all("teardown")


@pytest.mark.skipif(not (os.path.isfile(TESTPLUG) and os.path.isfile(HOSTEXE)),
                    reason="PLATFORM: test plugins / plugin host not built")
def test_after_revoking_plugins_read_the_studio_runs_no_plugin_of_a_folder_it_can_still_read(main_window, tmp_path,
                                                                                            monkeypatch):
    """Audit R1-5: a plugin folder every sandbox can read (as Common Files on Windows; here a folder opened to ALL
    APPLICATION PACKAGES / readable on Linux). After plugins.read is revoked the studio neither scans it nor runs the
    plugin a saved project uses — the plugin process never starts."""
    from dkpreadeditor.core import module_host
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w = main_window
    _need_isolated(w)
    folder = tmp_path / "System" / "CLAP"
    folder.mkdir(parents=True)
    shutil.copy2(TESTPLUG, folder / "dkpas_testplug.clap")
    W = None
    if sys.platform == "win32":
        from dkpreadeditor.core import sandbox_win as W
        assert W.acl_grant(str(tmp_path / "System"), W.ALL_APP_PACKAGES, "RX")
    monkeypatch.setattr(module_host, "standard_plugin_dirs", lambda: (str(folder),))
    handle = _activate(w, ["plugins.read"])
    try:
        shutil.rmtree(os.path.join(str(handle.state_dir), "Revoked.dkpas"), ignore_errors=True)
        assert REGISTRY.execute("as.plugin.scan")["dirs"] == [str(folder)]
        REGISTRY.execute("as.project.new", {"name": "Revoked"})
        tid = REGISTRY.execute("as.track.add", {"kind": "audio"})["track_id"]
        dev = REGISTRY.execute("as.plugin.add", {"track_id": tid, "key": "clap:org.dkp-os.test.gain"})["device_id"]
        assert REGISTRY.execute("as.plugin.params", {"device_id": dev})["params"]      # runs with the grant
        REGISTRY.execute("as.project.save")
        w.modules.enable(MID, [])                                                     # plugins.read revoked
        w.modules.activate(MID)
        REGISTRY.execute("as.project.open", {"path": "Revoked.dkpas"})
        with pytest.raises(CommandError) as e:
            REGISTRY.execute("as.plugin.params", {"device_id": dev})
        assert "plugins.read" in e.value.message, e.value.message
        assert REGISTRY.execute("as.plugin.status")["devices"][dev]["running"] is False
        with pytest.raises(CommandError) as e:
            REGISTRY.execute("as.plugin.scan")
        assert e.value.code == "permission_denied"
    finally:
        _stop(w)
        if W is not None:
            W.acl_revoke(str(tmp_path / "System"), W.ALL_APP_PACKAGES)


def test_closing_dkp_os_during_a_recording_loses_nothing(main_window, qtbot, dialogs):
    """Audit R1-3 / decision point 8: DKP OS is closed normally (the main window) while the studio records and has
    unsaved edits. The take is finished into the project folder and the edits go to the autosave before the studio
    process ends; the next DKP OS session offers them and restores the take."""
    from PySide6.QtWidgets import QMessageBox
    from dkpreadeditor.core.commands import REGISTRY
    from dkpreadeditor.mainwindow import MainWindow
    w = main_window
    _need_isolated(w)
    handle = _activate(w, [])
    shutil.rmtree(os.path.join(str(handle.state_dir), "Closed.dkpas"), ignore_errors=True)
    REGISTRY.execute("as.project.new", {"name": "Closed"})
    tid = REGISTRY.execute("as.track.add", {"kind": "audio", "name": "Take here"})["track_id"]
    REGISTRY.execute("as.track.set", {"track_id": tid, "name": "Unsaved at close"})
    REGISTRY.execute("as.track.arm", {"track_id": tid, "armed": True})
    REGISTRY.execute("as.record.start", {})
    time.sleep(1.0)
    dialogs.answer = QMessageBox.Discard
    assert w.close()                                     # the user closes DKP OS
    assert MID not in w.modules._handles and not handle.service.alive
    w2 = MainWindow()                                    # the next session of DKP OS
    qtbot.addWidget(w2)
    try:
        _activate(w2, [])
        r = REGISTRY.execute("as.project.open", {"path": "Closed.dkpas"})
        assert r["recovery"]["autosave"] and not r["recovery"]["autosave"].get("damaged"), r
        REGISTRY.execute("as.project.recover", {"action": "autosave"})
        st = REGISTRY.execute("as.project.state")
        assert any(t["name"] == "Unsaved at close" for t in st["tracks"])
        takes = [c for c in st["clips"] if c["track_id"] == tid]
        assert len(takes) == 1 and takes[0]["length_s"] > 0.5, takes
    finally:
        try:
            _stop(w2)
        finally:
            w2.autosaver.shutdown()
            w2.agents.shutdown()
            w2.terminal.shutdown()
            w2.code.shutdown()
            w2.debug.shutdown()
            w2.diskwatch.stop()
