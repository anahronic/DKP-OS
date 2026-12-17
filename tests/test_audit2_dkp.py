# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Аудит DKP-DEV-011-R1-2 (повторный), замечания на стороне DKP OS: L1 — модуль завершает работу до ответа на
dkp.shutdown; L3 — имя копии импорта; L4 — папка потоков звука и файл кольца не идут по ссылке модуля; L5 — отказ
DKP OS (тайм-аут, закрытый канал) не записывается как отказ модуля."""
import io
import json
import os
import subprocess
import sys
import uuid

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audio_broker import AudioService, broker_path
from dkpreadeditor.core.commands import CommandError


def _link_dir(target, link):
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


# ------------------------------------------------------------------ L1
def test_the_module_finishes_its_work_before_it_answers_shutdown():
    from dkpreadeditor.core import module_boot
    out = io.BytesIO()
    ctx = module_boot.Context(out, "m", "")
    seen = []

    class Handler:
        def commands(self):
            return []

        def call(self, method, params):
            return {}

        def shutdown(self):
            seen.append(out.getvalue())                 # what DKP OS has received when the work is done
    module_boot.serve(Handler(), ctx, io.BytesIO(b'{"id": "1", "method": "dkp.shutdown"}\n'))
    assert seen == [b""], "the answer came before the module had finished"
    assert json.loads(out.getvalue().decode("utf-8").splitlines()[-1]) == {"id": "1", "result": True}
    assert len(seen) == 1                               # not a second time after the loop


def test_a_failing_shutdown_still_answers_and_ends():
    from dkpreadeditor.core import module_boot
    out = io.BytesIO()

    class Handler:
        def commands(self):
            return []

        def call(self, method, params):
            return {}

        def shutdown(self):
            raise RuntimeError("disk full")
    module_boot.serve(Handler(), module_boot.Context(out, "m", ""),
                      io.BytesIO(b'{"id": "1", "method": "dkp.shutdown"}\n{"id": "2", "method": "x"}\n'))
    lines = [json.loads(x) for x in out.getvalue().decode("utf-8").splitlines()]
    assert lines == [{"id": "1", "result": True}]       # nothing served after shutdown


def test_dkp_os_waits_long_enough_for_the_shutdown():
    from dkpreadeditor.core import module_host
    assert module_host.SHUTDOWN_TIMEOUT >= 60


# ------------------------------------------------------------------ L3
@pytest.mark.parametrize("name,kept", [("Intro: Take 2.wav", "Intro_ Take 2.wav"), ("q?*<>|\".wav", "q______.wav"),
                                       ("tab\there.wav", "tab_here.wav")])
def test_an_imported_name_with_odd_characters_is_imported_not_refused(name, kept, tmp_path):
    from dkpreadeditor.core import safefile
    from dkpreadeditor.shell.audio_panel import inbox_name
    n = inbox_name(name)
    assert n[9:] == kept and n[8] == "-"
    assert safefile.create_inside(tmp_path, "inbox", n, lambda f: f.write(b"x")).read_bytes() == b"x"


@pytest.mark.skipif(sys.platform == "win32", reason="PLATFORM: a backslash is a separator in Windows paths")
def test_a_backslash_in_a_posix_file_name_is_replaced(tmp_path):
    from dkpreadeditor.shell.audio_panel import inbox_name
    assert inbox_name("/music/a\\b.wav")[9:] == "a_b.wav"


# ------------------------------------------------------------------ L4
def test_the_stream_folder_is_never_a_link_of_the_module(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    elsewhere = tmp_path / "user-folder"
    elsewhere.mkdir()
    (elsewhere / f"{uuid.uuid4().hex}.ring").write_bytes(b"user data")
    _link_dir(elsewhere, state / "audio")
    svc = AudioService("dkp-as", "module:dkp-as", [], state)
    assert svc.swept == 0                                       # the sweep does not go through the link
    folder = svc.stream_folder()
    assert folder.is_dir() and not os.path.islink(folder) and not getattr(os.path, "isjunction", lambda p: False)(folder)
    assert len(os.listdir(elsewhere)) == 1                      # the target of the link is untouched


@pytest.mark.skipif(broker_path() is None, reason="PLATFORM: audio broker not built")
def test_the_broker_never_writes_into_an_existing_file(tmp_path):
    ring = tmp_path / "r.ring"
    ring.write_bytes(b"a file the broker must not overwrite")
    r = subprocess.run([str(broker_path()), "--ring", str(ring), "--sr", "48000", "--ch", "2", "--period", "256",
                        "--capacity", "96000", "--test-null", "--play", "test-clock"],
                       input=b"", capture_output=True, timeout=30)
    assert r.returncode != 0
    assert ring.read_bytes() == b"a file the broker must not overwrite"


# ------------------------------------------------------------------ L5
class _Svc:
    alive = True

    def __init__(self, exc):
        self.exc = exc

    def call(self, *a, **k):
        raise self.exc


def _run_module_command(exc):
    from dkpreadeditor.core.module_host import ProcessModule
    pm = ProcessModule.__new__(ProcessModule)
    pm.id = "dkp-as"
    pm.service = _Svc(exc)
    work = pm._handler("as.x", 5.0, shared=True)(type("Ctx", (), {"caller": None})(), {})
    with pytest.raises(CommandError) as e:
        work.run(None)
    return e.value


def test_a_dkp_os_side_failure_is_not_reported_as_the_modules():
    from dkpreadeditor.core.sandbox_service import _remote_error
    local = _run_module_command(ContractError("unavailable", "the module did not answer in 5 s"))
    assert local.details == {"dkp_code": "unavailable"}
    remote = _run_module_command(_remote_error({"code": "permission_denied", "message": "plugins.read"}))
    assert remote.code == "permission_denied" and remote.details == {"module_code": "permission_denied"}
    other = _run_module_command(_remote_error({"code": "weird", "message": "x"}))
    assert other.code == "failed" and other.details == {"module_code": "failed"}
