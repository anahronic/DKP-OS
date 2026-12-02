@echo off
rem SPDX-FileCopyrightText: 2026 DKP OS contributors
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem DKP OS - контур Development: рабочая копия с изолированным профилем .dkp-profile\dev
rem (настройки и данные стабильной версии не затрагиваются).
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0tools\contours.py" dev-run %*
