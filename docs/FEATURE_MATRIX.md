# Матрица функций

По решению владельца детальные матрицы для десятков флагманских приложений сейчас не составляются.
Здесь — функции **текущей** платформы (DKPReadEditor 1.4.1) и цели **ближайшего** этапа (Phase 1).
Матрица каждого следующего этапа создаётся перед его началом.

**Состояния (ТЗ §24):** Not implemented · Planned · Experimental · Partial · Implemented · Tested ·
Production ready · Blocked.
* **Tested** — есть автотест.
* **Implemented** — реализовано, проверяется вручную.

## Document Studio (текущее)
| Функция | Состояние | Примечание |
|---------|-----------|------------|
| Простой и форматированный текст | Tested | `test_io_rich.py`, `test_app_smoke.py` |
| WYSIWYG-редактор (шрифты, начертание, цвета, выравнивание, отступы, списки, таблицы, рисунки, ссылки, разрывы страниц, линейка, поля листа) | Implemented | ядро — Tested; панель форматирования — ручная проверка |
| Markdown | Partial | редактирование как текст; без отрисовки |
| LaTeX (редактор, компиляция, SyncTeX, проекты) | Tested | `test_latex.py` |
| Математические формулы | Partial | Unicode-символы — Tested; LaTeX — Tested; OMML в DOCX — нет (KL-002) |
| Таблицы | Tested | DOCX, ODT, HTML |
| Сноски, библиография, оглавление, перекрёстные ссылки | Partial | только в LaTeX (BibTeX, `\ref`); в редакторе документов нет |
| Рецензирование, сравнение документов | Not implemented | |
| История версий и откат | Tested | `test_core.py`, `test_app_smoke.py` |
| OCR | Not implemented | |
| Редактирование PDF (аннотации, формы, страницы, подпись, защита) | Tested | `test_pdf.py`; правка основного текста PDF — нет |
| Электронные книги (чтение, редактирование, EPUB/FB2) | Tested | `test_io_books.py` |
| Презентации | Not implemented | |
| Многоязычность документов (русский, иврит, CJK, эмодзи) | Tested | направление RTL сохраняется в DOCX/ODT/RTF (KL-001 исправлена) |
| Перевод документов | Not implemented | |
| Печать | Implemented | ручная проверка (KL-014) |
| Экспорт (PDF, DOCX, ODT, RTF, HTML, TXT, EPUB, FB2) | Tested | |
| Чтение вслух (TTS) | Implemented | ручная проверка |
| Интерфейс: русский, английский | Tested | `test_core.py` |
| Интерфейс: иврит, RTL | Partial | RTL-раскладка — Tested; перевод — частичный, резерв — английский (KL-008) |

## Платформа (Phase 1)
| Функция | Сейчас | Цель Phase 1 |
|---------|--------|--------------|
| Реестр форматов с сигнатурами | Not implemented | Tested |
| Реестр обработчиков (подключение без правки ядра) | Not implemented | Tested |
| Реестр команд (единый путь для UI, скриптов, ИИ) | Not implemented | Tested |
| Шина событий | Not implemented | Tested |
| Единая модель вкладки | Partial (общие методы по соглашению) | Tested |
| Контекстные панели инструментов | Partial (`toolbars.py`) | Tested |
| Палитра команд | Not implemented | Tested |
| Док-панели, дерево файлов, журнал | Not implemented | Implemented/Tested |
| Сохранение рабочего пространства | Partial (геометрия, последняя страница) | Tested |
| Настраиваемые горячие клавиши | Partial (список клавиш, без переназначения) | Planned (через реестр команд) |
| RTL-интерфейс | Implemented (Phase 1) | Tested |
| Модель разрешений для агентов | Not implemented | Tested (без MCP) |
| Контуры Stable / Development / Testing | Implemented | Tested |
