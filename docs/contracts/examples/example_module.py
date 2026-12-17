# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Пример подсистемы, работающей только через ``HostServices`` (контракты ядра v1, DKP-OS 2M).

Проверяется тестом ``tests/contracts/test_ct_examples.py`` — пример всегда соответствует действующим
контрактам. Механики загрузки модулей в DKP OS пока нет (Phase 7): хост вызывает ``activate`` сам.
"""
from dkpreadeditor.core.commands import Command, Work
from dkpreadeditor.core.tasks import Priority, TaskSpec


def activate(services):
    """Точка входа модуля: ``services`` — HostServices, собранный хостом по манифесту модуля."""
    # 1. проверить версии нужных контрактов до использования (контракт 17)
    commands = services.require("commands", "1.1")
    events = services.require("events", "1.1")
    storage = services.require("storage", "1.0")

    # 2. своё пространство данных (контракт 10): запись только внутри него
    storage.write_atomic("state.json", b'{"runs": 0}')

    # 3. команда в своём пространстве имён (контракт 1); длительная часть — Work, без Qt
    def count_words(ctx, params):
        text = params["text"]
        return Work(lambda tctx: len(text.split()), then=lambda n: {"words": n})

    commands.register(Command("example.count_words", "Count words", count_words, permissions={"read"},
                              params={"type": "object", "properties": {"text": {"type": "string"}},
                                      "required": ["text"], "additionalProperties": False},
                              result={"type": "object"}))

    # 4. события — только в своём пространстве имён (контракт 2)
    events.publish("example.activated", {"version": "0.1.0"})

    # 5. необязательные службы — честно отключать функции, если службы нет (порт равен None)
    tasks = services.tasks
    if tasks is not None:
        tasks.submit(TaskSpec("example.warmup", "ignored", "Warm up", priority=Priority.IDLE), lambda ctx: "ok")
    secrets = services.identity        # None, если право secret.read не одобрено пользователем
    token_available = bool(secrets and secrets.available and secrets.get("api") is not None)
    return {"token_available": token_available}
