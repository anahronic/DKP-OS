# Зависимости

## Управление зависимостями (S-26)

Пользователь не устанавливает библиотеки вручную. Группы описаны в `dependencies.json`; менеджер
(`dkpreadeditor/core/deps.py`, окно «Инструменты → Зависимости…», `tools/deps.py`):
* проверяет установленные версии и находит отсутствующие;
* строит план (`pip --dry-run --report`): пакеты, лицензии из их метаданных (несовместимая с AGPL — отказ),
  размер загрузки;
* защищает Stable 1.5.0: она работает в том же окружении, поэтому версии из её файлов требований — ограничения;
  план, который их меняет, отклоняется;
* устанавливает со снимком окружения и откатывается при сбое или непрошедшей проверке после установки;
* после запуска DKP OS сама предлагает установить недостающие обязательные группы; при включении подсистемы
  проверяет её группы (поле `dependencies` манифеста).

| Группа | Файл | Обязательная | Согласие | Назначение |
|--------|------|--------------|----------|-----------|
| `core` | `requirements.txt` | да | нет | DKP OS и встроенные подсистемы (ACE: psutil, numpy; Court и HTTP-адаптеры: fastapi, uvicorn, pydantic) |
| `ace-learning` | `requirements-learning.txt` | нет | **да** | PyTorch (CPU) для Learning Engine DKP-ACE — крупная загрузка (~200 МБ), отдельный индекс |
| `hub-server` | `requirements-hub.txt` | нет | нет | сервер Community Hub DKP-CE (SQLAlchemy, PyJWT) |
| `dev` | `requirements-dev.txt` | нет | нет | разработка и тесты (включает `core` и `hub-server`) |

`constraints.txt` — полный набор версий, включая транзитивные, для воспроизводимой установки.

Установка для разработки: `python tools/deps.py install dev` (или `python -m pip install -r requirements-dev.txt -c
constraints.txt`); обучение ACE — `python tools/deps.py install ace-learning --yes`.

Обновление:
1. Обновить версии в `requirements*.txt`.
2. Установить, пересоздать `constraints.txt` (`pip freeze`).
3. Прогнать полный набор тестов.
4. Пересмотреть `LICENSE_MATRIX.md`.
5. Сделать отдельный коммит.

## Прямые зависимости и где они используются

| Пакет | Версия | Назначение | Модули |
|-------|--------|-----------|--------|
| PySide6 | 6.11.2 | интерфейс, QTextDocument (модель документов), QProcess, QSettings, печать, TTS | все |
| pymupdf | 1.28.2 | PDF: рендеринг, текст, поиск, аннотации, формы, страницы, шифрование; конвертация XPS, EPUB, MOBI, AZW3, CBZ и изображений; экспорт PDF → DOCX | doctab, canvas, mainwindow, dialogs, booktab, bookio, latextab, digsig, officeio |
| pyHanko | 0.37.0 | цифровая подпись PDF (PAdES) и её проверка | digsig |
| cryptography | 50.0.1 | создание самоподписанных сертификатов (PFX) | digsig |
| python-docx | 1.2.0 | шаблон DOCX при записи | officeio |
| lxml | 6.1.3 | разбор и запись DOCX, ODT, FB2, EPUB | officeio, bookio |
| olefile | 0.47 | чтение Word 97–2003 (.doc) | officeio |
| pillow | 12.3.0 | изображения (обложки, импорт) | bookio, mainwindow |

## Внешние программы
| Программа | Версия | Как появляется | Лицензия |
|-----------|--------|----------------|----------|
| Tectonic | 0.17.0 | `tools/tectonic.exe`, `<data>/tools/tectonic.exe` или PATH; при отсутствии скачивается после согласия пользователя | MIT |
| pdflatex, xelatex, lualatex, latexmk | любая | необязательно, из системы (PATH) | LPPL/GPL |

## Системные требования (фактически проверено)
* Windows 10 22H2 x64, Python 3.12.10 (локально); Windows Server (GitHub Actions `windows-latest`).
* Шрифты Windows (Arial, Segoe UI, Tahoma или Calibri) — для кириллицы в штампах и вставляемом тексте PDF.

## Кандидаты для следующих этапов (не установлены)
| Компонент | Этап | Лицензия | Способ интеграции |
|-----------|------|----------|-------------------|
| tree-sitter (py-tree-sitter) | 2 | MIT | библиотека |
| Monaco Editor (через QtWebEngine) | 2 | MIT | веб-компонент |
| Claude Agent SDK (Python) | 2 | MIT (SDK); Claude Code — проприетарный, ставит пользователь | процесс / SDK |
| OpenAI Codex CLI (`codex app-server`) | 2 | Apache-2.0 | процесс, JSON-RPC |
| Локальные LLM (llama.cpp, Ollama и др.) | 2 | MIT | процесс / HTTP на localhost |
| FFmpeg (через QtMultimedia и CLI) | 3 | LGPL-2.1+/GPL-2.0+ | библиотека Qt / процесс |
| MLT (`melt`), OpenTimelineIO | 4 | LGPL-2.1+ / Apache-2.0 | процесс / библиотека |
| Blender, FreeCAD, KiCad, LibreOffice | 5–6 | GPL-2.0+/LGPL-2.0+/GPL-3.0+/MPL-2.0 | процесс + Python API |
