# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit R1-9: the project writer lock is an OS file lock (flock / LockFile) held for the save, not a PID written into
the file. A PID means nothing across PID namespaces (the bubblewrap sandbox: a restarted studio has the same PID as
the killed one), machines (a project on a shared drive) or PID reuse; the takeover of a "stale" lock was a race."""
import os
import subprocess
import sys
import threading

import pytest

from dkpas.formats import project_io as pio
from dkpas.formats import save_session
from dkpas.domain.model import Session

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOLDER = ("import sys,time\n"
          "sys.path.insert(0, sys.argv[1])\n"
          "from dkpas.formats import project_io as p\n"
          "ok = p.acquire_lock(sys.argv[2], wait=0)\n"
          "print('held' if ok else 'busy', flush=True)\n"
          "time.sleep(60 if ok else 0)\n")


def hold_lock(bundle):
    """Another process that holds the writer lock of ``bundle`` until killed."""
    proc = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, MODULE, bundle], stdout=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    if line != "held":
        proc.kill()
        proc.wait()
        raise AssertionError(f"the helper did not take the lock: {line!r}")
    return proc


@pytest.fixture
def bundle(tmp_path):
    b = str(tmp_path / "p.dkpas")
    save_session(b, Session(id="s", name="P", sample_rate=48000))
    return b


def _write_lock_file(bundle, text):
    with open(os.path.join(bundle, pio.LOCK_NAME), "w") as f:
        f.write(text)


def test_a_lock_file_naming_this_very_pid_does_not_block(bundle):
    # a studio killed during a save inside the sandbox's PID namespace and started again gets the same PID: the old
    # code judged that writer alive and refused every save for 10 minutes
    _write_lock_file(bundle, f"{os.getpid()}\n")
    assert pio.acquire_lock(bundle, wait=0)
    pio.release_lock(bundle)
    save_session(bundle, Session(id="s", name="P2", sample_rate=48000))


def test_a_live_writer_is_respected_whatever_its_lock_file_says(bundle):
    # a writer on another machine (shared drive) or in another PID namespace: its PID does not exist here — the old
    # code removed the live writer's lock and both wrote
    live = hold_lock(bundle)
    try:
        _write_lock_file(bundle, "999999999\n") if os.name != "nt" else None   # Windows: the locked byte is not writable
        assert not pio.acquire_lock(bundle, wait=0.3)
        with pytest.raises(pio.LockedByOtherWriter):
            save_session(bundle, Session(id="s", name="P3", sample_rate=48000))
    finally:
        live.kill()
        live.wait()
    assert pio.acquire_lock(bundle)                     # the killed writer's lock is gone with its process
    pio.release_lock(bundle)


def test_two_writers_racing_for_the_lock_never_both_win(bundle):
    for _round in range(20):
        wins = []
        barrier = threading.Barrier(8)

        def take():
            barrier.wait()
            if pio.acquire_lock(bundle, wait=0):
                wins.append(1)
        ts = [threading.Thread(target=take) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert len(wins) == 1, len(wins)
        pio.release_lock(bundle)


def test_two_processes_racing_never_both_win(bundle):
    procs = [subprocess.Popen([sys.executable, "-I", "-c", HOLDER, MODULE, bundle], stdout=subprocess.PIPE, text=True)
             for _ in range(6)]
    try:
        out = [p.stdout.readline().strip() for p in procs]
        assert out.count("held") == 1, out
    finally:
        for p in procs:
            p.kill()
            p.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="PLATFORM: symbolic links need developer rights on Windows")
def test_a_lock_file_that_is_a_symbolic_link_is_not_followed(bundle, tmp_path):
    os.remove(os.path.join(bundle, pio.LOCK_NAME)) if os.path.exists(os.path.join(bundle, pio.LOCK_NAME)) else None
    os.symlink(str(tmp_path / "victim"), os.path.join(bundle, pio.LOCK_NAME))
    # refused outright and named as such (audit 2, L6 — the same as a Windows junction), never followed
    with pytest.raises(pio.ProjectIOError, match="is a link"):
        pio.acquire_lock(bundle, wait=0)
    assert not os.path.exists(tmp_path / "victim")
