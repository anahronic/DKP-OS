# DKP-QA-001 — требования Phase 1 и где они проверяются

Источники требований (оригиналы — `docs/specifications/`, реестр — INDEX.md):
* ТЗ §24 (Phase 1) и дополнение 1 §10 — S-01, S-02;
* Gate 1 генеральной дорожной карты — S-07, §4;
* задачи 1.1–1.19 рабочей редакции — MASTER_ROADMAP.md v1.3 §3;
* решения основателя 2026-12-01 — S-10;
* требования процесса — S-04 (Governance), S-09 (DKP-INFRA-001).

## Gate 1 (MASTER_ROADMAP_GPT §4)
| Требование | Проверка |
|------------|----------|
| Действующие обработчики подключаются через реестр | `tests/core/test_handlers.py::test_builtin_studios_cover_every_readable_format` и др.; `studios/__init__.py` |
| Новая тестовая команда или формат — без правки центральной диспетчеризации | `test_new_format_and_studio_without_mainwindow_changes`, `test_new_studio_toolbar_without_touching_main_window` |
| GUI использует команды | `tests/core/test_menu_commands.py` |
| Сохранение состояния и исходные тесты проверены | `tests/test_safe_save.py`, `tests/core/test_workspace.py`, `tests/core/test_project.py`; весь набор Phase 0 |

## Задачи Phase 1 (MASTER_ROADMAP.md §3)
| # | Критерий приёмки | Проверка |
|---|------------------|----------|
| 1.1 | ошибка подписчика не ломает издателя; потокобезопасность | `tests/core/test_events.py` |
| 1.2 | схемы, контекст, разрешения, отмена, журнал без содержимого | `tests/core/test_commands.py` |
| 1.3 | распознавание без расширения и при неверном; FORMAT_REGISTRY генерируется | `tests/core/test_formats.py` |
| 1.4 | новый формат и студия без правки `MainWindow` | `tests/core/test_handlers.py` |
| 1.5 | все типы вкладок соответствуют протоколу; действия по возможностям | `tests/core/test_tabs.py` |
| 1.6 | каждое действие меню — команда | `tests/core/test_menu_commands.py` |
| 1.7 | регрессия зелёная; нет `fitz.` в `mainwindow.py` | весь набор; `tests/core/test_pdfengine.py::test_main_window_has_no_mupdf_code` |
| 1.8 | переключение панелей при смене вкладки | `tests/core/test_contextual_toolbars.py` |
| 1.9 | контекстный фильтр; выполнение как из меню | `tests/core/test_palette.py` |
| 1.10 | нет `windll`/`APPDATA`/`WINDIR` вне слоя; CI Linux зелёный | `tests/core/test_platform.py`; CI |
| 1.11 | KL-001 исправлена; интерфейс на иврите RTL | `tests/test_io_rich.py`, `tests/test_i18n_he.py` |
| 1.12 | восстановление сеанса; раскладка сохраняется | `tests/core/test_workspace.py` |
| 1.13 | по умолчанию агенту ничего не видно | `tests/core/test_permissions.py` |
| 1.14 | PyMuPDF только в `pdfengine.py`; объекты MuPDF — в объявленных студиях | `tests/core/test_pdfengine.py` |
| 1.15 | всё зелёное локально и в CI; документы по факту | TEST_RESULTS.md; PHASE_1_REPORT.md |
| 1.16 | схема с версией и миграцией; ресурсы с ID и ссылками; сохранение и загрузка без потерь | `tests/core/test_project.py` |
| 1.17 | исключение обработчика не роняет оболочку; событие и журнал | `tests/core/test_handler_isolation.py` |
| 1.18 | все писатели атомарны; прерванное сохранение не портит оригинал | `tests/test_safe_save.py` |
| 1.19 | канонические тексты без потерь и без изменения файла | `tests/test_protocol_documents.py`; `docs/reports/PROTOCOL_DOCUMENTS_CHECK_2026-12-01.md` |

## Решения основателя 2026-12-01 (S-10)
| Требование | Проверка |
|------------|----------|
| LICENSE — официальный AGPL-3.0, SPDX в исходниках | `tests/test_license.py` |
| Оригиналы ТЗ в `docs/specifications/`, без изменений и копий | `tests/test_specifications.py` |
| Защита `main` не только локальным хуком | `.github/rulesets/`; `tests/test_verify.py::test_rulesets_match_ci_jobs`, `test_server_side_protection_report` |
| В `main` — только принятые изменения | `tests/test_verify.py::test_main_requires_acceptance_and_full_scope_without_skips` |
| Phase 1 → UNDER_REVIEW; не сливать с `main` | `PROJECT_STATE.json`; PR #1 — черновик |

## Требования процесса (S-09, DKP-INFRA-005)
| Требование | Проверка |
|------------|----------|
| Искусственный провал блокирует публикацию | `tests/test_verify.py::test_artificially_failing_test_blocks_publication` |
| Конвейер `pytest \| tail` не обманывает инструмент | `test_masked_pipeline_does_not_fool_the_tool` |
| Push проверяется по удалённому состоянию | `test_verified_commit_is_published_and_remote_checked` |
| HANDOFF собирается из коммита; содержимое проверяется | `tests/test_handoff_package.py`, `tests/test_secret_scan.py` |
