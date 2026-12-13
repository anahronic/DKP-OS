# R1-ОТЧЁТ: DKP Graphics Studio v0.1.1 (этап R1)

## Исходная точка (R1 §«Исходная точка»)
- v0.1.0 ZIP: SHA-256 **f4c6d7470caf47727b78745cecf765af547b824ec8d4ceb66e3b9916d7af0ad4** — сверен, оригинал сохранён в download/ (не изменялся).
- Актуальная база dkp-os (проверено `git fetch`): **c8a488adbe0675187affa7bfb1ab1df026f92c7f** (origin/main, release v1.5.0 — та же база, что и патч v0.1.0).
- Модуль dkpgraphics: ветка main, коммиты R1: `5244b30` (R1.3+R1.2 ядро), `39bd860` (R1.1/R1.2 оболочка), `aeef85a` (R1.4). Полный SHA модуля (HEAD): см. SHA256SUMS (коммит `aeef85a…`).
- Интеграционная ветка dkp-os: `graphics-studio-r1-clean` — ОДИН чистый коммит поверх c8a488a; патч: `integration-dkpos-r1.patch` (git format-patch; `git apply --check` на чистой базе — OK).
- Изменения R1 — отдельными коммитами (3 коммита модуля по разделам R1.2/1.3/1.4 + 1 коммит ветки dkp-os).

## R1.1 Запуск и регистрация — ДЕФЕКТЫ v0.1.0 → исправления

| Дефект v0.1.0 | Воспроизведение на старой | Фикс-коммит | Проверка на новой |
| --- | --- | --- | --- |
| Патч разрывал конструктор MainWindow (context_bars и далее — после `return` внутри `@property graphics`) | `git checkout graphics-studio` (v0.1.0): вставка после `self.pdf = PdfStudio(self)` превращает продолжение `__init__` в тело property | ветка `graphics-studio-r1-clean`: свойство `graphics` на уровне класса (после `cur`/`ctab`), `__init__` не тронут | `test_real_mainwindow_constructs`: реальное MainWindow строится, context_bars/pdf/graphics ≠ None |
| 220 посторонних изменений режима файлов | `git diff main` старой ветки: 220 строк `old mode 100644 => 100755` | новая ветка с `core.fileMode false` | `git diff main --summary` пуст; mode changes = 0; `git apply --check` OK |
| Относительный импорт `..core` из подпакета студии разрешался в `studios.core` (неизвестные форматы dkpg/psd/… упали бы при регистрации) | старая студия: `from ..core.handlers import Handler` → ModuleNotFoundError `dkpreadeditor.studios.core`; форматы dkpg/psd/ora/ico/tga вообще не были известны реестру → ValueError при регистрации | абсолютные импорты + `FormatRegistry.register(FormatInfo(...))` (dkpg/psd/psb/ora/ico/tga, контентные снифферы priority=100 — опережают generic-zip) | `test_graphics_edit_registered_once`, `test_new_formats_registered`, `test_dkpg_opens_graphics_tab`; PNG/DKPG → graphics.edit |
| Диагностика недоступного модуля | v0.1.0: исключение глоталось молча | журнал + `module_status()`; оболочка работает как раньше | `test_broken_module_diagnostics` (подпроцесс: сломанный dkpgraphics → graphics.edit не регистрируется, статус с ошибкой) |

PDF и текст: регрессии нет — `test_pdf_and_text_regression` (PDF → DocumentTab, TXT → TextDocTab).

## R1.2 Основное окно
- Рабочая область — `GraphicsWorkspace` (одна и та же в автономном окне и во вкладке); вкладка `GraphicsTab` — TabProtocol: tab_kind="graphics", path, modified, title, save/save_as (bool), undo/redo, zoom/set_zoom, close_document, сигналы modifiedChanged/statusChanged; контракты оболочки: status_text, current_page, can_undo/can_redo, export_pdf.
- Штатная инфраструктура: вкладки `win.tabs`, реестр команд (HandlerRegistry), Ctrl+S/Ctrl+Z/Ctrl+Shift+Z через `ctab` (isinstance расширен GraphicsTab), закрытие вкладок с Save/Discard/Cancel, недавние файлы, автосейв-таймер вкладки.
- `test_two_documents_workflow`: два одноимённых PNG из разных каталогов → разные recovery_id, независимые штрихи/сохранения; переключение вкладок; Ctrl+Z/Ctrl+S обоих; пиксели и пути обоих файлов проверены.
- `test_close_flows_save_discard_cancel`: отмена оставляет вкладку с полным содержимым; сохранение пишет файл; отказ очищает копию.
- Скриншот со вкладками: тест сохраняет `/tmp/dkp-shell-tabs.png` (в поставке: demo/shell-tabs.png). Принадлежность виджета: `test_tab_belongs_to_main_window` (tab.window() is MainWindow).

## R1.3 Сохранение и аварийные копии
| Дефект v0.1.0 | Фикс | Проверка |
| --- | --- | --- |
| `save_document` оставлял dirty=True | dirty=False + engine.mark_saved() при записи без правок | `test_save_marks_clean_and_path` |
| автосейв подменял saved_path | `write_project` (снимок, состояние не меняет) отделён от `save_document` | `test_snapshot_keeps_state` |

- Правка во время записи → редакция остаётся изменённой (маркер `edit_serial`): `test_edit_during_save_stays_dirty`.
- Отказ записи (ошибка ДО замены): прежний файл полностью читаем, путь/правки сохранены, повтор успешен: `test_write_failure_keeps_previous`; симлинк-цель отклоняется (`test_symlink_target_refused` — контракт core.safefile QA-001-001: mkdtemp в каталоге цели + os.replace).
- Аварийные копии: ключ — устойчивый `recovery_id` (UUID, переживает переоткрытие), НЕ имя файла → одноимённые независимы (`test_same_name_independent`); хранят основной путь, dirty, счётчик правок и undo-историю (pickle); безымянные покрываются (`test_unnamed_doc_recovered`).
- SIGKILL отдельного процесса после подтверждённой записи копий → новый процесс восстанавливает оба документа и продолжает редактирование: `test_sigkill_separate_process`.
- Моменты очистки: успешное сохранение и отказ от правок — копия удаляется; отмена закрытия — сохраняется (см. тесты + код RecoveryManager.clear_for).

## R1.4 Реестр и измерения
- **Единственный источник**: `registry/registry.json` (108 записей; **92 подтверждено / 12 в разработке / 2 запланировано / 2 заблокировано**); FEATURE_REGISTRY.md генерируется; тест сверяет автосчёт, метаданные каждой подтверждённой позиции (тест/утверждение/вход/результат) и существование тестов в наборе; дефект v0.1.0 (91 маркер в строках против 92 в отчёте) воспроизведён и устранён машинным счётом. API-only позиции помечены `[API]`; незакрытые — с критериями закрытия.
- PSD разведён: **импорт слоёв** (psd-tools; PSD-IMP) / **плоский композит** (собственный writer, проверен psd-tools-ридером; PSD-FLAT) / **редактируемый экспорт** (PSD-EDIT — задача; обменный путь .dkpg/ORA). Независимый читатель на проекте «текст+маска+2 растра»: `test_flat_export_independent_reader`.
- Потери при экспорте: перечень пользователю ДО записи (`get_lossy_report` + подтверждение в `export_lossy`).
- p95 (событие ввода → показ холста): среда 4 vCPU/RAM ~4 ГБ (cgroup), БЕЗ GPU, offscreen, ОС Alibaba Cloud Linux; конфигурация: холст 3840×2160, 30 слоёв (достигнутая: слои 640×360 + активный 1600×900; целевая — `--target`: 30×3840×2160), прогрев 10, событий 120: **p50 3285.7 мс, p95 3408.6 мс, пик RSS 223 МБ**; сырые замеры — `benchmarks/p95_raw_achieved.json`. Бюджет памяти QA-среды (~2 ГБ/процесс) не позволяет полноразмерные 30×4K-слои: целевая нагрузка — `python scripts/measure_p95.py --target` (машина ≥8 ГБ). Базовые данные v0.1.0 (7 слоёв 4K рендер 5.07 с; штамп 0.14 мс; пакет 100×64×64=0.13 с) сохранены в benchmarks/ для сравнения: рост числа слоёв 7→30 увеличил стоимость события (плотная модель слоёв, KNOWN_ISSUES №1 — тайловый кэш следующий).

## A1–A8 (Linux; привязка к SHA: модуль `aeef85a`, ветка dkp-os `graphics-studio-r1-clean`)
| Проверка | Статус | Где |
| --- | --- | --- |
| A1 чистая установка + запуск DKP-OS; регистрация; PDF/текст | ✅ Linux | test_shell_r1 (реальное MainWindow) |
| A2 сквозное редактирование (PNG→слой→мазок→DKPG→автосейв→мазок→Ctrl+S→перезапуск) | ✅ | `test_A2_end_to_end` (SHA PNG прежний; оба мазка; копия очищена) |
| A3 два одноимённых из разных каталогов | ✅ | `test_two_documents_workflow` + recovery-ID |
| A4 авария (безымянный + сохранённый, SIGKILL после копий) | ✅ | `test_sigkill_separate_process` |
| A5 отказ записи | ✅ | `test_write_failure_keeps_previous` |
| A6 закрытие/отмена | ✅ | `test_close_flows_save_discard_cancel` |
| A7 совместимость с v0.1.0 (poster.dkpg) | ✅ | `test_A7_compat_v010_project` |
| A8 повторный прогон из поставки | ✅ Linux (все тесты, см. ИНСТРУКЦИИ); **Windows — ОТКРЫТЫЙ ПУНКТ** (среда разработки — Linux; CI-matrix windows настроен; ручная приёмка на чистой Windows — за владельцем/Claude) |

## Решения за владельцем
1. Слить ветку `graphics-studio-r1-clean` в dkp-os (`git am integration-dkpos-r1.patch`, база c8a488a).
2. Windows-приёмка A1–A8 (команды — ИНСТРУКЦИИ_R1.md; среда разработки — Linux).
3. Утвердить p95-бюджет на целевом железе (замер `--target`).
