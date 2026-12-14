# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP Audio Studio как подсистема DKP OS (S-30 D8 / AS8R-08): настоящая загрузка через ModuleManager +
ProcessModuleHost + Sandbox Manager (isolated: AppContainer, bubblewrap), а не протокол поставщика в обход хоста.

Проверяется: команды регистрируются в пространстве ``as`` только с правами из словаря хоста; ИИ-команды не
предлагаются; нативный движок загружается в изолированном процессе; проект из каталога данных модуля открывается
и экспортируется настоящим движком; путь вне каталога данных — отказ; падение процесса модуля не роняет DKP OS;
отключение снимает команды."""
import hashlib
import os
import shutil
import time

import numpy as np
import pytest

MID = "dkp-as"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _need_isolated(w):
    if not w.core.sandbox.levels()["isolated"]:
        reasons = "; ".join(c.reason for c in w.core.sandbox.capabilities() if c.level == "isolated")
        if "isolated" in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail(f"isolated обязателен в CI, но недоступен: {reasons}")
        pytest.skip(f"PLATFORM: изолированная среда недоступна: {reasons}")


@pytest.fixture
def audio(main_window):
    w = main_window
    _need_isolated(w)
    w.modules.discover()
    w.modules.enable(MID, [])
    info = w.modules.activate(MID)
    assert info["state"] == "active", info
    yield w, w.modules._handles[MID][1]
    if MID in w.modules._handles:
        w.modules.deactivate(MID)
    w.modules.disable(MID)          # общий профиль тестов: следующие окна не должны запускать процесс модуля


def _project(dest):
    """Синтетический проект .dkpas (синус 440 Гц, 1 с) — без пользовательских данных."""
    import sys
    sys.path.insert(0, os.path.join(ROOT, "modules", "dkp-as"))
    from dkpas.domain.model import (Asset, Clip, RenderSpec, Session, Take, TempoEvent, TempoMap, TimeSignature,
                                    Track, TRACK_AUDIO, TRACK_MASTER)
    from dkpas.formats import AudioData, save_session, write_audio
    os.makedirs(os.path.join(dest, "assets", "s"))
    sig = (0.3 * np.sin(2 * np.pi * 440 * np.arange(48000) / 48000)).astype(np.float32)
    wav = os.path.join(dest, "assets", "s", "sine.wav")
    write_audio(wav, AudioData(sig.reshape(1, -1), 48000, 1, 48000, format="WAV"), bit_depth=24, overwrite=True)
    raw = open(wav, "rb").read()
    s = Session(id="hostp", name="Host", sample_rate=48000,
                tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]),
                render_spec=RenderSpec(sample_rate=48000, channels=2, tail_seconds=0.5))
    s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER), Track(id="t1", name="A", kind=TRACK_AUDIO)]
    s.assets = [Asset(id="a1", kind="audio", name="sine.wav", rel_path="assets/s/sine.wav",
                      sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw), sample_rate=48000, channels=1,
                      frames=48000, bit_depth=24)]
    s.takes = [Take(id="k1", asset_id="a1", start_frame=0, length_frames=48000)]
    s.clips = [Clip(id="c1", track_id="t1", start_tick=0, length_ticks=48000, timebase="sample", kind="audio",
                    take_id="k1")]
    save_session(dest, s, overwrite=True)


def test_as_registers_through_the_real_process_host(audio):
    from dkpreadeditor.core.commands import REGISTRY
    w, handle = audio
    assert {"as.status", "as.transport.play", "as.render", "as.project.open"} <= set(handle.commands)
    assert not {"as.ai.preview", "as.ai.apply"} & set(handle.commands)
    for cid in handle.commands:
        assert set(REGISTRY.get(cid).permissions) <= {"read", "write", "net"}
    st = REGISTRY.execute("as.status")
    assert st["native"] is True, st                          # the engine loads inside the isolated process
    assert handle.profile().level == "isolated" and handle.service.alive


def test_open_and_export_inside_the_module_scope(audio):
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w, handle = audio
    proj = os.path.join(str(handle.state_dir), "song.dkpas")
    shutil.rmtree(proj, ignore_errors=True)
    _project(proj)                                           # the user put a project into the module's folder
    opened = REGISTRY.execute("as.project.open", {"path": "song.dkpas"})
    assert opened["session_id"] == "hostp" and opened["missing_assets"] == []
    res = REGISTRY.execute("as.render", {"path": "out.wav"})
    assert res["engine"] == "native" and res["frames"] == 48000 + 24000
    out = os.path.join(str(handle.state_dir), "out.wav")
    assert os.path.getsize(out) == res["bytes"] and hashlib.sha256(open(out, "rb").read()).hexdigest() == res["sha256"]
    with pytest.raises(CommandError) as e:                    # outside the module scope
        REGISTRY.execute("as.render", {"path": os.path.join(ROOT, "escaped.wav")})
    assert e.value.code == "permission_denied" and not os.path.exists(os.path.join(ROOT, "escaped.wav"))


def test_crash_of_the_module_process_is_contained_and_disable_removes_commands(audio):
    from dkpreadeditor.core.commands import REGISTRY
    w, handle = audio
    from dkpreadeditor.core.processes import REGISTRY as PROCESSES
    entries = [e for e in PROCESSES.list() if e.owner == "plugin:dkp-as"]
    assert len(entries) == 1, [e.describe() for e in PROCESSES.list()]
    pid = entries[0].pid
    import signal
    try:
        os.kill(pid, signal.SIGTERM if os.name != "nt" else signal.SIGTERM)
    except OSError:
        pytest.skip("PLATFORM: процесс песочницы не завершается извне в этой среде")
    deadline = time.time() + 15
    while time.time() < deadline and w.modules.get(MID).state == "active":
        time.sleep(0.1)
    assert w.modules.get(MID).state == "failed"              # reported, DKP OS keeps running
    assert "as.status" not in REGISTRY
    w.modules.reset(MID)
    assert w.modules.activate(MID)["state"] == "active"      # recover
    assert REGISTRY.execute("as.status")["native"] is True
    w.modules.deactivate(MID)
    assert "as.status" not in REGISTRY
