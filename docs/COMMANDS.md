<!-- Сгенерировано из реестра команд командой `python tools/gen_docs.py`. Не редактировать вручную. -->

# Команды DKP OS

Все действия платформы выполняются через реестр команд (ADR-0003). Вызов: `REGISTRY.execute(id, params, caller)`. Разрешения: `read` — читает документы и файлы, `write` — изменяет документы или файлы, `exec` — запускает внешние процессы, `net` — обращается к сети, `ui` — открывает окна и диалоги (нужен пользователь), `dangerous` — необратимое или опасное действие (требует подтверждения). Для ИИ-агентов команды фильтруются политикой (`core/permissions.py`): по умолчанию агенту не видна ни одна.

Всего команд: **166**.

## Code

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `code.diagnostics` | Проблемы в открытых файлах кода | — | read | — | `path` |

## Debug

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `debug.evaluate` | Вычислить выражение в отлаживаемой программе | debug.paused | dangerous, exec | — | `expression` |
| `debug.run_file` | Отладить файл Python | — | exec | — | `path` |
| `debug.set_breakpoint` | Поставить или снять точку останова | — | ui | — | `path`, `line`, `on` |
| `debug.state` | Состояние отладки | — | read | — | — |

## Git

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `git.checkout` | Перейти на ветку Git | — | write | — | `branch` |
| `git.commit` | Зафиксировать изменения Git | — | write | — | `message`, `all` |
| `git.create_branch` | Создать ветку Git и перейти на неё | — | write | — | `name` |
| `git.diff` | Различия Git | — | read | — | `path`, `staged` |
| `git.log` | История коммитов Git | — | read | — | `n` |
| `git.stage` | Подготовить файлы к коммиту | — | write | — | `paths` |
| `git.status` | Состояние репозитория Git | — | read | — | — |

## agent

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `agent.changes` | Изменения агента… | — | read, ui | — | — |
| `agent.claude_terminal` | Claude Code в терминале | — | exec, net | — | — |
| `agent.claude_terminal_continue` | Claude Code в терминале: продолжить последний разговор | — | exec, net | — | — |
| `agent.codex_terminal` | Codex в терминале | — | exec, net | — | — |
| `agent.connect_model` | Подключить модель… | — | ui | — | — |
| `agent.journal` | Журнал действий агентов… | — | read, ui | — | — |
| `agent.new_conversation` | Новый разговор с агентом | — | ui | — | — |
| `agent.panel` | Панель агента | — | ui | Ctrl+Shift+A | — |
| `agent.stop` | Остановить агента | — | exec | — | — |
| `agent.stop_all` | Остановить всю ИИ-активность | — | exec | — | — |
| `agent.tools_full` | Чтение и изменения (каждое изменение — с подтверждения) | — | ui | — | — |
| `agent.tools_off` | Выключены | — | ui | — | — |
| `agent.tools_read` | Только чтение (состояние Git, ошибки кода, отладка) | — | ui | — | — |

## app

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `app.command_palette` | Палитра команд… | — | ui | Ctrl+Shift+P | — |
| `app.quit` | Выход | — | — | Ctrl+Q | — |
| `app.settings` | Настройки… | — | ui | Ctrl+, | — |

## code

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `code.add_cursor_above` | Добавить курсор выше (Ctrl+Alt+↑) | tab.code | ui | — | — |
| `code.add_cursor_below` | Добавить курсор ниже (Ctrl+Alt+↓) | tab.code | ui | — | — |
| `code.add_next_occurrence` | Выделить следующее вхождение (Ctrl+D) | tab.code | ui | — | — |
| `code.clear_cursors` | Снять дополнительные курсоры (Esc) | tab.code | ui | — | — |
| `code.close_folder` | Закрыть папку проекта | — | ui | — | — |
| `code.diff_saved` | Сравнить с сохранённым | tab.code | read, ui | Ctrl+Alt+D | — |
| `code.find_in_project` | Найти в проекте… | — | read, ui | Ctrl+Shift+F | — |
| `code.fold` | Свернуть блок | tab.code | ui | Ctrl+Shift+[ | — |
| `code.fold_all` | Свернуть все блоки | tab.code | ui | — | — |
| `code.go_to_definition` | Перейти к определению | tab.code | read, ui | F12 | — |
| `code.go_to_line` | Перейти к строке… | tab.code | ui | — | — |
| `code.lsp_enabled` | Языковые серверы (LSP) | — | ui | — | `on` |
| `code.lsp_restart` | Перезапустить языковые серверы | — | ui | — | — |
| `code.new_file` | Новый файл кода | — | ui, write | Ctrl+Alt+N | — |
| `code.open_as_code` | Открыть как код | tab.document | read, ui | — | — |
| `code.open_folder` | Открыть папку проекта… | — | read, ui | Ctrl+K | — |
| `code.problems` | Панель «Проблемы» | — | ui | Ctrl+Alt+M | — |
| `code.select_all_occurrences` | Выделить все вхождения (Ctrl+Shift+L) | tab.code | ui | — | — |
| `code.toggle_comment` | Закомментировать строки | tab.code | write | — | — |
| `code.unfold` | Развернуть блок | tab.code | ui | Ctrl+Shift+] | — |
| `code.unfold_all` | Развернуть все блоки | tab.code | ui | — | — |

## data

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `data.backup` | Резервная копия данных… | — | ui | — | — |
| `data.restore` | Восстановить данные из копии… | — | ui | — | — |

## debug

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `debug.panel` | Панель отладки | — | ui | Ctrl+Shift+D | — |
| `debug.pause` | Пауза | — | ui | — | — |
| `debug.restart` | Перезапустить отладку | — | exec, ui | Ctrl+Shift+F5 | — |
| `debug.start` | Начать отладку | — | exec, ui | F5 | — |
| `debug.step_into` | Шаг с заходом | — | ui | F11 | — |
| `debug.step_out` | Шаг с выходом | — | ui | Shift+F11 | — |
| `debug.step_over` | Шаг с обходом | — | ui | F10 | — |
| `debug.stop` | Остановить отладку | — | ui | Shift+F5 | — |
| `debug.toggle_breakpoint` | Точка останова | tab.code | ui | F9 | — |

## deps

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `deps.manage` | Зависимости… | — | ui | — | — |

## dev

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `dev.cancel_task` | Отменить задачу полностью… | — | dangerous, ui, write | — | — |
| `dev.finish_task` | Завершить задачу (ветка остаётся) | — | ui, write | — | — |
| `dev.panel` | Панель разработки | — | ui | — | — |
| `dev.sandbox_level` | Уровень песочницы тестов… | — | ui | — | — |
| `dev.start_task` | Начать задачу разработки… | — | ui, write | — | — |
| `dev.task_changes` | Изменения задачи | — | read, ui | — | — |
| `dev.task_tests` | Запустить тесты задачи | — | exec, ui | — | — |

## edit

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `edit.copy` | Копировать текст | tab.any | read | Ctrl+C | — |
| `edit.find` | Найти… | — | — | Ctrl+F | — |
| `edit.find_next` | Найти далее | — | — | F3 | — |
| `edit.find_previous` | Найти ранее | — | — | Shift+F3 | — |
| `edit.redo` | Повторить | tab.any | write | Ctrl+Y | — |
| `edit.replace` | Найти и заменить… | tab.replace | ui | Ctrl+H | — |
| `edit.select_all` | Выделить всё | tab.any | — | Ctrl+A | — |
| `edit.undo` | Отменить | tab.any | write | Ctrl+Z | — |

## file

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `file.close_tab` | Закрыть вкладку | tab.any | — | Ctrl+W | — |
| `file.edit_book` | Открыть книгу для редактирования… | — | read, ui | — | — |
| `file.export_pdf` | Сохранить как PDF… | tab.document | ui, write | — | — |
| `file.history` | История изменений… | — | ui | Ctrl+Alt+Z | — |
| `file.new_document` | Новый документ (Word) | — | — | Ctrl+N | — |
| `file.new_latex` | Новый документ LaTeX… | — | ui, write | — | — |
| `file.new_text` | Новый текстовый файл | — | — | Ctrl+Shift+T | — |
| `file.open` | Открыть… | — | read, ui | Ctrl+O | — |
| `file.open_path` | Открыть файл по пути | — | read | — | `path` |
| `file.page_setup` | Параметры страницы… | tab.paged | ui | — | — |
| `file.print` | Печать… | tab.any | ui | Ctrl+P | — |
| `file.project_folder` | Папка проекта… | — | ui | — | — |
| `file.save` | Сохранить | tab.any | write | Ctrl+S | — |
| `file.save_as` | Сохранить как… | tab.any | ui, write | Ctrl+Shift+S | — |

## git

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `git.commit_ui` | Зафиксировать изменения (коммит) | — | ui, write | — | — |
| `git.fetch` | Получить изменения (fetch) | — | net | — | — |
| `git.history` | История Git… | — | read, ui | — | — |
| `git.init` | Создать репозиторий Git… | — | ui, write | — | — |
| `git.new_branch` | Новая ветка… | — | ui, write | — | — |
| `git.panel` | Панель Git | — | ui | Ctrl+Shift+G | — |
| `git.pull` | Забрать изменения (pull) | — | net, write | — | — |
| `git.push` | Отправить коммиты (push) | — | net, ui | — | — |

## help

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `help.about` | О программе | — | ui | — | — |
| `help.manual` | Руководство пользователя | — | — | F1 | — |
| `help.shortcuts` | Горячие клавиши | — | ui | — | — |

## modules

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `modules.manage` | Подсистемы… | — | ui | — | — |

## pdf

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `pdf.annotations.delete_all` | Удалить все комментарии… | tab.pdf | write | — | — |
| `pdf.annotations.flatten` | Сделать комментарии постоянными (сгладить)… | tab.pdf | write | — | — |
| `pdf.export_docx` | Документ Word (DOCX)… | tab.pdf | ui, write | — | — |
| `pdf.export_images` | Страницы в изображения (PNG/JPG)… | tab.pdf | ui, write | — | — |
| `pdf.export_rasterized` | Документ как изображения в PDF (растровая копия)… | tab.pdf | ui, write | — | — |
| `pdf.export_text` | Текст (TXT)… | tab.pdf | ui, write | — | — |
| `pdf.from_images` | Создать PDF из изображений… | — | read, ui | — | — |
| `pdf.merge_files` | Объединить файлы в один PDF… | — | read, ui | — | — |
| `pdf.pages.delete` | Удалить страницы… | tab.pdf | ui, write | — | — |
| `pdf.pages.extract` | Извлечь страницы… | tab.pdf | ui, write | — | — |
| `pdf.pages.insert_blank` | Вставить пустую страницу | tab.pdf | write | — | — |
| `pdf.pages.insert_from_file` | Вставить страницы из файла… | tab.pdf | read, ui, write | — | — |
| `pdf.pages.move_down` | Переместить страницу вниз | tab.pdf | write | — | — |
| `pdf.pages.move_up` | Переместить страницу вверх | tab.pdf | write | — | — |
| `pdf.pages.rotate_all` | Повернуть все страницы… | tab.pdf | ui, write | — | — |
| `pdf.pages.rotate_ccw` | Повернуть против часовой | tab.pdf | write | Ctrl+Shift+- | — |
| `pdf.pages.rotate_cw` | Повернуть по часовой | tab.pdf | write | Ctrl+Shift+= | — |
| `pdf.pages.split` | Разделить документ… | tab.pdf | ui, write | — | — |
| `pdf.properties` | Свойства документа… | tab.pdf | ui | Ctrl+D | — |
| `pdf.save_optimized_copy` | Сохранить уменьшенный размер… | tab.pdf | ui, write | — | — |
| `pdf.save_protected_copy` | Защитить паролем (сохранить копию)… | tab.pdf | ui, write | — | — |
| `pdf.to_editor` | Редактировать текст PDF… | tab.pdf | — | — | — |

## sandbox

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `sandbox.panel` | Песочницы… | — | ui | — | — |

## secrets

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `secrets.manage` | Секреты DKP OS… | — | ui | — | — |

## sign

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `sign.create_certificate` | Создать цифровое удостоверение (сертификат)… | — | ui, write | — | — |
| `sign.invisible_signature` | 🔏 Невидимая цифровая подпись… | tab.pdf | ui, write | — | — |
| `sign.manage_signatures` | Управление сохранёнными подписями… | — | ui | — | — |
| `sign.trusted_certificates` | Доверенные сертификаты… | — | ui | — | — |
| `sign.verify` | 🛡 Проверить подписи… | tab.pdf | read, ui | — | — |

## signing

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `signing.trust` | Доверенные издатели… | — | ui | — | — |

## terminal

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `terminal.clear` | Очистить терминал | — | ui | — | — |
| `terminal.interrupt` | Прервать (Ctrl+C) | — | exec | — | — |
| `terminal.kill` | Завершить процесс терминала | — | exec | — | — |
| `terminal.new` | Новый терминал | — | exec, ui | Ctrl+Shift+` | — |
| `terminal.toggle` | Показать или скрыть терминал | — | ui | Ctrl+` | — |

## view

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `view.dev_workspace` | Рабочая среда разработки | — | ui | — | `on` |
| `view.first_page` | Первая страница | tab.pdf | — | Home | — |
| `view.fit_page` | Страница целиком | tab.pdf | — | Ctrl+1 | — |
| `view.fit_width` | По ширине | tab.any | — | Ctrl+2 | — |
| `view.form_fields` | Подсветка полей форм | — | — | — | `on` |
| `view.full_width` | Документ во всю ширину окна | — | — | Ctrl+3 | `on` |
| `view.fullscreen` | Полноэкранный режим | — | — | F11 | `on` |
| `view.goto_page` | Перейти к странице… | tab.pdf | ui | Ctrl+Shift+N | — |
| `view.last_page` | Последняя страница | tab.pdf | — | End | — |
| `view.next_page` | Следующая страница | tab.pdf | — | Right | — |
| `view.night` | Ночной режим страниц | — | — | — | `on` |
| `view.panel_files` | Панель «Файлы» | — | — | — | `on` |
| `view.panel_log` | Панель «Журнал» | — | — | — | `on` |
| `view.previous_page` | Предыдущая страница | tab.pdf | — | Left | — |
| `view.read_aloud` | Читать страницу вслух | tab.any | — | Ctrl+Shift+Y | — |
| `view.ruler` | Линейка | — | — | — | `on` |
| `view.sidebar` | Боковая панель | — | — | F4 | `on` |
| `view.stop_reading` | Остановить чтение | — | — | — | — |
| `view.two_pages` | Разворот (две страницы) | — | — | — | `on` |
| `view.zoom_in` | Увеличить | tab.any | — | Ctrl++ | — |
| `view.zoom_out` | Уменьшить | tab.any | — | Ctrl+- | — |
| `view.zoom_reset` | Фактический размер | tab.any | — | Ctrl+0 | — |

## workspace

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `workspace.restore_on_start` | Восстанавливать вкладки при запуске | — | — | — | `on` |
| `workspace.restore_session` | Открыть вкладки прошлого сеанса | — | read | — | — |

## Агенты

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `agent.send` | Дать задание агенту | — | exec, net, write | — | `prompt` |

## Разработка

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `dev.project_state` | Состояние разработки проекта | — | read | — | — |
| `dev.run_tests` | Запустить тесты задачи разработки | — | exec | — | `paths` |
| `dev.task_status` | Состояние задачи разработки | — | read | — | — |

## Терминал

| Идентификатор | Название | Контекст | Разрешения | Клавиши | Параметры |
|---|---|---|---|---|---|
| `terminal.run` | Выполнить команду в терминале | — | exec | — | `command`, `cwd`, `title` |
