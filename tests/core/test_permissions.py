# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.13 — разрешения агентов, фильтр команд, описания инструментов."""
import json

import pytest

import samples as S
from dkpreadeditor.core.commands import REGISTRY, Command, CommandError, CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.permissions import (AgentPolicy, command_id, execute_for_agent, tool_descriptors, tool_name,
                                           visible_commands)
from dkpreadeditor.core.schema import object_schema


@pytest.fixture
def reg():
    r = CommandRegistry(bus=EventBus())
    r.register(Command("doc.read_text", "Прочитать текст", lambda c, p: "текст", permissions={"read"}))
    r.register(Command("doc.replace", "Заменить", lambda c, p: p["n"], permissions={"read", "write"},
                       params=object_schema({"n": {"type": "integer"}}, required=["n"]), side_effects="меняет документ"))
    r.register(Command("doc.open_dialog", "Диалог", lambda c, p: None, permissions={"ui"}))
    r.register(Command("sys.wipe", "Стереть", lambda c, p: None, permissions={"dangerous", "write"}))
    return r


def test_default_policy_sees_nothing(reg):
    assert visible_commands(reg, AgentPolicy("anon")) == []
    assert visible_commands(REGISTRY, AgentPolicy("anon")) == []
    with pytest.raises(CommandError) as e:
        execute_for_agent(reg, AgentPolicy("anon"), "doc.read_text")
    assert e.value.code == "unknown_command"


def test_allow_deny_and_granted_permissions(reg):
    p = AgentPolicy("a", granted={"read", "write"}, allow=("doc.*",), deny=("doc.replace",))
    assert [c.id for c in visible_commands(reg, p)] == ["doc.read_text"]
    p2 = AgentPolicy("a", granted={"read", "write", "dangerous"}, allow=("*",))
    assert "doc.open_dialog" not in [c.id for c in visible_commands(reg, p2)]  # ui не выдан
    assert "sys.wipe" in [c.id for c in visible_commands(reg, p2)]


def test_confirmation_required_for_write(reg):
    p = AgentPolicy("a", granted={"read", "write"}, allow=("doc.*",))
    assert execute_for_agent(reg, p, "doc.read_text") == "текст"  # чтение без подтверждения
    with pytest.raises(CommandError) as e:
        execute_for_agent(reg, p, "doc__replace", {"n": 1})
    assert e.value.code == "permission_denied"
    asked = []
    assert execute_for_agent(reg, p, "doc__replace", {"n": 7}, confirm=lambda c, prm: asked.append(c.id) or True) == 7
    assert asked == ["doc.replace"]
    with pytest.raises(CommandError):
        execute_for_agent(reg, p, "doc.replace", {"n": 7}, confirm=lambda c, prm: False)
    entry = list(reg.journal)[-1]
    assert entry.caller_kind == "agent" and entry.caller_name == "a"


def test_tool_descriptors_are_mcp_compatible(reg):
    p = AgentPolicy("a", granted={"read", "write"}, allow=("doc.*",))
    tools = tool_descriptors(reg, p)
    json.dumps(tools, ensure_ascii=False)
    by = {t["name"]: t for t in tools}
    assert set(by) == {"doc__read_text", "doc__replace"}
    rep = by["doc__replace"]
    assert rep["inputSchema"]["required"] == ["n"]
    assert "подтверждения" in rep["description"] and "меняет документ" in rep["description"]
    assert rep["annotations"]["readOnlyHint"] is False and by["doc__read_text"]["annotations"]["readOnlyHint"]


def test_tool_name_roundtrip():
    assert tool_name("pdf.pages.rotate_cw") == "pdf__pages__rotate_cw"
    assert command_id("pdf__pages__rotate_cw") == "pdf.pages.rotate_cw"
    with pytest.raises(ValueError):
        AgentPolicy("x", granted={"root"})


def test_all_application_commands_are_exportable(main_window):
    p = AgentPolicy("audit", granted=set(["read", "write", "exec", "net", "ui", "dangerous"]), allow=("*",))
    tools = tool_descriptors(REGISTRY, p)
    assert len(tools) == len(REGISTRY.list())
    for t in tools:
        assert t["inputSchema"]["type"] == "object"


def test_agent_reads_document_through_commands_only_when_allowed(main_window, tmp_path):
    main_window.open_path(S.make(tmp_path, ".txt"))
    reader = AgentPolicy("reader", granted={"read"}, allow=("edit.copy",))
    assert [c.id for c in visible_commands(REGISTRY, reader, only_available=True)] == ["edit.copy"]


def test_commands_doc_is_generated(main_window):
    from pathlib import Path
    doc = Path(__file__).resolve().parents[2] / "docs" / "COMMANDS.md"
    assert doc.read_text(encoding="utf-8") == REGISTRY.render_markdown(), \
        "docs/COMMANDS.md устарел: python tools/gen_docs.py"
