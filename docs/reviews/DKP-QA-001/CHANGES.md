# DKP-QA-001 — изменения Phase 1 относительно Phase 0

Диапазон: `5910d547d25c37b01f58fa6e0d8135f0d23f084d` (`main`, передача Phase 0) →
`3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d` (проверяемый коммит). 26 коммитов, 149 файлов.

```powershell
git log --reverse --oneline 5910d54..3e22995
git diff --stat 5910d54..3e22995
```

## Код приложения
| Область | Что изменилось | Подзадача |
|---------|----------------|-----------|
| `dkpreadeditor/core/` (новое) | events, commands + schema, formats, handlers, tabs, permissions, platform, project | 1.1–1.5, 1.10, 1.13, 1.16 |
| `dkpreadeditor/shell/` (новое) | commands_ui, palette, workspace, contextual | 1.6, 1.8, 1.9, 1.12 |
| `dkpreadeditor/studios/` (новое) | регистрация обработчиков; студия PDF: files, pages, signing, annotations, export, toolbars | 1.4, 1.7, 1.8 |
| `dkpreadeditor/pdfengine.py` (новое) | фасад PyMuPDF | 1.14 |
| `mainwindow.py` | открытие через реестры; действия — команды; PDF-операции и панели — в студии; сервисы оболочки стали публичными (`refresh_tab_title`, `add_recent`, `init_project`); история версий без файлов при открытии | 1.4, 1.6, 1.7, 1.8, D-034 |
| `officeio.py`, `digsig.py`, `history.py`, `doctab.py`, `booktab.py`, `bookio.py` | атомарная запись; RTL в DOCX, ODT и RTF | 1.18, 1.11 |
| `latextab.py` | KL-020; Tectonic через слой платформы; предпросмотр через фасад PDF | BUG-008, 1.10, 1.14 |
| `i18n.py`, `lang_he.py`, `lang_en.py`, `main.py` | иврит, RTL, цепочка резервных языков; строки лицензии | 1.11, LIC-001 |
| `toolbars.py` | контекстные виды панелей и слушатели вместо жёстко заданных | 1.8 |
| `utils.py` | версия 1.5.0rc1, лицензия, уведомления «О программе» | 1.15, LIC-001 |
| все `.py`, `.bat`, `.ps1`, hook, workflow | SPDX-заголовки | LIC-001 |

## Изменения поведения, заметные пользователю
1. Файл с неверным расширением открывается по сигнатуре: например, PDF с именем `.txt`.
2. Сбой обработчика формата не роняет программу: файл открывает следующий обработчик.
3. Прерванное сохранение не портит существующий файл.
4. Открытие документа не создаёт `.dkp-history.sqlite`. Файл появляется при первом сохранении.
5. Направление RTL сохраняется в DOCX, ODT и RTF.
6. Интерфейс на иврите (частично) справа налево.
7. Палитра команд (Ctrl+Shift+P); панели «Файлы» и «Журнал»; восстановление сеанса (по умолчанию
   выключено).
8. Панели студии PDF видны только на PDF-вкладке; на стартовом экране PDF-инструменты скрыты.
9. «О программе» показывает лицензию AGPL-3.0-or-later, отсутствие гарантий и ссылки.

## Тесты, инструменты, инфраструктура
* Тесты: 123 → 377. Новые файлы перечислены в `docs/TEST_PLAN.md`, раздел «Состав (Phase 1)».
* Инструменты:
  * `verify.py` — проверка и публикация;
  * `secret_scan.py` — содержимое, включая zip;
  * `make_handoff_package.py` — пакет из коммита;
  * `backup.py`;
  * `project_state.py` (схема 2);
  * `check_documents.py`;
  * `perf_check.py`;
  * `ui_snapshots.py`;
  * `ci_annotate.py`;
  * `gen_docs.py`.
* CI: Windows и Linux; запуск через `verify.py`; аннотации упавших тестов.
* `.githooks/pre-push`, `.github/rulesets/` (правила включает владелец).

## Документация и управление
`docs/specifications/` (оригиналы ТЗ, D-031), MASTER_ROADMAP v1.3, PROJECT_STATE (схема 2),
DECISION_LOG D-021…D-034, ADR-0011, ARCHITECTURE (часть C), PLUGIN_API, PROTOCOL_DOCUMENTS,
PROJECT_FORMAT, RECOVERY, LICENSE, NOTICE.

## Зависимости
Не менялись (`requirements*.txt`, `constraints.txt`).
