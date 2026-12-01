# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP Core — ядро платформы без зависимости от Qt (ARCHITECTURE.md, часть B).

Модули:
    events   — шина событий (DKP-DEV-001.01)
    schema   — проверка параметров по подмножеству JSON Schema
    commands — реестр команд, единственный путь выполнения действий (ADR-0003, DKP-DEV-001.02)
    formats  — реестр форматов и распознавание файлов (DKP-DEV-001.03)

Ядро не импортирует PySide6, чтобы его можно было использовать из скриптов, тестов, MCP-сервера и
будущих процессов движков без графического интерфейса.
"""
