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
| `data/corpus/texts/` (тексты законов, PDF «Решумот») | не в составе данных модуля: тексты законов получает пользователь (локальный импорт с проверкой). Законы не охраняются авторским правом (Закон об авторском праве Израиля 2007, §6), поэтому эти два файла без изменений вошли в тестовые данные — `dkp_court_tests/fixtures/statutes/` (изменение DKP OS № 10) |
| `data/corpus/corpus_report.json` | производный отчёт, пересчитывается |
| `data/master_key_history` | ключевой материал машины поставщика |
| `.git/` | история поставщика не переносится |

Сверка 2026-12-08: выгрузка из официального ODATA и протоколы из `World` на закреплённой фиксации
побайтно совпали с данными архива.

## Изменения DKP OS

Все правки относительно поставщика видны в истории Git (`git log -- modules/dkp-court`). Открытые
находки — [DKP_COURT_OPEN_ISSUES](../../docs/architecture/integration/DKP_COURT_OPEN_ISSUES.md).

| № | Что | Где | Почему |
|---|-----|-----|--------|
| 1 | заголовки SPDX: файлы поставщика — `MIT`, новые файлы DKP OS — `AGPL-3.0-or-later` | все `.py`, `.yml`, `.toml` | правило лицензий DKP OS; лицензия поставщика сохраняется (ADR-0006) |
| 2 | механизм получения данных законодательства: версии, манифест SHA-256, реестр происхождения, проверка, откат; `CourtApp.legal_data`, `refresh_corpus`, `corpus_source`; корпус — из собранного каталога, а не из кода | `dkp_court/corpus/acquisition.py`, `dkp_court/api/app.py` | S-26: данные — отдельно от кода |
| 3 | отчёт о полноте корпуса и отчёт по делу: происхождение реестра — из `provenance.json`, а не постоянная строка «2020-02-05» | `dkp_court/corpus/builder.py`, `dkp_court/audit/report.py` | COURT-F05 |
| 4 | текст законов из PDF: PyMuPDF с восстановлением строк и колонок; извлекатель передаётся параметром (`FullTextLawSource`, `DEFAULT_PDF_EXTRACTOR`) | `dkp_court/corpus/pdf_layout.py`, `builder.py` | COURT-F06 |
| 5 | одна фиксация транзакции на сборку корпуса | `dkp_court/corpus/store.py`, `builder.py` | COURT-F07 |
| 6 | данные по умолчанию — `~/.dkp-court/data`, не каталог пакета | `dkp_court/api/app.py` | COURT-F04 |
| 7 | привязка сервера: любой адрес, кроме loopback, — только с `DKP_COURT_ALLOW_REMOTE=1`; у `serve` нет адреса `0.0.0.0` по умолчанию; `check` — путь к тестам | `dkp_court/api/server.py`, `dkp_court/cli.py` | COURT-F02, F03 |
| 8 | провайдер `zai-cli` — внешний (нужно согласие) | `dkp_court/agents/providers.py` | COURT-F01 |
| 9 | тесты: пакет `dkp_court_tests`, запуск только в изолированной среде, корпус из `DKP_COURT_CORPUS`, маркер `court_corpus`, пути новой раскладки, пропуски `PLATFORM:` (права POSIX, CLI `z-ai`, копия движка L8), временный каталог в Windows | `dkp_court_tests/` | S-26; правила тестов DKP OS |
| 10 | тесты доработок DKP OS; два текста законов для тестов | `dkp_court_tests/test_dkp_os_integration.py`, `dkp_court_tests/fixtures/statutes/` | — |
| 11 | пометки `dkp-scan: allow` на синтетическом значении теста и служебных адресах организаций в отчётах | `test_red_team_v2.py`, `upstream-reports/` | ложные срабатывания проверки секретов |
| 12 | рабочий процесс модуля DKP OS: команды `court.*` (белый список фасада `CourtApp`, локальный режим), данные — в постоянном каталоге модуля, загрузка правовых данных — только через службу DKP OS `net.fetch` | `dkp_court/dkp_os_worker.py` (AGPL-3.0-or-later) | COURT-F13 |
| 13 | манифест модуля DKP OS: изоляция `out-of-process`, права `net.connect:knesset.gov.il`, `net.connect:codeload.github.com`, `secret.read`, `secret.write`, `ai.generate` | `dkp-plugin.json` | COURT-F13 |
| 14 | мастер-ключи дел — во внешнем хранилище ключей (`KeyRing(store=...)`, `SecureCaseStore(key_store=...)`, `CourtApp(key_store=...)`); в DKP OS — хранилище секретов DKP OS через службы хоста `secret.get`/`secret.set` (`HostKeyStore`): файла `.master_key` нет, существующий переносится и удаляется после проверки; при неизвестном состоянии хранилища новый ключ не создаётся | `dkp_court/privacy/casestore.py`, `dkp_court/api/app.py`, `dkp_court/dkp_os_worker.py`, `dkp_court_tests/test_dkp_os_integration.py` | COURT-F10 |
| 15 | программа юридической валидации DKP OS: `ValidationStudy` — импорт обезличенных дел с проверкой прямых идентификаторов, раздельное шифрование материалов и решений, слепая проверка (прогноз до раскрытия, журнал прогнозов с цепочкой хешей, запрет переимпорта), оценки независимых юристов, отчёт по уровням, повтор прогноза; команды `court.validation_*` | `dkp_court/validation/study.py` (AGPL-3.0-or-later), `dkp_court/dkp_os_worker.py`, `dkp_court_tests/test_validation_study.py` (AGPL-3.0-or-later) | S-25 §8.5; COURT-F16 |
| 16 | смена мастер-ключа перешифровывает все зашифрованные столбцы (`encrypted_columns`, включая данные валидации); дешифрование пробует все ключи кольца — прерванная смена ключа не делает дела нечитаемыми | `dkp_court/privacy/casestore.py` | COURT-F17 |
| 17 | ИИ в DKP OS — только службой хоста `ai.generate` (`DkpOsAIProvider`: материалы дела всегда с пометкой `confidential`, происхождение ответа); команды `court.ai_status`, `court.ai_propose` (предложения утверждений через `propose_assertions`, не решение); право манифеста `ai.generate` | `dkp_court/dkp_os_worker.py`, `dkp-plugin.json`, `dkp_court_tests/test_dkp_os_integration.py` | COURT-F15 |
| 18 | отчёт по делу называет версии правовых данных собранного корпуса (`CourtApp.corpus_version()` по записи происхождения), а не метку встроенных фактов | `dkp_court/api/app.py`, `dkp_court_tests/test_dkp_os_integration.py` | COURT-F19 |
| 19 | без файла ключа дел при сохранённых зашифрованных делах (данные восстановлены на другом компьютере) `SecureCaseStore` отказывает, новый ключ не создаётся и потерю не скрывает | `privacy/casestore.py` (`_has_encrypted_rows`), тест `dkp_court_tests/test_v02_security.py::TestEncryptionByDefault::test_missing_key_with_saved_cases_is_refused_not_replaced` | S-28 §5 |
