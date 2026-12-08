# DKP Court — REST API (v1)

Базовый путь: `/api/v1`. Формат: JSON. Ошибки: HTTP 422 (валидация) с
`{"detail": {"kind": "validation"|"not_found", "message": ...}}`, 404.
Тот же функционал — через MCP `/mcp/v1` (см. §MCP) и CLI.

## System

| Метод | Путь | Описание |
| --- | --- | --- |
| GET | `/system/health` | `{status, version}` |
| GET | `/system/integration-status` | матрица интеграций (порты/статусы) |

## Corpus

| Метод | Путь | Параметры | Описание |
| --- | --- | --- | --- |
| GET | `/corpus/stats` | — | статистика корпуса (документы, законы, полные тексты, верифицированные) |
| GET | `/corpus/search` | `q` (текст), `mode` = `fts` \| `reference` \| `temporal` | гибридный поиск; reference — точные юридические ссылки с проверкой года издания |
| GET | `/corpus/document/{doc_uid}` | `doc_uid` | полный документ (текст, статьи, метаданные, SHA-256, источник) |
| GET | `/corpus/graph` | — | статистика графа юридических знаний |

Пример: `GET /api/v1/corpus/search?q=חוק החוזים` → BM25-результаты с
validity_status и verification_status каждого документа.

## Cases (ТЗ §8, §9)

| Метод | Путь | Тело | Описание |
| --- | --- | --- | --- |
| POST | `/cases` | `{title, description, language?}` | создать дело: скрининг контента + детерминированный intake-анализ (категория, факты, суммы, даты, противоречия, уточняющие вопросы, возможные требования с нормами, процедурные ограничения, 3 стратегии) |
| GET | `/cases/{case_id}/analysis` | — | анализ + аудит цитат (каждая норма — резолвится в корпус) |

## Evidence (ТЗ §10)

| Метод | Путь | Тело | Описание |
| --- | --- | --- | --- |
| POST | `/evidence` | `{case_id, party: "A"|"B", kind, title, content_text \| content_b64}` | регистрация доказательства (SHA-256, admissibility по правилам юрисдикции, скрининг инструкций) |
| POST | `/evidence/link` | `{case_id, evidence_id, supports?: [statement_id], contradicts?: [statement_id], relation_to?, relation?}` | привязка к утверждениям → пересчёт состояний утверждений (детерминированные правила) |

kind: contract, invoice, receipt, bank_document, photo, video, audio,
email, correspondence, witness_statement, digital_signature, sensor_data,
government_document, other.

## Court (ТЗ §5, §12–14)

| Метод | Путь | Тараметры/тело | Описание |
| --- | --- | --- | --- |
| POST | `/simulation/run` | `{case_id, n_runs: 1..1000}` | серия симуляций: частоты исходов, диапазон присуждений, дисклеймер «не вероятности», детальные прогоны с seed |
| GET | `/dkp-justice/{case_id}` | — | δίκη: Consequence Vector (4 домена), digest, unit_note, oracle gap note |
| GET | `/comparative/{case_id}?n_simulations=10` | — | сравнение Legal Court vs DKP Justice: 5 измерений, пробелы, системные слабости обеих систем |
| GET | `/strategy/{case_id}` | — | стратегии: 7 критериев, Pareto-фронтир, trade-offs |
| GET | `/settlement/options/{case_id}` | — | варианты соглашений + последствия vs суд |

## Two-party flow (ТЗ §15, §16)

| Метод | Путь | Тело | Описание |
| --- | --- | --- | --- |
| POST | `/dispute/invite` | `{case_id}` | приглашение стороны Б (токен; добровольность, отказ ≠ признание) |
| POST | `/dispute/respond` | `{case_id, token, accept}` | ответ на приглашение |
| GET | `/dispute/{case_id}/state` | — | состояние переговоров, лог, версионированные соглашения, симметрия |
| GET | `/dispute/{case_id}/joint-facts` | — | нейтральная матрица: согласованные/спорные/неизвестные факты |
| POST | `/dispute/settlement/propose` | `{case_id, party, term_ids? \| terms?}` | предложение/встречное предложение (версионирование) |
| POST | `/dispute/settlement/confirm` | `{case_id, party}` | подтверждение версии (заключение — обе стороны) |
| POST | `/dispute/file` | `{case_id, trigger, new_data_summary}` | спор/пересмотр: append-only, дельта результатов (DKP-4-ERROR-001) |

trigger: new_admissible_data | oracle_inconsistency | scope_violation |
measurement_integrity.

## Audit (ТЗ §24, §25)

| Метод | Путь | Параметры | Описание |
| --- | --- | --- | --- |
| GET | `/audit/verify-citation` | `citation` | верификация цитаты: OK \| FLAG_UNVERIFIED \| BLOCK_NONEXISTENT (+ doc_uids) |
| GET | `/report/{case_id}?fmt=json\|text` | — | полный проверяемый отчёт: установленные/спорные факты, использованные/отклонённые доказательства, нормы с верификацией каждой, основания, неопределённость, ограничения, основания пересмотра, digest |

## MCP-интерфейс

`POST /mcp/v1` — JSON-RPC 2.0:
```json
{"jsonrpc": "2.0", "id": 1, "method": "dkp.justice",
 "params": {"case_id": "CASE-..."}}
```
Инструменты (10): `corpus.search`, `corpus.document`, `case.create`,
`case.evaluate`, `dkp.justice`, `simulation.run`, `strategy.report`,
`settlement.options`, `audit.verify_citation`,
`system.integration_matrix`. Каталог: `GET /mcp/v1/tools`.

## Web UI

`/` — трёхъязычное приложение (עברית/Русский/English, полный RTL),
разделы ТЗ §22; визуальное разделение фактов/утверждений/норм/результатов.
