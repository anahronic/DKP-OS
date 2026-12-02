@echo off
rem SPDX-FileCopyrightText: 2026 DKP OS contributors
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem DKPReadEditor / DKP OS - контур Stable (docs\architecture\adr\0005-stable-development-testing.md).
rem Если Stable установлен (python tools\contours.py stable-install), запускается он,
rem иначе - рабочая копия, как в версии 1.4. Разрабатываемая версия: DKPReadEditor-dev.bat
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0tools\contours.py" stable-run %*
