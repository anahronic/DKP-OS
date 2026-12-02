# Как подключить студию, формат, команду и панель (Phase 1)

**Статус:** внутренний API Phase 1 (DKP-DEV-001). Он уже используется встроенными студиями, но **не
заморожен**: до архитектурной приёмки (DKP-ARCH-001) и Phase 7 (расширяемость) возможны изменения.
Внешних плагинов, загружаемых из файлов, пока нет. Этот документ описывает, как код внутри
репозитория подключает новые возможности без правки центральной диспетчеризации (Gate 1).

Все примеры взяты из тестов. Тест — источник истины, если документ и код расходятся.

## 1. Слои

| Слой | Пакет | Qt | Что даёт |
|------|-------|----|----------|
| Ядро | `dkpreadeditor/core/` | нет | события, команды, форматы, обработчики, протокол вкладки, права агентов, платформа, модель проекта |
| Оболочка | `dkpreadeditor/shell/` | да | привязка меню к командам, палитра, рабочее пространство, контекстные панели |
| Студии | `dkpreadeditor/studios/` | да | обработчики объектов: студия PDF (`studios/pdf`); документы, LaTeX и книги — адаптеры к вкладкам |
| Движок PDF | `dkpreadeditor/pdfengine.py` | нет | единственная точка импорта PyMuPDF (ADR-0007) |

Ядро не импортирует Qt и оболочку. Студия зависит от ядра и сервисов оболочки, а не наоборот.

## 2. Формат — `core/formats.py`
```python
from dkpreadeditor.core.formats import REGISTRY as FORMATS, FormatInfo

FORMATS.register(FormatInfo(
    "dkpnote", "Заметка DKP", "document", (".dkpnote",),
    caps={"detect": "tested", "read": "tested"},          # 9 возможностей ТЗ §6; не заявлять лишнего
    sniff=lambda probe: probe.head.startswith(b"DKPNOTE"),  # двоичная сигнатура
    priority=95))
```
* Распознавание: двоичная сигнатура → расширение → текстовая сигнатура (только при неизвестном
  расширении, `textual=True`) → содержимое. `Probe` читает не больше 64 КБ и оглавление ZIP.
* `docs/FORMAT_REGISTRY.md` генерируется: `python tools/gen_docs.py`.
* Тест: `tests/core/test_formats.py`.

## 3. Обработчик (студия открывает формат) — `core/handlers.py`
```python
from dkpreadeditor.core.handlers import REGISTRY as HANDLERS, Handler

def open_note(host, path, detection):        # host — главное окно; detection.format.id == "dkpnote"
    tab = TextDocTab.new_document(host, rich=False)
    tab.editor.setPlainText(open(path, encoding="utf-8").read())
    return host.add_text_tab(tab)              # вкладка; None — «обработано без вкладки»

HANDLERS.register(Handler("note.view", "Заметки", ("dkpnote",), open_note, priority=0))
```
* `MainWindow.open_path` вызывает `HANDLERS.open(window, path)`. Главное окно о новом формате не знает.
* Изоляция сбоев (1.17): исключение обработчика публикует `document.open_failed`, затем пробуется
  следующий кандидат (по приоритету, затем запасной `fallback=True`). Если упали все, оболочка
  показывает ошибку и продолжает работать.
* Тесты: `test_new_format_and_studio_without_mainwindow_changes` (`tests/core/test_handlers.py`),
  `tests/core/test_handler_isolation.py`.

## 4. Вкладка — `core/tabs.py`
Вкладка студии реализует протокол `TabProtocol`:
* `tab_kind` — один из `TAB_KINDS`: `pdf`, `rich`, `plain`, `latex`, `book`;
* `path`, `modified`, `title`, `close_document()`.

Необязательные методы дают возможности (`CAPABILITY_METHODS`): `save`, `save_as`, `print_doc`,
`export_pdf`, `undo`, `redo`, `copy`, `select_all`, `find`, `show_replace`, `zoom`, `plain_text`,
`selected_text`. Общие действия меню включаются по возможностям вкладки, а не по её типу.
Проверка: `conforms(tab)` возвращает список нарушений. Тест: `tests/core/test_tabs.py`.

## 5. Команда — `core/commands.py`
```python
from dkpreadeditor.core.commands import REGISTRY as COMMANDS, Command, Caller

COMMANDS.register(Command(
    "note.word_count", "Подсчитать слова",
    handler=lambda ctx, p: len(ctx.service("main_window").ctab.plain_text().split()),
    params={"type": "object", "properties": {}, "additionalProperties": False},
    result={"type": "integer"},
    context=("tab.document",),            # когда команда доступна
    permissions={"read"},                 # read / write / exec / net / ui / dangerous
    category="Документ"))

COMMANDS.execute("note.word_count", caller=Caller("script", "my-script"))
```
* Одна реализация на все пути вызова: меню, клавиши, палитра, скрипты, ИИ-агенты, плагины.
* Ошибки — `CommandError` с кодом: `unknown_command`, `invalid_params`, `context_unavailable`,
  `permission_denied`, `cancelled`, `failed`, `invalid_result`.
* Журнал хранит только имена и типы параметров, не содержимое документов.
* Привязать команду к пункту меню: `shell.commands_ui.ensure_command(...)` и `bind(action, cmd_id)`.
  Тест «каждый пункт меню — команда»: `tests/core/test_menu_commands.py`.
* Справочник команд генерируется: `docs/COMMANDS.md` (`python tools/gen_docs.py`).

## 6. Доступ ИИ-агентов — `core/permissions.py`
```python
from dkpreadeditor.core.permissions import AgentPolicy, tool_descriptors, execute_for_agent

policy = AgentPolicy("local-model", granted={"read"}, allow=("note.*",))
tools = tool_descriptors(COMMANDS, policy)       # описания в форме MCP: имя note__word_count
execute_for_agent(COMMANDS, policy, "note__word_count")
```
По умолчанию агенту не видно ничего. Права `write`, `exec`, `net`, `dangerous` требуют
подтверждения пользователя. MCP-сервера пока нет (Phase 2). Тест: `tests/core/test_permissions.py`.

## 7. Контекстная панель — `shell/contextual.py`
```python
tb = QToolBar("Заметки")
window.addToolBar(tb)
window.context_bars.declare("note.tools", kinds={"plain"}, toolbar=tb, studio="note",
                            title="Заметки: инструменты")
# или группа действий на общей панели:
window.context_bars.declare("note.shared", kinds={"plain"}, actions=[action], studio="note")
```
* При смене вкладки оболочка показывает панели активного вида (`tab_kind`) и скрывает остальные.
* Учитываются скрытие панели пользователем («Настройки → Панели») и полноэкранный режим.
* Событие `shell.toolbars_changed` {kind, visible}.
* Пример — студия PDF: `studios/pdf/toolbars.py` (`PdfToolbars.contribute_toolbars`).
* Тест: `tests/core/test_contextual_toolbars.py`.

## 8. События — `core/events.py`
```python
from dkpreadeditor.core.events import BUS

with BUS.subscribe("document.*", lambda e: print(e.name, e.data)):
    ...
```
Опубликованные события: `document.opened`, `document.open_failed`, `tab.activated`,
`command.executed`, `command.failed`, `shell.toolbars_changed`. Ошибка подписчика не ломает
издателя: она попадает в `BUS.errors`. Содержимое документов в события не помещается.

## 9. Студия PDF как образец — `studios/pdf/`
`PdfStudio(window)` доступна как `window.pdf`:
* `files` — открытие и конвертация, сохранение, защищённая и уменьшенная копии, свойства, печать;
* `pages` — страницы;
* `signing` — цифровая подпись;
* `annotations` — комментарии;
* `export` — экспорт;
* `toolbars` — контекстные панели.

Студия пользуется сервисами оболочки: `tabs`, `status`, `refresh_tab_title`, `add_recent`,
`init_project`, `record_history`, `open_path`, `set_tool`. С объектами MuPDF работают только модули
из `pdfengine.MUPDF_STUDIOS`, это проверяет `tests/core/test_pdfengine.py`.

## 10. Правила для новой студии
1. Формат, обработчик, команды и панели регистрируются в студии. `MainWindow` не меняется.
2. Сохранение — только атомарное (`officeio._atomic_bytes`, `save_pdf_atomic`), это DKP-DEV-001.18.
3. Сетевые обращения — только по действию пользователя (ADR-0009).
4. Строки интерфейса — через `_t()`. Учитывайте RTL.
5. Каждый новый исходный файл начинается с SPDX-заголовков (AGPL-3.0-or-later).
6. Тесты: открытие через реестр, протокол вкладки, команды, панели, сбой обработчика.
