# Integration Matrix

**ТЗ §20.** DKP Court полноценно функционирует без DKP-OS, DKP-CE и
DKP-ACE. Статусы честные: заглушки не выдаются за интеграции.

| Порт | Реализация | Статус | Детали |
| --- | --- | --- | --- |
| SimulationEngineAdapter | `dkp_court.court.simulation` | **ACTIVE** | внешний dkp-l8-simulation-engine аудирован (commit 8a7c861): детерминированный RNG, oracle-модели, provenance-манифесты — концепции заимствованы; кодовая зависимость не создавалась (домен процесса — превентивная симуляция, несовместимая модель предметной области); порт — шов для будущей интеграции |
| JusticeEngineAdapter | `dkp_court.core.justice` | **ACTIVE** | DKP-1-IMPACT/IDENTITY/JUSTICE/AXIOMS@2026-10-04; издательские SHA-256 всех протоколов верифицированы при построении корпуса |
| OracleAdapter | нет | **INTEGRATION_PENDING** | нет доступного DKP Oracle-эндпоинта; любые oracle-данные невозможны до интеграции — система честно помечает user evidence как NOT_PTL_VERIFIED, никогда не имитируя oracle-данные |
| AIProviderAdapter | RuleBasedProvider (по умолчанию) / OpenAICompatProvider (опционально) | **ACTIVE** | локальный детерминированный режим по умолчанию (privacy-first, нулевая стоимость); облачный провайдер подключается оператором под privacy-политику дела; смена провайдера не меняет вычисления (red-team test 13) |
| ComputeEngineAdapter | локальный python stdlib (Decimal) | **ACTIVE** | детерминированное ядро in-process; интеграция DKP-CE отложена — публичного API нет |
| IdentityAdapter | `dkp_court.core.identity` | **ACTIVE** | протокольная атрибуция; внешний identity-сервис не требуется в v0.1.0 |
| StorageAdapter | SQLite + FTS5 | **ACTIVE** | транзакционное локальное хранилище; PostgreSQL-адаптер может заменить за этим портом |
| AuditAdapter | `dkp_court.audit` | **ACTIVE** | проверяемые отчёты с дайджестами; верификация цитат по корпусу |
| DKPOSAdapter | нет | **INTEGRATION_PENDING** | dkp-os аудирован (github.com/anahronic/dkp-os): это настольное приложение DKPReadEditor, не сервисная платформа с контрактами Command Registry / Event Bus / Capability Registry / Permission Manager / Sandbox Manager / Task Scheduler / Storage / Identity / Audit Services; стабильного публичного API для интеграции нет. Система функционирует полностью без DKP-OS; репозиторий не модифицировался |

## Аудит внешних DKP-компонентов (ТЗ §20)

| Репозиторий | Что это | Решение |
| --- | --- | --- |
| github.com/anahronic/World | канонический корпус протоколов Дикенократии (источник истины) | используется как корпус (протоколы + SHA256SUMS); изменения не производились |
| github.com/anahronic/dkp-l8-simulation-engine | детерминированный симулятор превентивных мер (детский надзор) | концепции заимствованы (seeded determinism, provenance); код не переиспользуется — предметная модель несовместима (превентивные меры vs судебный процесс); см. ADR-0003 |
| github.com/anahronic/dkp-os | DKPReadEditor — настольное приложение для чтения/редактирования документов DKP | интеграция невозможна: не сервисная платформа; INTEGRATION_PENDING |
| dkp-l8-CE / dkp-l8-ACE | не обнаружены в экосистеме (404 на github.com/anahronic/*) | INTEGRATION_PENDING: компоненты не существуют публично; интерфейсы зарезервированы портами |

## MCP-интерфейс (ТЗ §20)

`/mcp/v1` — JSON-RPC 2.0, 10 инструментов: `corpus.search`,
`corpus.document`, `case.create`, `case.evaluate`, `dkp.justice`,
`simulation.run`, `strategy.report`, `settlement.options`,
`audit.verify_citation`, `system.integration_matrix`. Версия интерфейса:
`dkp-court-mcp/1`. REST API версионируется (`/api/v1`).
