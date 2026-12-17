# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 12 «Audit Service» (A4): CT-AUD-001…003; устойчивость журнала при параллельной записи и
аварийном завершении (S-21 §6)."""
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import Caller, Command, CommandError, CommandRegistry
from dkpreadeditor.core.events import EventBus, correlation

ROOT = Path(__file__).resolve().parents[2]


def _file(audit):
    return Path(audit.path_for(audit.days()[-1]))


def test_chain_is_valid_and_linked(tmp_path):
    a = AuditService(tmp_path, fsync=False)
    recs = [a.record("agent:claude", "command.execute", "command:git.status", "allow") for _ in range(5)]
    assert recs[0].prev_hash == "" and all(recs[i].prev_hash == recs[i - 1].integrity for i in range(1, 5))
    assert a.verify_chain() and a.verify()["records"] == 5
    # новый экземпляр продолжает цепочку
    b = AuditService(tmp_path, fsync=False)
    r = b.record("user", "permission.grant", "grant:1")
    assert r.prev_hash == recs[-1].integrity and b.verify_chain()


@pytest.mark.parametrize("tamper", ["edit", "delete", "insert", "reorder"])
def test_ct_aud_001_tampering_is_detected(tmp_path, tamper):
    a = AuditService(tmp_path, fsync=False)
    for i in range(4):
        a.record("agent:claude", "command.execute", f"command:x{i}", "done")
    path = _file(a)
    lines = path.read_text(encoding="utf-8").splitlines()
    if tamper == "edit":
        rec = json.loads(lines[1])
        rec["decision"] = "allow" if rec["decision"] != "allow" else "deny"
        lines[1] = json.dumps(rec, sort_keys=True, ensure_ascii=False)
    elif tamper == "delete":
        del lines[2]
    elif tamper == "insert":
        lines.insert(2, lines[1])
    else:
        lines[1], lines[2] = lines[2], lines[1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = a.verify()
    assert not report["ok"] and report["line"] >= 2


def test_ct_aud_002_no_secrets_or_content(tmp_path):
    a = AuditService(tmp_path, fsync=False)
    pem = "-----BEGIN " + "RSA PRIVATE KEY-----\nAAAA\n-----END " + "RSA PRIVATE KEY-----"
    a.record("agent:codex", "command.execute", "command:git.commit", "done",
             api_key="sk-live-123", password="hunter2", content="ТЕКСТ ДОКУМЕНТА " * 50, prompt="секретный план",
             note=pem, nested={"token": "abc", "path": "a.txt"}, long="z" * 5000)
    raw = _file(a).read_text(encoding="utf-8")
    for secret in ("sk-live-123", "hunter2", "ТЕКСТ ДОКУМЕНТА", "секретный план", "AAAA", '"abc"'):
        assert secret not in raw
    rec = a.query()[-1]
    assert rec.metadata["content"].startswith("<str:") and rec.metadata["nested"]["path"] == "a.txt"
    assert len(rec.metadata["long"]) <= 260


def test_ct_aud_003_write_failure_denies_agent_call(tmp_path):
    blocker = tmp_path / "audit"
    blocker.write_text("not a directory", encoding="utf-8")   # каталог журнала создать нельзя
    a = AuditService(blocker, fsync=False)
    with pytest.raises(ContractError) as e:
        a.record("agent:claude", "command.execute", "command:x", "allow")
    assert e.value.code == "unavailable"
    reg = CommandRegistry(EventBus())
    ran = []
    reg.register(Command("test.read", "Read", lambda c, p: ran.append(1) or True, permissions={"read"}))
    reg.audit = a
    with pytest.raises(CommandError) as err:
        reg.execute("test.read", caller=Caller("agent", "claude", permissions={"read"}))
    assert err.value.code == "permission_denied" and ran == []
    # пользователь интерфейса не зависит от аудита агентов
    assert reg.execute("test.read") is True


def test_agent_calls_are_audited_with_correlation(tmp_path):
    a = AuditService(tmp_path, fsync=False)
    reg = CommandRegistry(EventBus())
    reg.audit = a
    reg.register(Command("test.read", "Read", lambda c, p: True, permissions={"read"}))
    reg.register(Command("test.fail", "Fail", lambda c, p: 1 / 0, permissions={"read"}))
    agent = Caller("agent", "claude", permissions={"read"})
    with correlation("corr-7"):
        reg.execute("test.read", caller=agent)
        with pytest.raises(CommandError):
            reg.execute("test.fail", caller=agent)
    recs = a.query(correlation_id="corr-7")
    assert [(r.resource, r.decision) for r in recs] == [("command:test.read", "allow"), ("command:test.read", "done"),
                                                        ("command:test.fail", "allow"), ("command:test.fail", "failed")]
    assert all(r.actor == "agent:claude" for r in recs)


def test_parallel_writers_keep_one_valid_chain(tmp_path):
    a = AuditService(tmp_path, fsync=False)
    N, M = 8, 50
    threads = [threading.Thread(target=lambda t=t: [a.record(f"agent:{t}", "op.x", f"r:{n}") for n in range(M)])
               for t in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    report = a.verify()
    assert report["ok"] and report["records"] == N * M


def test_crash_mid_write_is_recovered_and_chain_stays_valid(tmp_path):
    """Процесс завершается аварийно посреди записи строки; следующий запуск закрывает обрывок
    записью audit.recovered, а проверка цепочки проходит."""
    code = ("import os, sys; sys.path.insert(0, sys.argv[2]); from dkpreadeditor.core.audit import AuditService; "
            "a = AuditService(sys.argv[1]); [a.record('agent:x', 'op.y', 'r') for _ in range(3)]; "
            "f = open(a.path_for(a.days()[-1]), 'ab'); f.write(b'{\"id\": \"half'); f.flush(); os._exit(9)")
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path), str(ROOT)], timeout=60)
    assert r.returncode == 9
    a = AuditService(tmp_path, fsync=False)
    rep = a.verify()
    assert rep["ok"] and rep["torn_tail"] and rep["records"] == 3
    a.record("agent:x", "op.y", "r")
    rep = a.verify()
    assert rep["ok"] and rep["torn"] == 1 and rep["records"] == 5   # 3 + audit.recovered + новая
    assert [r.operation for r in a.query()][-2:] == ["audit.recovered", "op.y"]
    # обрывок без записи о восстановлении — подделка
    path = _file(a)
    lines = path.read_bytes().split(b"\n")
    idx = next(i for i, ln in enumerate(lines) if ln.startswith(b'{"id": "half'))
    del lines[idx + 1]
    path.write_bytes(b"\n".join(lines))
    assert not a.verify()["ok"]


def test_retention_prunes_old_days(tmp_path):
    a = AuditService(tmp_path, keep_days=30, fsync=False)
    (tmp_path / "2000-01-01.jsonl").write_text("{}\n")
    a.record("user", "op.x", "r")
    assert "2000-01-01" not in a.days() and len(a.days()) == 1
