# План тестирования

Стратегия — [ADR 0010](architecture/adr/0010-testing-strategy.md).

## Запуск
```powershell
.venv\Scripts\python.exe -m pytest                     # всё, включая компиляцию LaTeX (нужен интернет при первом запуске Tectonic)
.venv\Scripts\python.exe -m pytest -m "not network"    # как в CI
.venv\Scripts\python.exe -m pytest -m "not slow"       # быстрый прогон (~15 с)
.venv\Scripts\python.exe tools\contours.py test        # то же через механизм контуров
.venv\Scripts\python.exe tools\verify.py tests --scope full   # проверка перед публикацией (DKP-INFRA-005)
```
Успех определяется кодом завершения pytest и отчётом JUnit (без failures, errors и xpassed), а не
последней строкой вывода. Публикация — только `tools/verify.py publish` (AGENTS.md §5).

## Состав (Phase 0)

| Файл | Что проверяет |
|------|---------------|
| `tests/samples.py` | генераторы синтетических документов: TXT, DOCX (python-docx), HTML, RTF (ручной `\uN`), ODT (ручной zip), FB2, EPUB 3, PDF, TeX. Строки: русский, иврит, математика, эмодзи вне BMP, CJK, смешанные строки |
| `tests/conftest.py` | изолированный профиль, offscreen Qt, шрифты, заглушки модальных окон, фикстуры `app` и `main_window` |
| `test_io_text.py` | кодировки UTF-8, UTF-8-BOM, UTF-16, CP1251 × переводы строк CRLF/LF; UTF-16 без BOM; распознавание текста; `is_document`, `can_write` |
| `test_io_rich.py` | чтение DOCX, ODT, RTF, HTML (Unicode, полужирный, таблицы); 16 перекрёстных преобразований с правкой; валидность пакета DOCX; экспорт в TXT и PDF; KL-001, KL-002 (strict xfail) |
| `test_io_books.py` | FB2 и EPUB: текст, метаданные, главы; 6 преобразований FB2/EPUB → EPUB/FB2/FBZ; структура EPUB; CBZ |
| `test_core.py` | изолированный профиль; история версий (запись, дедупликация, слияние автосохранений, удаление); перевод интерфейса; разбор диапазонов страниц |
| `test_app_smoke.py` | главное окно: выбор вкладки для 9 форматов; правка → сохранение → история → повторное открытие для TXT, DOCX, ODT, RTF, HTML, TeX; редактирование книг; «Сохранить как»; DOC → DOCX; экспорт в PDF; изображение как PDF; несуществующий файл |
| `test_pdf.py` | поиск (латиница, кириллица, регистр); поворот, вставка, удаление, перемещение страниц; выделение и текстовые аннотации; отмена и повтор; пароли (KL-004), сохранение шифрования (KL-006), защищённая копия (KL-007), сжатая копия; цифровая подпись и проверка; PDF → DOCX |
| `test_latex.py` | определение главного файла; компиляция Tectonic + SyncTeX (`slow`, `network`) |
| `test_contours.py` | механизм контуров не импортирует приложение; статус; выбор тега |

## Состав (Phase 1)

| Файл | Что проверяет |
|------|---------------|
| `tests/core/test_events.py` | шина событий: шаблоны подписки, изоляция ошибок подписчиков, потокобезопасность |
| `tests/core/test_commands.py` | реестр команд: схемы, контекст, разрешения, отмена, журнал без содержимого |
| `tests/core/test_formats.py` | реестр форматов: сигнатуры, неверное расширение, приоритеты; генерация FORMAT_REGISTRY |
| `tests/core/test_handlers.py`, `test_handler_isolation.py` | реестр обработчиков; новый формат и студия без правки окна; сбой обработчика → следующий |
| `tests/core/test_tabs.py` | протокол вкладки для 5 видов; действия по возможностям; событие `tab.activated` |
| `tests/core/test_menu_commands.py`, `test_palette.py` | каждый пункт меню — команда; палитра: фильтр, выполнение, отображение |
| `tests/core/test_permissions.py` | права агентов, описания инструментов (MCP), подтверждения |
| `tests/core/test_platform.py` | слой платформы; нет `windll`/`APPDATA`/`WINDIR` вне него |
| `tests/core/test_workspace.py` | панели, журнал, сеанс |
| `tests/core/test_project.py` | модель проекта: схема, миграции, целостность, атомарное сохранение |
| `tests/core/test_pdfengine.py` | граница MuPDF; в главном окне нет MuPDF |
| `tests/core/test_contextual_toolbars.py` | контекстные панели студий: переключение по вкладке, новая студия, настройки, полноэкранный режим |
| `test_i18n_he.py` | интерфейс на иврите, RTL, цепочка резервных языков |
| `test_safe_save.py` | атомарная запись всех писателей; сбой не портит оригинал |
| `test_protocol_documents.py` | документы протоколов Дикенократии: Markdown (LF/CRLF/BOM), LaTeX, DOCX с RTL; открытие ничего не меняет и не создаёт |
| `test_license.py` | LICENSE — официальный текст; SPDX-заголовки; метаданные; уведомления «О программе» |
| `test_specifications.py` | оригиналы ТЗ не изменены и не продублированы |
| `test_verify.py`, `test_secret_scan.py`, `test_handoff_package.py`, `test_backup.py`, `test_project_state.py` | инструменты: проверка и публикация, сканирование содержимого (включая zip), пакеты из коммита, резервы, состояние проекта |

Итог прогона, производительность и ручная проверка Phase 1 — в
[reports/PHASE_1_REPORT.md](reports/PHASE_1_REPORT.md).

## Производительность
```powershell
.venv\Scripts\python.exe tools\perf_check.py --runs 5      # сравнение со Stable (.stable)
```
Замеряется процесс целиком, импорт, создание окна, открытие PDF на 100 страниц и DOCX примерно на
50 страниц. Сравниваются медианы. Порог — 15 % и не меньше 50 мс.

## Снимки интерфейса (визуальная проверка)
```powershell
.venv\Scripts\python.exe tools\ui_snapshots.py <папка> --lang ru    # также en, he
```
Снимки окна offscreen: стартовый экран, панели студии PDF, DOCX с ивритом, Markdown- и
LaTeX-протоколы, читалка, палитра команд, «О программе». Пункты, требующие настоящего экрана, — ниже.

## Документы протоколов Дикенократии
```powershell
.venv\Scripts\python.exe tools\check_documents.py <клон World>\Dikenocracy --report отчёт.md
```
См. [PROTOCOL_DOCUMENTS.md](PROTOCOL_DOCUMENTS.md).

## Ручная проверка перед стабильным тегом (KL-014)
Не автоматизировано. Проверять по списку перед каждым тегом `vX.Y.Z`:
1. Запуск через `DKPReadEditor.bat` и ярлык; окно и тема.
2. Перетаскивание файла в окно.
3. Печать (PDF и документ) — диалог открывается, предпросмотр корректен.
4. Чтение вслух.
5. Рисование и вставка собственноручной подписи; цифровая подпись через диалог.
6. Настройки: тема, язык, шрифт; перезапуск.
7. Экспорт изображений и разделение PDF через диалоги.

## Будущие этапы
* Phase 1 выполнено: юнит-тесты ядра, тест «меню ↔ реестр команд», восстановление сеанса, CI на
  Linux, замер производительности (`tools/perf_check.py`).
* Phase 2: тесты MCP-сервера и агентов; автоматизация части ручного чек-листа (печать в PDF-принтер,
  перетаскивание через события Qt).
