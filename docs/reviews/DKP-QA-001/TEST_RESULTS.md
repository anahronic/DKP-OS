# DKP-QA-001 — результаты проверки Phase 1 (Level 1)

Проверяемый коммит: `3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d`.

## 1. Автотесты, локально
Команда: `python tools/verify.py tests --scope full --junit …` · Windows 10 22H2, Python 3.12.10,
PySide6 6.11.2, PyMuPDF 1.28.2 · 90,5 с · итог инструмента: **ПРОВЕРКА ПРОЙДЕНА**.

| Всего | Прошло | Упало | Ошибок | Пропущено | xfail | xpassed | Предупреждения |
|------:|-------:|------:|-------:|----------:|------:|--------:|---------------:|
| 377 | 375 | 0 | 0 | 0 | 2 | 0 | 2 |

* xfail (strict), ошибки 1.4:
  * `tests/test_io_rich.py::test_docx_omml_equation_text_kept` — KL-002;
  * `tests/test_io_text.py::test_utf16le_without_bom_cyrillic_detected` — KL-003.
* Предупреждения — `DeprecationWarning` сторонних библиотек в `test_digital_signature_sign_and_verify`:
  pyhanko-certvalidator (системный список доверия, KL-019) и oscrypto (`datetime.utcnow`).
* Сетевой тест: `tests/test_latex.py::test_compile_with_tectonic` — прошёл; Tectonic был установлен
  заранее.

Самые долгие тесты (`--durations`):
* `test_verify.py`: 6 тестов по 1–6 с — вложенные репозитории git и pytest;
* `test_main_entry_point_starts_and_opens_file` — 2,6 с;
* компиляция LaTeX — 2,2 с;
* `test_edit_save_reopen[.tex]` — 1,7 с;
* запуск на иврите — 1,6 с.

## 2. CI (GitHub Actions)
| Коммит | windows-latest / Python 3.12 | ubuntu-latest / Python 3.12 | Область |
|--------|------------------------------|-----------------------------|---------|
| `3e22995` | success (push и PR #1) | success (push и PR #1) | `not network` (1 тест исключён) |

Предыдущие коммиты этапа — [PHASE_1_REPORT.md](../../reports/PHASE_1_REPORT.md) §3.

## 3. Производительность (сравнение с 1.4.1)
`python tools/perf_check.py --runs 5`, медианы, секунды:

| Метрика | 1.5.0rc1 | 1.4.1 | Разница |
|---------|---------:|------:|--------:|
| процесс целиком | 1.202 | 1.201 | +0 % |
| импорт | 0.485 | 0.442 | +10 % |
| создание окна | 0.106 | 0.116 | −8 % |
| открытие PDF, 100 стр. | 0.154 | 0.128 | +21 % (+27 мс) |
| открытие DOCX, ~50 стр. | 0.380 | 0.400 | −5 % |

Итог: не хуже 1.4.1 в пределах порога (15 % и не меньше 50 мс). Подробнее — отчёт §5.

## 4. Документы протоколов Дикенократии
`tools/check_documents.py` на канонических текстах `github.com/anahronic/World@aad3e86`: 77 из 77
документов без замечаний — [отчёт](../../reports/PROTOCOL_DOCUMENTS_CHECK_2026-12-01.md).

## 5. Ручная и визуальная проверка
Снимки `tools/ui_snapshots.py` (ru, he) просмотрены агентом. Найден и исправлен дефект палитры
команд. Пункты, требующие человека у экрана, не выполнены — отчёт §4.

## 6. Проверки содержимого
* `tools/secret_scan.py` по всем отслеживаемым файлам — находок нет.
* Пакеты DKP-DEV-001 и DKP-QA-001 собраны из коммита с проверкой содержимого каждого файла.
