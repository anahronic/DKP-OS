# HOST_CONTRACT_MAPPING — DKP-ACE против DKP Core Contracts v1.0-draft

Основа: references/DKP_CORE_CONTRACTS.md (1.0-draft, PROPOSED — текст на
проверке координатора; черновик НЕ считается финальным). DKP-ACE не
изменяет контракты; ниже — таблица соответствия фактического кода,
несовпадения и потребности в хосте (ACE-R03). Встроенный режим не
повышает права: проверки всегда через Permission Manager хоста.

| # | Контракт | Версия | Реализация в ACE v0.1.0 | Статус | Несовпадения / потребности хоста |
|---|---|---|---|---|---|
| 1 | Command Registry | 1.0 | adapters/host_standalone.StandaloneCommands (пространство ace.*, схема параметров, журнал без содержимого) — standalone; embedded: регистрация через хост | IMPLEMENTED (standalone) | В embedded — регистрация команд ace.* в реестре хоста (маппинг имён — интегратор) |
| 2 | Event Bus | 1.1 | StandaloneEvents (конверт id/correlation_id/schema, изоляция подписчиков, ace.*/dkp.*); мост внутренних ace.* событий | IMPLEMENTED | Мост наружу — только идентификаторы/метаданные (без содержимого) |
| 3 | Capability Registry | 1.0 | StandaloneCapabilities (объявляется проверенное; unavailable с причиной) | IMPLEMENTED | Общий реестр хоста при интеграции |
| 4 | Permission Manager | 1.0 | StandalonePermissions поверх PolicyGate (default deny, аудит обязателен, fail-closed) | IMPLEMENTED | В embedded использовать Permission Manager хоста; гранты выдаёт только пользователь хоста |
| 5 | Agent Manager | 1.0 | HTTP-адаптер CE (задания, контракт ACE v1); стиль «сеанс» — вне области | PARTIAL | stop_all хоста для внешних поставщиков; регистрация ACE как поставщика заданий |
| 6 | Sandbox Manager | 1.0 | НЕ реализован (отсутствует = None); лаборатория блокирует недоверенных кандидатов с явной причиной | NOT_IMPLEMENTED (по границе) | Нужен хостовой Sandbox Manager для исполнения навыков и недоверенных кандидатов; уровни namespace/container/vm |
| 7 | Workspace Manager | 1.0 | Не используется (None); лаборатория работает в собственном стенде | NOT_REQUIRED (standalone) | Для лаборатории изменений реального кода (ACE-7G) — worktree хоста |
| 8 | Task Scheduler | 1.0 | StandaloneTasks (бюджет времени, приоритеты, отмена, IDLE) | PARTIAL | Фоновый сон через планировщик хоста; перенос длительных задач |
| 9 | Git Service | 1.1 | Не используется (None) | NOT_REQUIRED | Для предложений патчей движка (заблокировано до ACE-7G) |
| 10 | Storage Service | 1.0 | StandaloneStorage: пространство ace/, запись вне профиля отклоняется; экспорт/удаление; секреты в настройках запрещены | IMPLEMENTED | Профиль в data_dir хоста при интеграции |
| 11 | Identity Service | 1.0 | StandaloneIdentity: local_subject; секретные функции ЧЕСТНО отключены (хранилище ОС — за хостом) | PARTIAL | Keyring/Secret Service хоста для токенов |
| 12 | Audit Service | 1.0 | StandaloneAudit: SHA-256-цепочка, verify_chain, только дописывание; аудит PolicyGate ведётся в ту же цепочку | IMPLEMENTED | Объединение с журналом хоста при интеграции |
| 13 | Network Service | 1.0 | StandaloneNetwork: deny по умолчанию; loopback (127.0.0.1) — только явным включением (запуск LLM-бэкенда) | IMPLEMENTED | Политика узлов, прокси, TLS — служба хоста |
| 14 | Plugin Lifecycle | 1.0 | dkp-plugin.json (манифест); activate/deactivate (команды, подписки, задачи, дочерние процессы — без сирот) | IMPLEMENTED (манифест+handle) | Механика загрузки плагинов хоста (Phase 7) |
| 15 | UI Integration | 1.0 | ACEWindow: QWidget, без QApplication, тема/язык хоста, RTL; create_embedded_widget | IMPLEMENTED | add_tab/add_dock хоста при интеграции |
| 16 | Memory/Skill Exchange | 1.0 | MemoryService (пространства user:/project:/synthetic:); навыки: глобальный id `<space>/<name>@<version>` + SHA-256 пакета; изоляция проектов; личная память не экспортируется | IMPLEMENTED | Кросс-экземплярная резолюция зависимостей по глобальному id между Hub (у CE v0.2.0 — локальный skill_id, KL-CE-013) |
| 17 | API Versioning | 1.0 | ports/host_services.CONTRACTS + ApiInfo.supports («>=1.0,<2»); require() при активации | IMPLEMENTED | Сверка таблицы версий с фактическим core/api.py хоста при интеграции |

## Примечания

1. **Черновик ≠ финал**: 1.0-draft не заморожен; DKP-ACE фиксирует
   зависимость от версий через `require()` при активации плагина —
   несовместимая версия => не загружается, хост продолжает работать.
2. **Отсутствующая служба => unavailable**: sandbox/workspaces/git/agents
   = None в standalone; зависящие функции (исполнение исполняемых
   навыков, недоверенные кандидаты, worktree) ЧЕСТНО отключены с
   причиной — никакого обхода.
3. **Права**: ACE никогда не выдаёт себе гранты; запуск LLM-бэкенда
   авторизуется как user:llm_enabled (грант только на 127.0.0.1);
   остановка разрешена пользователю всегда.
4. **Контрактные тесты** (applicable subset): CT-CMD-001/002/004/006,
   CT-EVT-001/002/003, CT-CAP-001…003, CT-AUD-001, CT-STO-002, CT-API-001/
   002, CT-MEM-001/002, CT-SKL (валидация пакета) — tests/contract.
