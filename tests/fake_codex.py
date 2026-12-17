# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Поддельный ``codex exec --json`` для тестов (без сети и без учётной записи).

Повторяет формат событий официального CLI: ``thread.started``, ``turn.started``, ``item.started`` и
``item.completed`` (``command_execution``, ``file_change``, ``agent_message``), ``turn.completed`` или
``turn.failed``. Задание: ``write <файл> <текст>`` (в песочнице ``read-only`` запись не удаётся),
``fail`` — ошибка хода, иначе — ответ ``echo: <задание> resume=<id>``.
"""
import json
import os
import sys
import uuid


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    a = sys.argv[1:]
    sandbox = a[a.index("-s") + 1]
    cwd = a[a.index("-C") + 1]
    resume = a[a.index("resume") + 1] if "resume" in a else None
    prompt = sys.stdin.read().strip()
    out({"type": "thread.started", "thread_id": resume or str(uuid.uuid4())})
    out({"type": "turn.started"})
    if prompt == "fail":
        out({"type": "turn.failed", "error": {"message": "usage limit reached"}})
        return
    if prompt.startswith("write "):
        _, name, text = prompt.split(" ", 2)
        path = os.path.join(cwd, name)
        cmd = f"write {name}"
        out({"type": "item.started", "item": {"id": "item_0", "type": "command_execution", "command": cmd,
                                              "aggregated_output": "", "exit_code": None, "status": "in_progress"}})
        if sandbox == "read-only":
            out({"type": "item.completed", "item": {"id": "item_0", "type": "command_execution", "command": cmd,
                                                    "aggregated_output": "Access is denied.", "exit_code": 1,
                                                    "status": "failed"}})
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            out({"type": "item.completed", "item": {"id": "item_0", "type": "command_execution", "command": cmd,
                                                    "aggregated_output": "", "exit_code": 0, "status": "completed"}})
            out({"type": "item.completed", "item": {"id": "item_1", "type": "file_change", "status": "completed",
                                                    "changes": [{"path": path, "kind": "add"}]}})
        out({"type": "item.completed", "item": {"id": "item_2", "type": "agent_message", "text": "finished"}})
    else:
        out({"type": "item.completed", "item": {"id": "item_0", "type": "agent_message",
                                                "text": f"echo: {prompt} resume={resume}"}})
    out({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 20}})


if __name__ == "__main__":
    main()
