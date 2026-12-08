# DKP Court в DKP OS — происхождение рабочей копии

| Поле | Значение |
|------|----------|
| Подсистема | DKP Court (самостоятельное подключаемое приложение экосистемы) |
| Исходный артефакт | `DKP-COURT_IMPLEMENTATION_v0.2.0.zip`, SHA-256 `165fcb1847dadb544907e04f72d05d6dba43577c67c7e33279e1a307b280c1a8`; хранится неизменяемым вне Git ([учёт](../../docs/architecture/integration/DKP_COURT_SOURCE_ARTIFACTS.md)) |
| Автор исходной реализации | Z.ai (задание DKP-COURT-001) |
| Лицензия файлов поставщика | MIT (`LICENSE` поставщика сохранён; ADR-0006: лицензии сторонних компонентов не меняются) |
| Основание доработки | S-25 §3, §8 (2Q); S-26 (данные — отдельно от кода) |
| Дата переноса | 2026-12-08 |

## Перенос (первый коммит рабочей копии)

Файлы скопированы из распаковки проверенного архива **без изменений содержимого**. Изменена только
раскладка:

| В архиве | В рабочей копии |
|----------|-----------------|
| `dkp_court/` | `dkp_court/` |
| `tests/` | `dkp_court_tests/` |
| `docs/`, `README.md`, `CHANGELOG.md`, `LICENSE` | те же имена |
| отчёты `*.md` в корне (25 файлов) | `upstream-reports/` |
| `scripts/`, `benchmarks/`, `SBOM/`, `deploy/` | `upstream-scripts/`, `upstream-benchmarks/`, `upstream-sbom/`, `upstream-deploy/` |
| `pyproject.toml`, `requirements.txt`, `PROJECT_STATE.json`, `MASTER_ROADMAP.md`, `Makefile`, `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `.gitignore` | те же имена с префиксом `upstream-` (`.dockerignore` → `upstream-dockerignore`, `.gitignore` → `upstream-gitignore`) |
| `data/corpus/verified/il_facts.json` | то же |

Контрольная сумма перенесённого дерева (пути и содержимое 143 файлов, до правок): SHA-256
`d212dcb7b1510f68361f05075a6ed11a2706f8478cc641f1bc92b939fd7165c2`.

## Не перенесено

| Что | Почему |
|-----|--------|
| `data/corpus/register/` (выгрузки ODATA Кнессета) | право на распространение базы в публичном репозитории не подтверждено (набор data.gov.il «Other (Open)» без текста лицензии); данные получаются из официального источника механизмом получения (S-26) |
| `data/corpus/protocols/` (протоколы DKP) | воспроизводятся из репозитория `anahronic/World` (Apache-2.0) на закреплённой фиксации по его `SHA256SUMS.txt` |
| `data/corpus/texts/` (тексты законов, PDF «Решумот») | законы не охраняются авторским правом (Закон об авторском праве Израиля 2007, §6), но сканы большие и получаются отдельно — локальный импорт с проверкой |
| `data/corpus/corpus_report.json` | производный отчёт, пересчитывается |
| `data/master_key_history` | ключевой материал машины поставщика |
| `.git/` | история поставщика не переносится |

Сверка 2026-12-08: выгрузка из официального ODATA и протоколы из `World` на закреплённой фиксации
побайтно совпали с данными архива.
