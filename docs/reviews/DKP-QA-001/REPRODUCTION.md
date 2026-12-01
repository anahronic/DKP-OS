# DKP-QA-001 — воспроизведение проверки

Проверяемый коммит: `3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d`. Нужны Python 3.12 и Git. Сеть нужна
для `pip` и (необязательно) для теста компиляции LaTeX: Tectonic скачивает пакеты.

## 1. Окружение
Windows (PowerShell):
```powershell
git clone https://github.com/anahronic/DKP-OS.git DKP-OS
cd DKP-OS
git checkout 3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
```
Linux (Ubuntu 24.04, как в CI):
```bash
sudo apt-get install -y libegl1 libgl1 libxkbcommon0 libfontconfig1 libdbus-1-3 libglib2.0-0 \
    fonts-dejavu-core fonts-liberation
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
export QT_QPA_PLATFORM=offscreen
```
Если источник — ZIP-архив пакета без `.git`: распакуйте его, создайте окружение так же и запускайте
`python -m pytest`. `tools/verify.py` требует Git-репозиторий.

## 2. Автотесты
```powershell
.venv\Scripts\python.exe tools\verify.py tests --scope full     # всё, включая сетевой тест LaTeX
.venv\Scripts\python.exe tools\verify.py tests --scope ci       # как в CI (без сети)
.venv\Scripts\python.exe -m pytest -q --durations=20             # без инструмента, с временем
```
Ожидается (`full`): 377 тестов — 375 passed, 2 xfailed (KL-002, KL-003), 0 failed, 0 errors,
0 skipped, 2 warnings. Итог инструмента: «ИТОГ: ПРОВЕРКА ПРОЙДЕНА».

## 3. Отдельные проверки
```powershell
# граница MuPDF, меню ↔ команды, контекстные панели
.venv\Scripts\python.exe -m pytest tests\core\test_pdfengine.py tests\core\test_menu_commands.py tests\core\test_contextual_toolbars.py
# производительность против 1.4.1: нужен второй каталог с тегом v1.4.1
git worktree add ..\dkp-1.4.1 v1.4.1
.venv\Scripts\python.exe tools\perf_check.py --compare ..\dkp-1.4.1 --runs 5
# снимки интерфейса (offscreen)
.venv\Scripts\python.exe tools\ui_snapshots.py snapshots --lang ru
.venv\Scripts\python.exe tools\ui_snapshots.py snapshots --lang he
# документы протоколов Дикенократии (канонические тексты)
git clone https://github.com/anahronic/World.git ..\World
.venv\Scripts\python.exe tools\check_documents.py ..\World\Dikenocracy --report protocols.md
# секреты и личные данные в отслеживаемых файлах
.venv\Scripts\python.exe tools\secret_scan.py
# состояние проекта и сводки
.venv\Scripts\python.exe tools\project_state.py check
```

## 4. CI
GitHub Actions, workflow `tests` (`.github/workflows/tests.yml`): матрица `windows-latest` и
`ubuntu-latest`, Python 3.12, `verify.py tests --scope ci`. Результаты коммита — вкладка Checks
PR #1 или `https://github.com/anahronic/DKP-OS/commit/3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d`.
Журналы задач видят только администраторы. Упавшие тесты публикуются в аннотациях
(`tools/ci_annotate.py`).

## 5. Пакет
Архив собирается из коммита, а не из рабочей папки:
```powershell
.venv\Scripts\python.exe tools\make_handoff_package.py DKP-QA-001 --commit <коммит передачи> --dir docs\reviews\DKP-QA-001 --dir dkpreadeditor --dir tests --dir tools ...
```
`FILE_MANIFEST.json` содержит SHA-256 каждого файла. Сверка с репозиторием:
`git show <коммит>:<путь> | sha256sum`.
