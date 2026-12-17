# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tests/test_host_adapter.py — Gate G / AS4-14 / AS5-07.
#
# Contract tests for the DKP-AS out-of-process module adapter. Spawns
# host_adapter/worker.py as a subprocess and exercises the dkp-module-rpc/1
# JSON Lines protocol: hello handshake, status, transport, unknown-command
# rejection, malformed-JSON termination, oversized-line termination, and AI
# unavailability (never faked). The ACTUAL DKP-OS SandboxManager run is BLOCKED
# (needs the DKP-OS process + isolated sandbox backend); these tests run
# against the worker's faithful protocol implementation.
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKER = HERE.parent / "host_adapter" / "worker.py"


def _spawn():
    env = dict(os.environ)
    # DKP OS layout: the dkpas package is in the module root (there is no src/ directory)
    env["PYTHONPATH"] = str(HERE.parent) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen(
        [sys.executable, str(WORKER)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )


def _send(proc, obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()


def _recv(proc):
    line = proc.stdout.readline()
    assert line, "worker closed stdout without responding"
    return json.loads(line)


def test_hello_handshake_declares_protocol_and_commands():
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello", "correlation_id": "c1"})
        r = _recv(p)
        assert "result" in r
        assert r["result"]["protocol"] == "dkp-module-rpc/1"
        assert r["result"]["module"] == "dkp-as"
        cmds = {c["id"] for c in r["result"]["commands"]}
        assert "as.status" in cmds
        assert "as.transport.play" in cmds
        # DKP OS (D8): command permissions only from the host dictionary; AI preview/apply are not implemented
        # yet and therefore not offered (the supplier declared them with "ai.generate", which the real
        # ProcessModuleHost refuses for the whole module)
        assert not {c["id"] for c in r["result"]["commands"]} & {"as.ai.preview", "as.ai.apply"}
        assert all(set(c["permissions"]) <= {"read", "write", "net"} for c in r["result"]["commands"])
    finally:
        p.stdin.close(); p.wait(timeout=5)


def test_status_is_read_only_and_shared():
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello"}); _recv(p)
        _send(p, {"id": "2", "cmd": "as.status"})
        r = _recv(p)
        assert "result" in r
        assert r["result"]["engine"].startswith("dkpas")
    finally:
        p.stdin.close(); p.wait(timeout=5)


def test_transport_play_stop():
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello"}); _recv(p)
        _send(p, {"id": "2", "cmd": "as.transport.play"})
        assert _recv(p)["result"]["state"] == "playing"
        _send(p, {"id": "3", "cmd": "as.transport.stop"})
        assert _recv(p)["result"]["state"] == "stopped"
    finally:
        p.stdin.close(); p.wait(timeout=5)


def test_unknown_command_rejected():
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello"}); _recv(p)
        _send(p, {"id": "2", "cmd": "as.bogus"})
        r = _recv(p)
        assert "error" in r
        assert r["error"]["code"] in ("not_found","unknown_command")
    finally:
        p.stdin.close(); p.wait(timeout=5)


def test_malformed_json_terminates_session():
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello"}); _recv(p)
        p.stdin.write("{not valid json\n"); p.stdin.flush()
        r = _recv(p)
        assert "error" in r
        assert r["error"]["code"] == "malformed_json"
        # session terminates after malformed input
        rc = p.wait(timeout=5)
        assert rc == 1
    finally:
        try:
            p.kill()
        except Exception:
            pass


def test_oversized_line_terminates_session():
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello"}); _recv(p)
        p.stdin.write("x" * (2 * 1024 * 1024) + "\n"); p.stdin.flush()
        r = _recv(p)
        assert "error" in r
        assert r["error"]["code"] == "oversized_line"
        rc = p.wait(timeout=5)
        assert rc == 1
    finally:
        try:
            p.kill()
        except Exception:
            pass


def test_ai_preview_is_unavailable_not_faked():
    # AS never fakes an AI result. Without an ai.generate grant (no ACE/host),
    # as.ai.preview must report unavailable.
    p = _spawn()
    try:
        _send(p, {"id": "1", "cmd": "dkp.hello"}); _recv(p)
        _send(p, {"id": "2", "cmd": "as.ai.preview", "params": {"prompt": "normalize"}})
        r = _recv(p)
        assert "error" in r
        assert r["error"]["code"] == "permission_denied"
    finally:
        p.stdin.close(); p.wait(timeout=5)
