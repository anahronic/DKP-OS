# DKP-QA-002 — воспроизведение испытаний

Все команды — из корня исходного кода проверяемого коммита. Python 3.12 (CI: 3.12 на Windows Server и
Ubuntu); PySide6 и остальные зависимости закреплены в `constraints.txt`.

## 1. Получить код и окружение

```
git clone DKP-QA-002.bundle dkp-os && cd dkp-os && git checkout <коммит из FILE_MANIFEST.json>
#   или распаковать DKP-QA-002-source.zip
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt -c constraints.txt      # Windows
.venv/bin/python -m pip install -r requirements-dev.txt -c constraints.txt          # Linux
```
Linux без графического сеанса: `QT_QPA_PLATFORM=offscreen` и библиотеки из `.github/workflows/tests.yml`.

## 2. Полный набор автоматических тестов

```
python tools/verify.py tests --scope full        # все тесты; итог «ПРОВЕРКА ПРОЙДЕНА / НЕ ПРОЙДЕНА»
python tools/verify.py tests --scope ci          # как в CI (без сетевых тестов)
```
Успех — код pytest 0 и отчёт без провалов, ошибок, xpassed и пропусков. Допустимы только пропуски с
причиной `PLATFORM:` (например, символические ссылки без прав разработчика на Windows) — они выполняются
на другой платформе CI.

## 3. Отдельные области

| Что | Команда |
|-----|---------|
| контрактные тесты ядра | `python -m pytest tests/contracts -q` |
| сигнатуры контрактов совпадают со снимком | `python tools/api_snapshot.py` |
| сценарий самостоятельной разработки | `python -m pytest tests/test_selfdev.py -q` |
| сворачивание и мультикурсор | `python -m pytest tests/test_code_editing.py -q` |
| хранилище секретов с настоящим хранилищем ОС | `python -m pytest tests/contracts/test_ct_secrets.py -q -k real_os_backend` (Linux — внутри `dbus-run-session` с разблокированным GNOME Keyring, как в CI) |
| лицензии фактического дистрибутива | `python tools/license_check.py --report` |
| поиск секретов в репозитории | `python tools/secret_scan.py` |
| согласованность пакета передачи | `python tools/package_consistency.py <проверенный> <пакет>` |
| стресс-прогоны на Linux (KL-035) | задание CI `stress-linux` (`.github/workflows/stress.yml`) |

## 4. Испытания с настоящими агентами (по желанию аудитора)

Нужны установленные и авторизованные Claude Code и Codex; расходуются их лимиты.
```
DKP_REAL_AGENTS=1 python -m pytest tests/real -q -s
```
Сквозное испытание Codex — `test_codex_end_to_end_via_mcp`; Claude Code — `test_claude_code_self_development_via_mcp`.

## 5. Ручная проверка программы

`python main.py` (или контур Development: `python tools/contours.py dev-run`). Сценарии — в
`ДОКУМЕНТАЦИЯ.md` §21 и `docs/SELF_DEVELOPMENT.md`.
