# Архитектура DKP OS

> **Миссия.** DKP OS — бесплатная свободная универсальная вычислительная среда, в которой
> инструменты, данные, ИИ и вычислительные ресурсы работают как части одной системы. Это первый
> практический шаг к Дикенократии (см. [MANIFESTO.md](MANIFESTO.md)). Принципы манифеста —
> обязательные ограничения каждого решения ([ADR 0009](docs/architecture/adr/0009-mission-constraints.md)).

Документ состоит из четырёх частей:
* **Часть A** — исходная архитектура DKPReadEditor 1.4.1 (аудит Phase 0, baseline); сохраняется как
  историческая точка отсчёта;
* **Часть B** — целевая архитектура, утверждённая в ТЗ и ADR;
* **Часть C** — фактическая архитектура после Phase 1 (на проверке, DKP-QA-001 / DKP-ARCH-001);
* **Часть D** — подключаемые подсистемы DKP-CE и DKP-ACE (предложение, DKP-ARCH-002).

Статус реализации частей B: [PROJECT_STATE.md](PROJECT_STATE.md), [MASTER_ROADMAP.md](MASTER_ROADMAP.md).

---

## Часть A. Исходная архитектура 1.4.1 (аудит Phase 0)

### Стек
Python 3.12, PySide6 6.11 (Qt 6), PyMuPDF 1.28, pyHanko, python-docx, lxml, olefile, Pillow,
cryptography, Tectonic (внешний процесс). Основная платформа — Windows 10/11 x64.

### Запуск
`DKPReadEditor.lnk` / `DKPReadEditor.bat` → `tools/contours.py stable-run` → Stable (`.stable/main.py`)
или рабочая копия → `main.py` (QApplication, тема, перевод) → `MainWindow`.

### Модули (`dkpreadeditor/`, ~14,8 тыс. строк)

| Модуль | Строк | Ответственность |
|--------|------:|-----------------|
| `mainwindow.py` | 2079 | главное окно: меню, панели, вкладки, **выбор обработчика по расширению** (`open_path`), сохранение, операции PDF (страницы, подпись, защита, экспорт), автосохранение, история, TTS, справка |
| `officeio.py` | 2564 | чтение/запись DOCX, ODT, RTF, HTML, DOC (чтение), простого текста; модель `QTextDocument`; печать и экспорт PDF; PDF → модель документа |
| `texttab.py` | 1923 | вкладка документа/текста: `RichEdit`, `PlainEdit`, линейка, форматирование, таблицы, поиск и замена, сохранение |
| `latextab.py` | 1480 | вкладка LaTeX: редактор с подсветкой и автодополнением, проект из нескольких файлов, компиляция (Tectonic/latexmk/pdflatex…), SyncTeX, предпросмотр PDF |
| `canvas.py` | 988 | холст страниц PDF: отрисовка, выделение текста, инструменты аннотаций, поля форм |
| `dialogs.py` | 921 | диалоги: подпись, сертификаты, проверка подписей, свойства, защита, настройки, экспорт |
| `lang_en.py` | 890 | словарь английского перевода |
| `bookio.py` | 885 | чтение/запись EPUB, FB2/FBZ; MOBI/AZW3/CBZ через MuPDF |
| `doctab.py` | 741 | вкладка PDF: документ PyMuPDF, масштаб, миниатюры, оглавление, панели, отмена (снимки), операции со страницами, поиск, сохранение |
| `booktab.py` | 668 | читалка книг: темы, шрифты, оглавление, закладки |
| `theme.py` | 445 | светлая/тёмная тема, шрифт интерфейса |
| `toolbars.py` | 289 | реестр панелей инструментов по видам (`pdf.main`, `rich`, `plain`, `latex`, `book`…): скрытие и настройка |
| `digsig.py` | 273 | цифровая подпись PDF (pyHanko), самоподписанные сертификаты, проверка |
| `history.py` | 271 | история версий файлов (SQLite `.dkp-history.sqlite`), окно истории и отката |
| `prefs.py` | 198 | окно настроек |
| `utils.py` | 110 | пути данных, шрифт, `settings()`, разбор диапазонов страниц |
| `i18n.py` | 64 | `_t()`: исходный язык — русский, перевод по словарю |
| `profile.py` | 37 | **(Phase 0)** изолированный профиль `DKP_PROFILE_DIR` (ADR 0005) |

### Поток «открыть → изменить → сохранить»
```
MainWindow.open_path(path)
  ├─ .tex/.sty/.bib…        → LatexTab.open_file          (latextab)
  ├─ bookio.is_book         → BookTab (читалка)           (booktab, bookio)
  ├─ officeio.is_document   → TextDocTab.open_file        (texttab, officeio / bookio)
  └─ иначе fitz.open        → DocumentTab (PDF; XPS, изображения и т.п. — через convert_to_pdf)
Сохранение: MainWindow.save → tab.save / DocumentTab.save_to → history.record("save")
Автосохранение: таймер MainWindow → autosave_tab → history.record("auto")
```

### Хранение данных
* Настройки — `QSettings("DKPReadEditor")` (реестр) или `<DKP_PROFILE_DIR>/settings.ini`.
* Данные — `%APPDATA%\DKPReadEditor` (подписи, сертификаты, тема, Tectonic) или `<DKP_PROFILE_DIR>/data`.
* История версий — `.dkp-history.sqlite` в папке проекта (рядом с документом).

### Архитектурные ограничения (что мешает развитию)
1. `MainWindow` знает о каждом типе вкладки (`isinstance`, свойства `cur`/`ctab`) и содержит логику
   PDF. Новый формат требует правки центрального класса (нарушает ТЗ §6 «без изменения ядра»).
2. Нет реестра форматов: распознавание только по расширению и пробному `fitz.open`.
3. Действия — слоты окна. Нет единого механизма команд для интерфейса, скриптов и ИИ.
4. Нет шины событий: модули связаны прямыми вызовами (`self.main.update_actions()`).
5. Зависимость от Windows в путях, шрифтах и запуске (KL-009).
6. Прямые вызовы PyMuPDF разбросаны по 9 модулям (ADR 0007).

---

## Часть B. Целевая архитектура

### Слои
```
┌──────────────────────────────────────────────────────────────────────────┐
│ DKP Shell (Qt): окно, вкладки, док-панели, палитра команд, контекстные     │
│ панели, инспектор, журнал, фоновые задачи, рабочие пространства            │
├──────────────────────────────────────────────────────────────────────────┤
│ Студии (обработчики объектов)                                              │
│  Document · PDF · LaTeX · Books · Code(2) · Media(3) · Audio/Video(4) ·    │
│  Image/Vector/Animation(5) · 3D/Engineering/Science/Data(6) · Web · System │
├────────────────────────────┬─────────────────────────────────────────────┤
│ DKP Core                   │ AI Hub (Phase 2)                             │
│  реестр команд  (ADR 0003) │  MCP-сервер приложения: отфильтрованные      │
│  шина событий              │  команды; агенты Claude Code / Codex /       │
│  реестр форматов           │  локальные модели; подтверждения, журнал     │
│  реестр обработчиков       ├─────────────────────────────────────────────┤
│  проекты и рабочие простр. │ Адаптеры движков (ADR 0002)                  │
│  история / undo / журнал   │  FFmpeg · MLT · Blender · LibreOffice ·      │
│  разрешения                │  FreeCAD · KiCad · … (библиотека / процесс)  │
├────────────────────────────┴─────────────────────────────────────────────┤
│ Слой платформы: пути, шрифты, процессы, интеграция с ОС (Windows/Linux/   │
│ macOS) · профиль (profile.py) · песочницы обработчиков                     │
├──────────────────────────────────────────────────────────────────────────┤
│ DKP Runtime (Phase 8): контейнеры, Wine/Proton, QEMU/KVM, Waydroid, WASM   │
│ DKP OS (Phase 9): Linux + DKP Shell (ADR 0004)                             │
└──────────────────────────────────────────────────────────────────────────┘
```

### Ключевые механизмы
* **Реестр команд** ([ADR 0003](docs/architecture/adr/0003-command-registry.md)) — единственный путь выполнения
  действий для интерфейса, клавиш, скриптов, ИИ и плагинов. У команды есть схемы параметров и
  результата, требования к контексту и разрешениям, признаки отмены, журнал.
* **Шина событий** — слабая связь модулей: `document.opened`, `document.saved`, `tab.activated`,
  `command.executed` и т.д. Подписчики не знают об издателях.
* **Реестр форматов** — описание формата: расширения, MIME, сигнатуры, категория и отдельно по
  каждой возможности — распознавание, чтение, просмотр, редактирование, создание, конвертация,
  экспорт, исполнение, сохранение без потерь. Распознавание по сигнатуре, затем по расширению и
  содержимому. Возможность не заявляется, если реализовано только распознавание (ТЗ §6).
* **Реестр обработчиков** — студии регистрируют, какие форматы и с каким приоритетом открывают.
  `MainWindow` не знает конкретных типов вкладок. Новый формат подключается без правки ядра.
* **Единая модель вкладки** — общий протокол: путь, заголовок, признак изменения, сохранение,
  закрытие, вид панели инструментов, строка состояния, контекст для команд.
* **Контексты и профили** — контуры Stable / Development / Testing и изолированные профили
  ([ADR 0005](docs/architecture/adr/0005-stable-development-testing.md)).
* **Движки** — Universal Engine Adapter ([ADR 0012](docs/architecture/adr/0012-universal-engine-adapter.md), концептуально):
  реестры движков и проверенных возможностей, Engine Supervisor (время, ресурсы, отмена, зависания,
  аварии, ограниченный вывод, журнал), неизменяемые JobSpec, безопасная публикация (`core/safefile.py`),
  изоляция нативных движков процессами; все операции — через реестр команд. Тяжёлая работа — в
  нативных библиотеках или отдельных процессах с узким API
  ([ADR 0001](docs/architecture/adr/0001-python-qt-core.md), [ADR 0002](docs/architecture/adr/0002-integrate-existing-engines.md)).

### Целевая структура пакета (вводится в Phase 1 постепенно, с сохранением поведения)
```
dkpreadeditor/
  core/        commands.py  events.py  formats.py  handlers.py  tabs.py  permissions.py  platform.py
  shell/       mainwindow.py  palette.py  workspace.py  toolbars.py  …
  studios/     pdf/  document/  latex/  books/
  io/          officeio.py  bookio.py  pdf backend (ADR 0007)
```
Имя пакета `dkpreadeditor` сохраняется ради обратной совместимости. Переименование в `dkp` будет
отдельным решением.

### Безопасность и ИИ
См. [SECURITY_MODEL.md](docs/SECURITY_MODEL.md) и [AI_INTEGRATION.md](docs/AI_INTEGRATION.md). Кратко:
* содержимое документов никогда не трактуется как инструкции;
* агенты не получают административных прав и доступа ко всей файловой системе;
* опасные команды требуют подтверждения;
* все действия агентов журналируются и отменяемы, где это возможно.

---

## Часть C. Фактическая архитектура после Phase 1

Состояние ветки `phase-1-foundation` (DKP-DEV-001, статус UNDER_REVIEW). Подробности подключения —
[docs/PLUGIN_API.md](docs/PLUGIN_API.md).

### Пакеты
```
dkpreadeditor/
  core/         без Qt: events · commands (+schema) · formats · handlers · tabs · permissions ·
                platform · project · safefile · autosave (сроки, S-15) · recovery (черновики) ·
                diskstate (версия файла на диске: внешние изменения) · jsonframes (кадры Content-Length для LSP и DAP) · components (внешние компоненты отдельного процесса) ·
                контракты ядра v1 (2M, ADR-0017): api (версии контрактов) · storage (пространства имён данных) ·
                audit (журнал аудита с цепочкой хешей) · grants (гранты: ресурс, срок, отзыв) · tasks (планировщик
                задач) · processes (деревья дочерних процессов, восстановление после аварии) · git (служба Git,
                worktree) · workspaces (рабочие области) · plugins (манифест модуля) · host (HostServices) ·
                redaction (скрытие секретов и содержимого) · secrets (хранилище секретов ОС — 2I) · devtask (задача разработки: ветка, задание агенту,
                тесты — 2J) · devstate (состояние разработки из PROJECT_STATE.json, ADR, передач, проверок — 2K)
  shell/        commands_ui (меню ↔ команды) · palette · workspace (панели, журнал, сеанс) ·
                contextual (контекстные панели студий) · autosave_ui (счётчик, автосохранение, восстановление) ·
                diskwatch (сверка открытых файлов с диском) · host (подключение служб ядра: диспетчер в поток
                интерфейса, аудит, рабочие области, учёт процессов QProcess)
  studios/      __init__ (регистрация встроенных обработчиков) · pdf/ (files, pages, signing,
                annotations, export, toolbars) · code/ (Code Studio: tab, editor, highlighter,
                languages, diff, search — ADR-0013; lsp — клиент языковых серверов, problems — панель; folding и editing —
                сворачивание блоков и мультикурсор) · terminal/ (pty, vt, view, панель — ADR-0014) ·
                git/ (repo — совместимость, служба перенесена в core/git.py; panel — панель «Git») · debug/ (dap — сеанс DAP, адаптер — отдельный процесс; panel — панель «Отладка») ·
                devtask/ (задача разработки в отдельной рабочей копии — 2J, docs/SELF_DEVELOPMENT.md;
                panel — панель управления разработкой, 2K)
  agents/       ИИ-агенты (ADR-0015): events (события без поставщика) · claude (адаптер CLI) ·
                approval_server (MCP-сервер подтверждений, отдельный процесс) · bridge (локальный мост) ·
                run (ход агента, QProcess) · changes (предпросмотр, изменения, отмена) · panel · mcp_server (MCP-сервер инструментов DKP OS, отдельный процесс) · tools (исполнение инструментов: права, подтверждение, аудит — ADR-0016)
  pdfengine.py  фасад PyMuPDF (ADR-0007)
  mainwindow.py оболочка: окно, меню, общая панель, вкладки, история/автосохранение, справка (~1600 строк)
  doctab, canvas, dialogs, digsig — вкладка и холст PDF; texttab, officeio — документы и текст;
  latextab — LaTeX; booktab, bookio — книги; history, prefs, theme, i18n, lang_en, lang_he, utils, profile
```

### Поток «открыть → изменить → сохранить»
```
MainWindow.open_path(path)
  → core.handlers.REGISTRY.open(window, path)
      → core.formats.REGISTRY.detect(path)          сигнатура → расширение → текст → содержимое
      → обработчики формата по приоритету, затем запасной; сбой → следующий (1.17)
          latex.edit → LatexTab · book.read → BookTab · document.edit → TextDocTab ·
          pdf.view → window.pdf.open_view → DocumentTab
      → событие document.opened
  вкладка соблюдает core.tabs.TabProtocol (tab_kind, path, modified, title, возможности)
  смена вкладки → tab.activated, контекстные панели по tab_kind (1.8), действия по возможностям
Сохранение: команда file.save → вкладка (атомарная запись, 1.18) → история версий
Открытие не создаёт файлов рядом с документом: версия «при открытии» пишется при первом сохранении (D-034)
```

### Команды и интерфейс
* 73+ действия меню — команды реестра (`docs/COMMANDS.md`). Меню, клавиши, палитра (Ctrl+Shift+P),
  скрипты и агенты вызывают одну реализацию.
* Права агентов: по умолчанию агенту ничего не видно; описания инструментов в форме MCP (1.13).
* Контексты команд: `tab.any`, `tab.pdf`, `tab.document`, `tab.paged`, `tab.replace`.

### Границы, которые проверяются тестами
| Граница | Тест |
|---------|------|
| PyMuPDF импортируется только в `pdfengine.py`; объекты MuPDF — только в `MUPDF_STUDIOS`; в `mainwindow.py` MuPDF нет | `tests/core/test_pdfengine.py` |
| Каждый пункт меню — команда | `tests/core/test_menu_commands.py` |
| Новый формат и студия — без правки главного окна | `tests/core/test_handlers.py` |
| Панель новой студии — без правки главного окна | `tests/core/test_contextual_toolbars.py` |
| Вне `core/platform.py` нет `windll`, `APPDATA`, `WINDIR` | `tests/core/test_platform.py` |
| Все писатели атомарны | `tests/test_safe_save.py` |
| Документы протоколов не изменяются при открытии | `tests/test_protocol_documents.py` |

### Хранение данных
* Настройки и данные — как в 1.4.1 (`QSettings`, `%APPDATA%\DKPReadEditor`) или изолированный профиль
  `DKP_PROFILE_DIR` (контуры Development и Testing).
* Сеанс и раскладка панелей — в настройках (1.12); восстановление сеанса по умолчанию выключено.
* Манифест проекта `dkp-project.json` (схема 1, миграции, хеш целостности) — `core/project.py`,
  `docs/PROJECT_FORMAT.md`; в интерфейсе пока не используется.
* История версий — `.dkp-history.sqlite` в папке проекта, создаётся при первом сохранении.
* Автосохранение (S-15): раз в секунду читаются только флаги «изменён»; срок — от первого изменения;
  как сохранить, решает студия (`MainWindow.autosave_result`). Черновики восстановления —
  `<данные>/recovery/<сеанс>/`; сеанс держит `QLockFile`, каталоги неработающих сеансов предлагаются к
  восстановлению; при нормальном выходе каталог удаляется.

### Что осталось от ограничений части A
| Ограничение 1.4.1 | Состояние |
|-------------------|-----------|
| 1. `MainWindow` знает типы вкладок и логику PDF | открытие — через реестры; PDF — в студии; `cur`/`ctab` и инструменты аннотаций остаются в окне (KL-016) |
| 2. Нет реестра форматов | есть (1.3) |
| 3. Действия — слоты окна | команды реестра (1.6) |
| 4. Нет шины событий | есть (1.1) |
| 5. Зависимость от Windows | слой платформы (1.10), CI на Linux |
| 6. PyMuPDF в 9 модулях | фасад и проверяемая граница (1.14, 1.7) |

## Часть D. Подключаемые подсистемы DKP-CE и DKP-ACE (предложение, DKP-ARCH-002)

Архитектурное согласование по заданию координатора S-18 (D-058). Статус — **PROPOSED**: до решения
координатора ничего не интегрировано и дорожная карта не изменена. DKP-OS полностью работает без CE
и ACE; подсистемы получают инфраструктуру хоста через `HostServices`.

* [Обзор реализации DKP-CE v0.1.0](docs/architecture/integration/DKP_CE_ARCHITECTURE_REVIEW.md)
* [Контракты служб ядра (17 служб, тесты CT-*)](docs/architecture/integration/DKP_CORE_CONTRACTS.md)
* [Матрица интеграции](docs/architecture/integration/DKP_INTEGRATION_MATRIX.md)
* DKP Court (2Q): [открытые задачи и порядок выполнения](docs/architecture/integration/DKP_COURT_OPEN_ISSUES.md) — код поставщика и его тесты только в изолированной среде, данные законодательства отдельно от кода
* [План интеграции CE](docs/architecture/integration/DKP_CE_INTEGRATION_PLAN.md),
  [план интеграции ACE](docs/architecture/integration/DKP_ACE_INTEGRATION_PLAN.md)
* [Изменения дорожной карты A/B/C](docs/architecture/integration/ROADMAP_ADJUSTMENTS.md)
* [Требования совместимости к DKP-CE — основа интеграционного чек-листа](docs/architecture/integration/ZAI_COMPATIBILITY_REQUIREMENTS.md)
* DKP-CE v0.2.0 (S-19, D-061): [изменения и их влияние](docs/architecture/integration/DKP_CE_V020_DELTA_REVIEW.md),
  [исходный артефакт](docs/architecture/integration/DKP_CE_SOURCE_ARTIFACTS.md),
  [открытые задачи](docs/architecture/integration/DKP_CE_OPEN_ISSUES.md). Фасад `HostServices` и подфаза 2M
  одобрены координатором; интеграция CE — после основной дорожной карты и решения владельца.
