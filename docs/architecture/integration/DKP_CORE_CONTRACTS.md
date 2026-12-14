# DKP Core Contracts v1 — контракты между DKP-OS, DKP-CE и DKP-ACE

| Поле | Значение |
|------|----------|
| Документ | DKP-ARCH-002 / контракты ядра |
| Версия | 1.1 (2026-12-02): контракты подфазы 2M реализованы (ADR-0017); изменения — в [журнале совместимости](CONTRACT_COMPATIBILITY_LOG.md) |
| Автор | Claude Code |
| Статус | **Одобрен как основа разработки** (S-21 §4, D-062): архитектура `HostServices` и разделение ответственности 17 служб. **Не заморожен**: окончательная стабилизация — после реализации и прохождения контрактных тестов |
| Основа | фактический код DKP-OS (`phase-2-code-studio`, `0714394`), DKP-CE v0.1.0 и v0.2.0 (статический анализ; изменения v0.2.0 — [DKP_CE_V020_DELTA_REVIEW](DKP_CE_V020_DELTA_REVIEW.md)), дорожные карты CE и ACE v0.1, ADR-0003, ADR-0012, ADR-0015 |

Документ определяет **границы ответственности и программные интерфейсы** служб, через которые
DKP-OS, DKP-CE и DKP-ACE взаимодействуют. Реализовывать все службы сразу не требуется: у каждой
указано фактическое состояние и категория из [ROADMAP_ADJUSTMENTS](ROADMAP_ADJUSTMENTS.md)
(A — сейчас, B — интерфейс сейчас, реализация позже, C — при интеграции).

## 0. Общие правила для всех контрактов

### 0.1 Слои и направление зависимостей
```
DKP-CE, DKP-ACE, студии  ──►  HostServices (версионированный фасад)  ──►  core/ (без Qt)
          │                                │
          └── UI-вклад ──►  shell/ (Qt): вкладки, панели, меню, палитра, тема, язык
```
* `core/` не импортирует Qt, оболочку, студии и подсистемы. Подсистемы не импортируют внутренности
  DKP-OS (`dkpreadeditor.mainwindow`, `studios.*`), только `HostServices` и опубликованные типы.
* **DKP-OS полностью работоспособна без DKP-CE и DKP-ACE.** Ни один модуль DKP-OS не импортирует
  `dkp_ce` или ACE; подсистема подключается через Plugin Lifecycle (контракт 14) и может отсутствовать.
* **Хост — источник истины** для ресурсов хоста (файлы, процессы, сеть, секреты, права, аудит).
  Подсистема может иметь собственные предметные правила (например, запрет самопроверки в CE), но не
  может расширить доступ к ресурсам хоста.

### 0.2 Фасад `HostServices`
```python
@dataclass(frozen=True)
class HostServices:
    api: ApiInfo                       # контракт 17: версии контрактов
    commands: CommandRegistryPort      # 1
    events: EventBusPort               # 2
    capabilities: CapabilityRegistryPort | None   # 3
    permissions: PermissionManagerPort # 4
    agents: AgentManagerPort | None    # 5
    sandbox: SandboxManagerPort | None # 6
    workspaces: WorkspaceManagerPort | None       # 7
    tasks: TaskSchedulerPort | None    # 8
    git: GitServicePort | None         # 9
    storage: StorageServicePort        # 10
    identity: IdentityServicePort | None          # 11
    audit: AuditServicePort            # 12
    network: NetworkServicePort | None # 13
    ui: UiIntegrationPort | None       # 15 (None в режиме без интерфейса)
    signing: ScopedSigning | None      # 16.1 подпись пакетов (host 1.4, D-083)

    def require(self, name: str, min_version: str): ...   # ошибка unsupported_contract
```
Необязательная служба равна `None`, если она не реализована. Подсистема обязана честно отключать
зависящие функции («нет песочницы — нет исполнения»), а не имитировать их.

**`HostServices` — не общий объект с доступом ко всему** (S-21 §4). Хост собирает отдельный
экземпляр для каждого модуля и каждого агентного сеанса:
* **минимальные полномочия** — в экземпляр попадают только службы и права, объявленные в манифесте
  модуля (`dkp-plugin.json`, контракт 14) или выданные сеансу агента; остальные поля — `None`;
* каждый порт уже **ограничен областью** модуля: Storage — только `data_dir(<пространство модуля>)`,
  Commands — только команды, разрешённые этому вызывающему, Events — только свои пространства имён
  для публикации, Workspaces — только выданные рабочие области;
* права — объекты `Grant` (контракт 4) с ресурсом, **сроком действия** и **отзывом**: отзыв действует
  немедленно, следующий вызов получает `permission_denied`;
* каждое решение о праве и каждый вызов с побочным эффектом — в **независимый аудит** (контракт 12),
  который модуль не может изменить;
* **совместимость версий** — `require(name, min_version)` до использования (контракт 17);
* **безопасное отключение** — `PluginHandle.deactivate()` и отзыв всех выданных прав; после
  отключения порты экземпляра отвечают `unavailable` (CT-PLG-003).

**Реализация (2M):** `core/host.py` — `build_host_services(manifest, …)` собирает фасад из портов с
областью (`ScopedCommands`, `ScopedEventBus`, `ScopedStorage`, `ScopedPermissions`, `ScopedAudit`,
`ScopedTasks`, `ScopedWorkspaces`, `ScopedGit`); тесты — `tests/contracts/test_ct_host.py`.

Контрактные тесты: CT-HST-001 модуль без права на службу получает `None`, а не службу; CT-HST-002
Storage одного модуля не видит данных другого; CT-HST-003 отзыв права действует до следующего вызова;
CT-HST-004 после `deactivate()` порты отвечают `unavailable`.

### 0.3 Общие соглашения
| Тема | Правило |
|------|---------|
| Идентификаторы | строка; UUID v4 (hex) для объектов, `<подсистема>.<объект>.<действие>` для команд и событий |
| Время | UTC, ISO 8601 с суффиксом `Z` в данных; `time.monotonic()` — только для интервалов |
| Ошибки | `ContractError(code, message, details)`; коды машинные (`permission_denied`, `not_found`, `conflict`, `unavailable`, `cancelled`, `invalid_params`, `unsupported_contract`, `budget_exceeded`); сообщение — для человека, без секретов |
| Отмена | `CancelToken` (`core/commands.py`); долгая операция принимает токен и проверяет его |
| Потоки | методы служб вызываются из потока интерфейса, если не сказано иное. Фоновый код не вызывает Qt и возвращает результат через Task Scheduler (контракт 8) |
| Данные | содержимое документов, секреты и пароли не попадают в события, аудит и журналы |
| Пути | абсолютные пути хоста; любая запись — через службы хоста (`core/safefile` под ними) |
| Совместимость | каждый контракт имеет версию `MAJOR.MINOR`; добавление необязательного поля — MINOR, иное — MAJOR (контракт 17) |

---

## 1. Command Registry

**Граница.** Единственный путь выполнения пользовательских действий для интерфейса, палитры,
скриптов, CLI и агентов (ADR-0003, инвариант 3 MASTER_ROADMAP_GPT). Не хранит состояние предметной
области; не выдаёт права (их проверяет контракт 4).

**Состояние DKP-OS:** IMPLEMENTED, версия 1.1 — `core/commands.py` (`Command`, `CommandRegistry`, `Caller`, `CancelToken`, `Work`, журнал с `correlation_id`; `submit` — неблокирующее исполнение через Task Scheduler; аудит вызовов агентов и модулей, fail-closed), `shell/commands_ui.py` (меню, сочетания). Тесты: `tests/contracts/test_ct_commands_async.py`, `test_ct_host.py`.

```python
class CommandRegistryPort(Protocol):           # версия 1.0
    def register(self, cmd: Command) -> Command: ...        # id: ^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$
    def unregister(self, id: str) -> None: ...
    def get(self, id: str) -> Command | None: ...
    def execute(self, id: str, params: dict | None = None, caller: Caller = ...,
                token: CancelToken | None = None) -> Any: ...
    def describe(self, caller: Caller | None = None) -> list[dict]: ...
# Command: id, title, handler(ctx, params), description, params (JSON Schema), result (JSON Schema),
#          context, permissions ⊆ {read, write, exec, net, ui, dangerous}, side_effects, undoable,
#          cancellable, category, shortcut
```
**Инварианты.** Пространство имён подсистемы: `community.*` (CE), `ace.*` (ACE); чужое пространство
регистрировать нельзя. Параметры проверяются схемой до вызова обработчика. Исключение обработчика →
`CommandError("failed")`, оболочка продолжает работать. Каждый вызов попадает в журнал (без
содержимого параметров).

**Критерий совместимости.** Команда подсистемы регистрируется, видна палитре, выполняется через
`execute` с проверкой прав и схемы; снятие подсистемы снимает все её команды.

**Контрактные тесты:** CT-CMD-001 регистрация в своём пространстве имён и отказ в чужом;
CT-CMD-002 параметры вне схемы → `invalid_params`; CT-CMD-003 права вызывающего проверяются для
агента (`permission_denied`); CT-CMD-004 исключение обработчика не роняет реестр; CT-CMD-005
отмена через `CancelToken`; CT-CMD-006 снятие подсистемы снимает её команды.

## 2. Event Bus

**Граница.** Уведомления «что произошло» между независимыми частями. Не управляющий канал: команда
через шину не выполняется. Доставка синхронная, в потоке издателя.

**Состояние DKP-OS:** IMPLEMENTED, версия 1.1 — `core/events.py` (`BUS`, шаблоны `a.*`, история, изоляция ошибок подписчиков, конверт `id`/`correlation_id`/`schema`, контекст `correlation()`, доставка из фоновых потоков в поток интерфейса через диспетчер `shell/host.py`, `ScopedEventBus` для подсистем). Тесты: `tests/contracts/test_ct_events.py`.

```python
@dataclass(frozen=True)
class Event:                       # версия 1.1 (поля 1.0: name, data, source, ts)
    name: str                      # <подсистема>.<объект>.<глагол>, напр. ce.contribution.submitted
    data: dict                     # только идентификаторы и метаданные
    source: str                    # издатель: "shell", "agents", "ce", "ace"
    ts: float
    id: str = ""                   # 1.1: уникальный идентификатор события
    correlation_id: str = ""       # 1.1: связь с командой или заданием
    schema: str = ""               # 1.1: "ce.contribution.submitted/1"

class EventBusPort(Protocol):
    def publish(self, name: str, data: dict | None = None, source: str = "", **envelope) -> Event: ...
    def subscribe(self, pattern: str, handler: Callable[[Event], None]) -> Subscription: ...
```
**Инварианты.** Подсистема публикует только в своём пространстве имён; ошибка подписчика не ломает
издателя; события подсистемы видны журналу хоста. Внутренняя шина подсистемы допустима, наружу — через
мост с переименованием (`contribution.submitted` → `ce.contribution.submitted`).

**Контрактные тесты:** CT-EVT-001 конверт заполняется (`id`, `ts`, `source`); CT-EVT-002 публикация
в чужое пространство имён отклоняется; CT-EVT-003 ошибка подписчика изолирована; CT-EVT-004 мост CE
переводит события и не передаёт содержимое документов; CT-EVT-005 отписка при снятии подсистемы.

## 3. Capability Registry

**Граница.** Что система **фактически** умеет: форматы, движки, поставщики ИИ, бэкенды песочницы,
языковые серверы — со статусом проверки. Не выполняет возможности, только описывает их.

**Состояние DKP-OS:** PARTIAL — возможности форматов (`core/formats.py`, 9 уровней ТЗ §6),
возможности вкладок (`core/tabs.py`), поставщики агентов (`agents/panel.PROVIDERS`), серверы LSP
(`studios/code/lsp.py`). Общего реестра нет. ADR-0012 требует его для движков.

```python
@dataclass(frozen=True)
class Capability:                  # версия 1.0
    id: str                        # "format.pdf.read", "agent.claude.session", "sandbox.container"
    provider: str                  # кто предоставляет
    version: str
    status: Literal["research", "experimental", "tested", "production", "unavailable"]
    requirements: tuple = ()       # зависимости: программы, права, оборудование
    reason: str = ""               # почему unavailable

class CapabilityRegistryPort(Protocol):
    def declare(self, cap: Capability) -> None: ...
    def withdraw(self, cap_id: str, provider: str) -> None: ...
    def query(self, prefix: str, min_status: str = "tested") -> list[Capability]: ...
```
**Инварианты.** Объявляется только проверенное (ТЗ §6, ADR-0012); недоступное — со статусом
`unavailable` и причиной; интерфейс не показывает функцию без возможности.

**Контрактные тесты:** CT-CAP-001 запрос по префиксу и минимальному статусу; CT-CAP-002 снятие
поставщика снимает его возможности; CT-CAP-003 `unavailable` содержит причину.

## 4. Permission Manager

**Граница.** Решает, может ли **вызывающий** (пользователь, агент, подсистема, плагин) выполнить
**операцию** над **ресурсом** хоста. Единственный арбитр доступа к файлам, процессам, сети и
секретам хоста. Предметные правила подсистем (CE: самопроверка) — вне его границы.

**Состояние DKP-OS:** IMPLEMENTED (v1, 2M) — `core/grants.py` (`Grant`, `Decision`, `PermissionManager`: default deny, срок, отзыв, подтверждение `*.dangerous`, решения в аудит, fail-closed, ресурсы `fs:` через Workspace Manager; `ScopedPermissions` без выдачи грантов); видимость команд для агента — `AgentPolicy` (`core/permissions.py`), оценка риска — `agents/policy.py`; уровень доступа агента к инструментам DKP OS выдаётся грантами (`agents/tools.sync_grants`). Тесты: `tests/contracts/test_ct_permissions.py`.

```python
@dataclass(frozen=True)
class Grant:                       # версия 1.0
    grant_id: str
    principal: str                 # "user", "agent:claude", "plugin:dkp-ce", "service:ace"
    operations: tuple              # "fs.read", "fs.write", "proc.exec", "net.connect", "secret.read", ...
    resources: tuple               # "fs:<workspace-id>/**", "net:host:api.github.com", "secret:ce.hub"
    expires_at: str | None = None
    confirm: bool = True           # требовать подтверждение пользователя при каждом действии

@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    grant_id: str = ""
    needs_confirmation: bool = False

class PermissionManagerPort(Protocol):
    def check(self, principal: str, operation: str, resource: str) -> Decision: ...       # без побочных эффектов
    def authorize(self, principal: str, operation: str, resource: str, *,
                  correlation_id: str = "", confirm: Callable[[str], bool] | None = None) -> Decision: ...
    def grants(self, principal: str) -> list[Grant]: ...
```
**Инварианты.** Default deny; `authorize` всегда пишет решение в аудит (контракт 12), при недоступном
аудите разрешающее решение не выдаётся (fail-closed, как в CE); правила изменяет только пользователь
через интерфейс хоста; опасные действия (`agents/policy.py`) требуют подтверждения при каждом вызове и
не покрываются постоянными грантами.

**Границы конкурентного выполнения** (QA-002-001): после подтверждения грант проверяется заново; фоновая часть операции перед стартом проверяет права ещё раз (`CommandRegistry.submit(guard=)`); отзыв во время выполнения фоновой части отменяет её вместе с процессами; уже начатая синхронная часть команды в потоке интерфейса не прерывается; завершённое действие задним числом не отменяется (откат — снимки и Git).

**Контрактные тесты:** CT-PRM-001 default deny; CT-PRM-002 грант с истёкшим сроком не действует;
CT-PRM-003 недоступный аудит → отказ; CT-PRM-004 подсистема не может выдать себе грант;
CT-PRM-005 опасная операция требует подтверждения даже при гранте; CT-PRM-006 ресурс вне рабочей
области отклоняется (с учётом символических ссылок).

## 5. Agent Manager

**Граница.** Подключение поставщиков ИИ и их запуск в двух стилях: **сеанс** (диалоговый агент с
инструментами: Claude Code, Codex) и **задание** (submit → результат: ACE, генерация CE). Не хранит
память и права поставщика (они в службах хоста).

**Состояние DKP-OS:** PARTIAL — события без поставщика (`agents/events.py`), адаптеры Claude Code (CLI, ADR-0015) и Codex (App Server), панель «Агент», журнал агентных операций; общая остановка `agent.stop_all` (`agents/__init__.py`, A7) по реестру процессов `core/processes.py` и задачам с признаком ИИ. Стиль «задание» и реестр поставщиков — нет.

```python
class AgentProvider(Protocol):             # версия 1.0
    id: str; name: str
    def capabilities(self) -> list[Capability]: ...        # контракт 3
    # стиль «сеанс»
    def start_turn(self, opts: RunOptions, approvals: ApprovalSink) -> AgentRunHandle: ...
    # стиль «задание» (совместим с протоколом ACE v1 DKP-CE)
    def submit(self, job: AgentJob) -> str: ...
    def status(self, job_id: str) -> JobStatus: ...
    def cancel(self, job_id: str) -> bool: ...
    def result(self, job_id: str) -> AgentJobResult: ...

@dataclass(frozen=True)
class AgentJob:
    job_type: str            # draft_spec | explain | split_task | propose_patch | propose_tests | translate | candidate_skill
    payload: dict
    workspace: str           # id рабочей области (контракт 7), не произвольный путь
    network: bool = False
    tools: tuple = ()
    budget: Budget = ...     # контракт 8
    expires_at: str = ""

@dataclass(frozen=True)
class AgentJobResult:
    job_id: str; status: str
    artifacts: tuple         # предложенные артефакты (kind, path, content|ref, sha256)
    provenance: dict         # provider, model, deterministic, version
    message: str = ""

class AgentManagerPort(Protocol):
    def register(self, provider: AgentProvider) -> None: ...
    def providers(self, style: Literal["session", "job"]) -> list[AgentProvider]: ...
    def stop_all(self, reason: str) -> int: ...   # независимая остановка всей ИИ-активности
```
**Инварианты.** Результат поставщика — недоверенные данные; применение — отдельное решение человека
через Workspace/Git. Все действия поставщика над ресурсами хоста идут через Permission Manager;
`stop_all` не зависит от поставщика. Нет скрытого облачного запасного пути.

**Границы `agent.stop_all`** (S-21 §6). Останавливаются все **зарегистрированные** управляемые
ИИ-процессы и задачи: ходы агентов панели (Claude Code, Codex App Server), их процессы-помощники
(MCP-сервер подтверждений), задания Agent Manager и задачи Task Scheduler с признаком ИИ, агенты,
запущенные командами DKP OS во встроенном терминале (`agent.claude_terminal`, `agent.codex_terminal`).
**Не останавливаются** и явно перечисляются пользователю: программы, которые пользователь сам запустил
в терминале или вне DKP OS (в том числе `claude` или `codex`, набранные вручную), — DKP OS их не
регистрирует и не может отличить от обычных программ; их можно завершить вручную (вкладка терминала,
«Завершить процесс»). После `stop_all` ни один зарегистрированный процесс не остаётся работать (без
процессов-сирот).

**Контрактные тесты:** CT-AGT-001 поставщик без возможности не предлагается; CT-AGT-002 результат
задания не изменяет файлы; CT-AGT-003 `stop_all` останавливает сеансы и задания всех поставщиков и
не оставляет процессов-сирот; CT-AGT-006 незарегистрированная программа в терминале не затрагивается
и указывается в отчёте `stop_all`;
CT-AGT-004 недоступный поставщик даёт `unavailable`, не ломая интерфейс; CT-AGT-005 совместимость с
`contracts/v1/ace_protocol.schema.json` DKP-CE (ACE ⇄ CE).

## 6. Sandbox Manager

**Граница.** Исполнение недоверенного кода (тесты вклада, код модели, инструменты агентов) с
**заявленными и проверенными** гарантиями. Не выбирает, что исполнять, — это решает вызывающий с
разрешения пользователя.

**Состояние DKP-OS:** PARTIAL, версия 1.0 (2N, S-25 §5, [ADR-0018](../adr/0018-sandbox-manager.md)) — `core/sandbox.py`: уровни `trusted-native`, `restricted-process`, `isolated`, `vm` (в коде — эти имена вместо `PROCESS`/`NAMESPACE`/`CONTAINER` ниже); реестр бэкендов, обнаружение возможностей с пробным запуском, политика без понижения уровня, запрошенные и обеспеченные пределы, сеансы, аудит, восстановление; isolated — AppContainer (Windows), bubblewrap (Linux); restricted-process — ограниченный токен с низким уровнем целостности (Windows), Landlock (Linux); порт `HostServices.sandbox`. VM пока недоступна (KL-041). Реализация CE не принимается (CE-F01…F04, F09). Тесты: `tests/contracts/test_ct_sandbox.py`.

```python
class IsolationLevel(StrEnum):             # версия 1.0
    NONE = "none"              # исполнение запрещено
    PROCESS = "process"        # отдельный процесс + лимиты; НЕ песочница для недоверенного кода
    NAMESPACE = "namespace"    # Linux: fs/net/pid namespaces, только нужные пути
    CONTAINER = "container"    # docker/podman, без сети, tmpfs, лимиты
    VM = "vm"

@dataclass(frozen=True)
class SandboxGuarantees:
    level: IsolationLevel
    fs_read: tuple             # что видно (только рабочая копия + окружение исполнения)
    fs_write: tuple            # только одноразовая копия
    network: bool              # False по умолчанию
    env: tuple                 # явный список переменных; секреты не передаются
    limits: dict               # wall_seconds, memory_mb, cpu, pids, disk_mb — применяются во время работы

class SandboxManagerPort(Protocol):
    def levels(self) -> list[SandboxGuarantees]: ...     # что реально доступно на этой машине
    def run(self, spec: SandboxSpec, token: CancelToken) -> SandboxResult: ...
```
**Инварианты.** Уровень ниже требуемого → отказ, а не «лучшее, что есть». `PROCESS` никогда не
выдаётся за песочницу недоверенного кода. Лимиты действуют во время работы (не проверяются после).
Окружение строится с нуля из списка. Вывод ограничен по объёму и проходит фильтр секретов.

**Контрактные тесты:** CT-SBX-001 сетевой запрос из песочницы не проходит; CT-SBX-002 чтение
`~/.ssh` и файлов вне рабочей копии невозможно; CT-SBX-003 переменные окружения хоста не видны;
CT-SBX-004 превышение времени прерывает процесс и его потомков; CT-SBX-005 оригинал рабочей копии не
меняется; CT-SBX-006 при отсутствии бэкенда — `NONE`, исполнение отключено. Тесты 001–005 обязательны
на каждой платформе, где уровень заявлен (PLATFORM-пропуск только если уровень там не заявлен).

## 7. Workspace Manager

**Граница.** Изолированные рабочие области: папка проекта, отдельная рабочая копия Git (worktree) для
задачи агента или вклада CE, временная область. Снимки и откат. Не управляет содержимым файлов.

**Состояние DKP-OS:** IMPLEMENTED (v1, 2M) — `core/workspaces.py` (`Workspace`, `WorkspaceManager`: проект из Code Studio, worktree и временные области в `data_dir("workspaces")`, `resolve`, снимки и откат через `core/snapshots.py`, `dispose`); учёт изменений агента — `agents/changes.py`. Тесты: `tests/contracts/test_ct_git_workspaces.py`.

```python
@dataclass(frozen=True)
class Workspace:                   # версия 1.0
    id: str
    root: str                      # абсолютный путь
    kind: Literal["project", "worktree", "scratch"]
    owner: str                     # "user", "agent:claude", "plugin:dkp-ce"
    repo: str | None = None        # корень основного репозитория (для worktree)
    branch: str | None = None
    base_commit: str | None = None

class WorkspaceManagerPort(Protocol):
    def project(self) -> Workspace | None: ...
    def create_worktree(self, repo: str, branch: str, base: str, owner: str) -> Workspace: ...
    def snapshot(self, ws_id: str, label: str) -> str: ...            # id снимка
    def changes(self, ws_id: str, snapshot_id: str) -> dict: ...
    def restore(self, ws_id: str, snapshot_id: str, paths: list[str] | None = None) -> list[str]: ...
    def dispose(self, ws_id: str) -> None: ...
```
**Инварианты.** Worktree создаются в `data_dir("workspaces")`, не рядом с репозиторием пользователя;
хуки репозитория не выполняются при создании worktree для недоверенного кода; основная рабочая копия
и защищённые ветки не меняются; удаление рабочей области не трогает основной репозиторий.

**Контрактные тесты:** CT-WSP-001 worktree создаётся в управляемом каталоге; CT-WSP-002 хук
`post-checkout` не выполняется; CT-WSP-003 снимок и откат без Git; CT-WSP-004 пути с `..` и
символические ссылки вне области отклоняются; CT-WSP-005 удаление области не меняет основной
репозиторий.

## 8. Task Scheduler

**Граница.** Фоновые операции с прогрессом, отменой, бюджетом, приоритетом и событиями: ходы
агентов, сетевые операции Git, снимки, индексация, задания ACE, прогоны песочницы. Не определяет,
**что** выполняется.

**Состояние DKP-OS:** IMPLEMENTED (v1, 2M) — `core/tasks.py` (`Budget`, `Priority`, `TaskSpec`, `TaskScheduler`, `TaskContext.run_process`; результат и события `task.*` в потоке интерфейса); процессы задач — `core/processes.py` (объекты заданий Windows, группы процессов POSIX, пределы памяти и доли процессора, файл учёта для восстановления после аварии). На нём — вызовы MCP и команды Git. Тесты: `tests/contracts/test_ct_tasks.py`.

```python
@dataclass(frozen=True)
class Budget:                      # версия 1.0
    wall_seconds: float | None = None
    memory_mb: int | None = None
    cpu_share: float | None = None
    disk_mb: int | None = None

class Priority(IntEnum):
    INTERACTIVE = 0; NORMAL = 1; BACKGROUND = 2; IDLE = 3      # IDLE — например, «сон» ACE

@dataclass(frozen=True)
class TaskSpec:                    # неизменяемая (ADR-0012)
    kind: str; owner: str; title: str
    budget: Budget = Budget(); priority: Priority = Priority.NORMAL
    correlation_id: str = ""

class TaskSchedulerPort(Protocol):
    def submit(self, spec: TaskSpec, work: Callable[[TaskContext], Any]) -> str: ...
    def cancel(self, task_id: str) -> bool: ...
    def status(self, task_id: str) -> TaskStatus: ...      # queued|running|done|failed|cancelled|budget_exceeded
    def list(self, owner: str | None = None) -> list[TaskStatus]: ...

class ScopedTasks:                 # порт HostServices.tasks; 1.1: служебные процессы модуля (ACE-P01)
    def start_process(self, argv: list[str], *, title: str = "", ai: bool = False, cwd=None, env=None,
                      stdout=None, stderr=None, budget: Budget | None = None,
                      low_priority: bool = False) -> ManagedProcess: ...
    def processes(self) -> list[dict]: ...                # только процессы модуля
```
**Инварианты.** Результат доставляется в поток интерфейса; отмена освобождает ресурсы и не оставляет
процессов-сирот; задачи `BACKGROUND` и `IDLE` уступают интерактивной работе; превышение бюджета →
`budget_exceeded`; события `task.started|finished|failed|cancelled`. Служебные процессы модуля (1.1) запускает
хост: дерево в объекте задания Windows или в своей группе процессов POSIX, учёт в реестре процессов от имени модуля
(признак `ai` — для `agent.stop_all`), завершение при отключении модуля и при восстановлении после аварии; чужие
процессы порт не учитывает и не завершает.

**Контрактные тесты:** CT-TSK-001 отмена без сирот (дерево процессов); CT-TSK-002 бюджет времени
прерывает задачу; CT-TSK-003 результат приходит в поток интерфейса; CT-TSK-004 приоритет
интерактивных задач; CT-TSK-005 `TaskSpec` неизменяема; CT-TSK-006 служебный процесс модуля — через порт `tasks`,
отключение модуля завершает его дерево, чужие процессы не затрагиваются.

## 9. Git Service

**Граница.** Операции с репозиториями через официальный `git`: состояние, различия, подготовка,
коммит, ветки, история, сеть, worktree. Не обходит хуки и защиту веток.

**Состояние DKP-OS:** IMPLEMENTED, версия 1.2 — `core/git.py` (`GitRepo` с worktree без хуков, исполнитель процессов задачи; 1.2 (C-022): `core.fsmonitor` всегда выключен, чтение не пишет индекс, `command_config` — репозиторий с внешними программами в настройках не читается без доверия пользователя, `init_repository`; прежний путь `studios/git/repo.py` — совместимость), панель «Git», команды `git.*` с фоновой частью (D-057, D-065). Тесты: `tests/test_git.py`, `tests/contracts/test_ct_git_workspaces.py`; CT-GIT-005 — хук `verify.py pre-push-hook` в репозитории DKP OS (`tests/test_verify.py`).

```python
class GitServicePort(Protocol):            # версия 1.0
    def open(self, path: str) -> GitRepo | None: ...
# GitRepo: status() -> Status, diff(path, staged), stage(paths), unstage(paths), discard(paths, remove),
#          commit(message, amend, all_changes) -> sha, branches(), create_branch(name), checkout(name),
#          log(n, path), show(rev), network_argv(op), merging(), mark_resolved(paths), abort_merge()
#          worktree_add(path, branch, base, run_hooks=False) / worktree_remove(path)   # 1.1, категория A
```
**Инварианты.** Хуки выполняются для операций пользователя (`--no-verify` не используется); для
worktree недоверенного кода хуки отключаются **до** checkout (`-c core.hooksPath=` у самой команды);
сетевые операции — отдельным процессом с выводом; запросы пароля в терминале отключены; отмена
изменений — после снимка (контракт 7).

**Контрактные тесты:** CT-GIT-001 разбор состояния porcelain v2; CT-GIT-002 коммит выполняет хуки
репозитория; CT-GIT-003 worktree без выполнения хуков; CT-GIT-004 недопустимое имя ветки
отклоняется; CT-GIT-005 push в репозитории DKP-OS проходит `verify.py pre-push-hook`.

## 10. Storage Service

**Граница.** Где и как подсистемы хранят данные: пространства имён в профиле (Stable и Development
разделены), миграции, экспорт, удаление, резервное копирование. Не навязывает формат данных подсистемы.

**Состояние DKP-OS:** IMPLEMENTED (v1, 2M) — `core/storage.py` (`StorageService`: `data_dir(namespace)` в профиле контура, `ScopedStorage` для подсистем, настройки-примитивы, экспорт, удаление, `backup_paths`, `export_backup` с манифестом SHA-256; storage 1.1 — восстановление из копии: `stage_restore`, `pending_restore`, `cancel_pending_restore`, `apply_pending_restore` при запуске, только данные пользователя, CT-STO-005), атомарная запись `core/safefile.py`; QSettings хоста, черновики восстановления, снимки; `tools/backup.py` — резерв репозитория. Тесты: `tests/contracts/test_ct_storage.py`.

```python
class StorageServicePort(Protocol):        # версия 1.0
    def data_dir(self, namespace: str) -> str: ...          # <профиль>/<namespace>, создаётся при первом вызове
    def settings(self, namespace: str) -> KeyValueStore: ... # примитивы; не секреты
    def write_atomic(self, path: str, data: bytes) -> None: ... # core/safefile
    def register_export(self, namespace: str, exporter: Callable[[], dict]) -> None: ...
    def register_eraser(self, namespace: str, eraser: Callable[[], None]) -> None: ...
    def backup_paths(self) -> list[str]: ...
```
**Инварианты.** Пространство имён подсистемы: `ce`, `ace`, `agents`, …; подсистема не пишет вне своего
пространства и в настройки хоста; секреты — только через контракт 11; миграции версионированы и
обратимы; удаление данных подсистемы не затрагивает данные хоста.

**Контрактные тесты:** CT-STO-001 Stable и Development получают разные каталоги; CT-STO-002 запись
вне пространства имён отклоняется; CT-STO-003 экспорт и удаление подсистемы; CT-STO-004 резервная
копия включает пространства подсистем.

## 11. Identity Service (и секреты)

**Граница.** Кто действует: локальный субъект профиля, псевдонимы, внешние учётные записи (Hub,
GitHub, OIDC) и их секреты в хранилище ОС. Не хранит пароли в файлах.

**Состояние DKP-OS:** PARTIAL, версия 1.2 (2I) — секреты: `core/secrets.py` (`SecretStore`, `ScopedSecrets`; Windows Credential Manager, Secret Service; Keychain macOS не используется; без незашифрованного запасного хранилища; отзыв, ротация, аудит без значений, скрытие значений; удаление с проверкой и три состояния значения — есть, нет, неизвестно: недоступность хранилища не считается отсутствием, QA-002-002/-R1); порт `identity` фасада `HostServices`. Учётные записи и субъекты (`local_subject`, `accounts`) — позже. Учётные записи Claude Code и Codex остаются у самих CLI. Тесты: `tests/contracts/test_ct_secrets.py`.

```python
class IdentityServicePort(Protocol):       # версия 1.0
    def local_subject(self) -> str: ...     # стабильный псевдонимный id профиля, без персональных данных
    def secret_get(self, key: str) -> str | None: ...   # key: "<namespace>.<name>"; хранилище ОС
    def secret_set(self, key: str, value: str) -> None: ...
    def secret_delete(self, key: str) -> None: ...
    def accounts(self, namespace: str) -> list[Account]: ...
```
**Инварианты.** Секреты только в хранилище ОС (Windows Credential Manager, Secret Service, Keychain);
недоступно хранилище — функция, требующая секрета, отключается (а не пишет открытым текстом); секрет не
попадает в аудит, журналы, события и сообщения об ошибках; доступ к секрету — через Permission
Manager (`secret.read`).

**Контрактные тесты:** CT-IDN-001 секрет не появляется в файлах профиля; CT-IDN-002 без хранилища ОС
функция отключается; CT-IDN-003 подсистема не читает секреты другого пространства имён.

## 12. Audit Service

**Граница.** Неизменяемый журнал значимых действий: кто, что, над чем, решение, когда, с какой
политикой; цепочка хешей для обнаружения подделки. Не хранит содержимое документов.

**Состояние DKP-OS:** IMPLEMENTED (v1, 2M) — `core/audit.py` (`AuditRecord`, `AuditService`: JSON Lines по дням в `data_dir("audit")`, цепочка SHA-256 по модели CE, `fsync`, восстановление после обрыва записи, `verify`, хранение 365 дней, fail-closed); журнал агентных операций (`agents/journal.py`) остаётся подробным представлением для интерфейса и связан с аудитом через `correlation_id`. Тесты: `tests/contracts/test_ct_audit.py`.

```python
@dataclass(frozen=True)
class AuditRecord:                 # версия 1.0
    id: str; ts: str
    actor: str                     # principal (контракт 4)
    operation: str; resource: str
    decision: Literal["allow", "deny", "done", "failed"]
    policy_version: str = ""
    correlation_id: str = ""
    metadata: dict = field(default_factory=dict)   # минимальные метаданные, без секретов и содержимого
    prev_hash: str = ""; integrity: str = ""        # SHA-256 цепочки

class AuditServicePort(Protocol):
    def append(self, record: AuditRecord) -> AuditRecord: ...    # вычисляет prev_hash/integrity
    def query(self, since: str = "", actor: str = "", limit: int = 500) -> list[AuditRecord]: ...
    def verify_chain(self, day: str | None = None) -> bool: ...
```
**Инварианты.** Только дописывание; недоступный аудит → fail-closed для разрешающих решений
(контракт 4); хранение по дням с удалением старше заданного срока; журнал агентов становится
представлением этого журнала.

**Контрактные тесты:** CT-AUD-001 изменение записи обнаруживается `verify_chain`; CT-AUD-002 в записи
нет секретов и содержимого документов; CT-AUD-003 сбой записи → отказ разрешающего решения.

## 13. Network Service

**Граница.** Исходящие соединения кода DKP-OS и подсистем: согласие пользователя, политика узлов,
только TLS для учётных данных, прокси, тайм-ауты, аудит. Не касается сети внешних программ (CLI
агентов, Git) — у них свои механизмы.

**Состояние DKP-OS:** PLANNED. Сеть — точечно (Tectonic по согласию, Git, CLI агентов).

```python
class NetworkServicePort(Protocol):        # версия 1.0
    def allowed(self, namespace: str, url: str) -> Decision: ...
    def request(self, namespace: str, method: str, url: str, *, json: dict | None = None,
                secret_key: str | None = None, timeout: float = 20.0,
                token: CancelToken | None = None) -> HttpResponse: ...
```
**Инварианты.** Сеть выключена по умолчанию для подсистемы, пока пользователь не включит её для
конкретного узла; учётные данные — только по `https`; заголовок авторизации не передаётся при
перенаправлении на другой узел; тело ответа ограничено по размеру; каждый запрос — в аудит (узел,
метод, код ответа, без тела).

Повторы запросов (DKP-CE v0.2.0 повторяет запросы при 502–504 и обрыве сети) — только для
идемпотентных методов или запросов с `Idempotency-Key`; скачивание файлов — потоком с ограничением
размера **до** записи на диск.

**Контрактные тесты:** CT-NET-001 без разрешения запрос отклоняется; CT-NET-002 секрет не уходит по
`http`; CT-NET-003 перенаправление на другой узел без авторизации; CT-NET-004 ограничение размера и
тайм-аут; CT-NET-005 запись в аудит без тела; CT-NET-006 ответ больше предела прерывается и на диск не
попадает; CT-NET-007 неидемпотентный запрос без ключа не повторяется.

## 14. Plugin Lifecycle

**Граница.** Как подсистема (CE, ACE, будущие плагины) обнаруживается, проверяется, включается,
загружается, отключается и удаляется. Не исполняет недоверенный код в процессе оболочки без решения
пользователя.

**Состояние DKP-OS:** PARTIAL (2M; менеджер модулей — S-25 §11, [ADR-0019](../adr/0019-subsystems-and-module-manager.md)) — манифест `dkp-plugin.json` (`core/plugins.py`, схема `docs/contracts/dkp-plugin.schema.json`), проверка совместимости, сборка `HostServices` и `PluginHandle.deactivate()` (`core/host.py`); менеджер модулей `core/modules.py`: встроенные модули (`modules/`) — в процессе через `HostServices`, модули `out-of-process` (встроенные и внешние) — отдельный процесс в песочнице isolated (`core/module_host.py`, D-080; ограничения — KL-042); окно «Подсистемы». Подписи пакетов нет. Внутренний API встроенных студий — `docs/PLUGIN_API.md`. Тесты: `tests/contracts/test_ct_host.py`.

```json
// dkp-plugin.json — манифест, версия 1.0
{
  "id": "dkp-ce", "name": "DKP Community Engine", "version": "0.2.0",
  "license": "AGPL-3.0-or-later",
  "requires": {"python": ">=3.12", "dkp_api": {"commands": ">=1.0,<2", "events": ">=1.1,<2", "storage": ">=1.0,<2"}},
  "optional": {"sandbox": ">=1.0,<2", "agents": ">=1.0,<2", "network": ">=1.0,<2"},
  "entry": "dkp_ce.host:activate",          // activate(services: HostServices) -> PluginHandle
  "namespaces": {"commands": "community", "events": "ce", "data": "ce"},
  "permissions": ["fs.read:workspace", "proc.exec:sandbox", "net.connect:hub"],
  "isolation": "in-process-ui | out-of-process",
  "default_enabled": false
}
```
Состояния: `discovered → verified (манифест, подпись, совместимость API) → enabled (решение
пользователя) → active → disabled → uninstalled`. `PluginHandle.deactivate()` снимает команды,
подписки, панели и останавливает задачи.

**Инварианты.** Включение — только по решению пользователя (по умолчанию выключено); несовместимая
версия API → не загружается, оболочка работает; сбой `activate` или подсистемы не мешает запуску
DKP-OS; отключение и удаление не оставляют команд, панелей и процессов; данные подсистемы удаляются
только по явному решению.

**Контрактные тесты:** CT-PLG-001 несовместимый `dkp_api` отклоняется; CT-PLG-002 исключение в
`activate` не мешает запуску; CT-PLG-003 `deactivate` снимает всё зарегистрированное; CT-PLG-004
запрошенные права показываются пользователю до включения; CT-PLG-005 DKP-OS работает без плагина.

## 15. UI Integration

**Граница.** Как подсистема добавляет интерфейс в оболочку: вкладки, панели, меню, страницы
настроек, элементы строки состояния — в теме и на языке хоста. Не управляет главным окном и
`QApplication`.

**Состояние DKP-OS:** PARTIAL — вкладки (`core/tabs.py`), панели (`shell/workspace.py`, терминал,
агент, Git), контекстные панели студий (`shell/contextual.py`), меню через `_act`, тема
(`theme.py`), язык (`i18n._t`). Порт модуля `ui` 1.1 (`shell/modules_ui.py`): `add_dock`, `locale`; с 1.1 — `add_tab` (вкладка документа по протоколу вкладки, общие действия — через `MainWindow.mtab`), `register_handler` (обработчик форматов в пространстве модуля), `add_menu`, `dialog_parent`, `status`, `current_tab`, `current_host_tab_path`; при отключении модуля снимаются панели, меню, обработчики и вкладки — несохранённые вкладки сначала пишут копию восстановления (ADR-0020, C-023).

```python
class UiIntegrationPort(Protocol):         # версия 1.0
    def add_tab(self, widget: QWidget, title: str, owner: str) -> TabHandle: ...
    def add_dock(self, object_name: str, title: str, widget: QWidget, area: str, owner: str) -> DockHandle: ...
    def add_menu(self, title: str, command_ids: list[str], owner: str) -> MenuHandle: ...
    def add_settings_page(self, title: str, widget_factory: Callable[[], QWidget], owner: str) -> None: ...
    def locale(self) -> str: ...                    # ru | en | he; направление RTL у he
    def theme_tokens(self) -> dict[str, str]: ...   # ключи theme.color(...)
    def on_theme_changed(self, cb: Callable[[], None]) -> Subscription: ...
```
**Инварианты.** Подсистема не создаёт `QApplication`, не задаёт таблицу стилей приложения и не меняет
язык хоста; объекты Qt создаются только в потоке интерфейса; `objectName` панелей уникальны
(`ce.*`), раскладка сохраняется хостом; команды меню — только из реестра (контракт 1).

**Контрактные тесты:** CT-UI-001 вкладка и панель подсистемы появляются и снимаются; CT-UI-002 смена
темы хоста применяется к подсистеме; CT-UI-003 подсистема не меняет таблицу стилей приложения;
CT-UI-004 RTL на иврите.

## 16. Memory and Skill Exchange

**Граница.** Обмен проверенными навыками между CE и ACE и пространства памяти ACE. Личная память не
покидает устройство; общий каталог — только проверенные и разрешённые материалы.

**Состояние DKP-OS:** нет. Основа — `contracts/v1/skill_package.schema.json` DKP-CE (manifest,
payload, tests, README в ZIP) и ACE §04–§05 (слои памяти, процедурные навыки).

```json
// skill.json — версия 1.0 (расширение схемы CE)
{
  "id": "uuid", "name": "...", "version": 3,
  "applicability": "...", "tests_ref": "tests.json",
  "source": {"kind": "contribution|ace_memory|manual", "ref": "...", "consent_ref": "..."},
  "license": "AGPL-3.0-or-later",
  "provenance": {"authors": [...], "ai": {"provider": "...", "model": "..."}},
  "executable": false,                           // исполняемый навык — только после проверки и разрешения
  "signature": {"status": "unsigned"},      // не учитывается: подпись — запись signature.json, статус — DKP OS (16.1)
  "revoked": {"at": null, "reason": ""}
}
```
```python
class MemoryServicePort(Protocol):         # версия 1.0 (ACE)
    def spaces(self) -> list[str]: ...                   # "user:<subject>", "project:<workspace-id>"
    def put(self, space: str, record: MemoryRecord) -> str: ...
    def search(self, space: str, query: str, limit: int = 20) -> list[MemoryRecord]: ...
    def delete(self, space: str, record_id: str) -> None: ...
    def export(self, space: str) -> bytes: ...
```
**Инварианты.** Пространства проектов изолированы; импорт пакета — проверка архива (пути, размеры,
символические ссылки), схемы, лицензии и подписи; исполняемый навык не исполняется без Sandbox
Manager и разрешения; отзыв источника помечает зависимые навыки.

**Согласование с DKP-CE v0.2.0** (схема пакета 1.1: `tags`, `compatibility`, `dependencies`,
`metadata`, `origin`). Поля 1.1 принимаются как необязательные, но:
* **глобальная идентичность** навыка — `<пространство>/<имя>@<версия>` и SHA-256 содержимого пакета;
  зависимости указываются по ней, а не по локальному `skill_id` одного Hub (в CE v0.2.0 —
  только локальный `skill_id`, KL-CE-013);
* идентификатор из каталога Hub — данные, а не путь: имя файла в кэше строится из хеша содержимого;
* `metadata` и `origin` — ограничены по глубине и размеру, не исполняются и не влияют на права;
* подтверждение источника (`reviewer_verified`) — отдельное явное действие пользователя, а не общий
  вопрос «импортировать?».

**Контрактные тесты:** CT-SKL-001 архив с выходом за каталог отклоняется; CT-SKL-002 неподписанный
пакет помечен и не исполняется; CT-SKL-003 отзыв инвалидирует зависимые; CT-SKL-004 идентификатор
каталога с `../` или разделителями пути не влияет на место записи; CT-SKL-005 зависимость разрешается
по глобальному идентификатору и хешу между двумя экземплярами Hub; CT-MEM-001 запись одного проекта
не находится из другого; CT-MEM-002 экспорт личной памяти не включается в пакет навыка.

### 16.1 Подпись пакетов — служба `signing` 1.0 (D-083)

**Состояние DKP-OS:** IMPLEMENTED — `core/signing.py`, порт `HostServices.signing` (host 1.4), окно
«Доверенные издатели» (`shell/signing_ui.py`, команда `signing.trust`). Тесты:
`tests/contracts/test_ct_signing.py`, сценарий C — `tests/scenarios/test_scenario_c_signed_skill.py`.

```python
# core/signing.py — версия 1.0
FORMAT = "dkp-package-signature/1"           # запись signature.json внутри ZIP
def verify_bytes(data: bytes, trust: TrustStore, scope: str) -> SignatureCheck: ...
def sign_bytes(data: bytes, private_raw: bytes, publisher: str, scope: str) -> bytes: ...
def read_signature(data: bytes) -> dict | None: ...           # для показа пользователю до решения о доверии

@dataclass(frozen=True)
class SignatureCheck:
    status: str          # verified | untrusted_key | invalid | unsigned
    scope: str; key_id: str; publisher: str; reason: str; package_sha256: str; checked_at: str

class TrustStore:        # список пользователя; модули только читают
    def list(self) -> list[dict]: ...
    def get(self, key_id: str) -> dict | None: ...
    def allows(self, key_id: str, scope: str) -> bool: ...
    def add(self, public_key: str, publisher: str, scopes=("*",), *, actor="user") -> dict: ...
    def remove(self, key_id: str, *, actor="user") -> bool: ...

class ScopedSigning:     # порт модуля (optional "signing")
    def verify_package(self, package: str | bytes, scope: str) -> dict: ...
    def trusted(self, key_id: str, scope: str) -> bool: ...
    def signing_key(self, scope: str) -> dict: ...              # нужен грант signing.sign
    def sign_bytes(self, package: bytes, scope: str, publisher: str = "") -> bytes: ...   # нужен signing.sign
```
**Инварианты.** Подписываются имена и SHA-256 всех записей, кроме `signature.json`, вместе с форматом,
областью, идентификатором ключа и именем издателя: изменение, добавление, удаление или переименование записи,
перенос подписи в другую область или подмена имени издателя дают `invalid`. Неизвестный ключ или ключ другой
области — `untrusted_key` (подпись тогда ничего не доказывает). Статус из манифеста пакета не учитывается.
Доверенных ключей по умолчанию нет; повреждённый список доверия — никому не доверять, изменения — отказ
(`failed`), а не перезапись. Закрытый ключ модуля — в Secret Store DKP OS в пространстве модуля
(`<namespaces.data>.signing.ed25519`); право `signing.sign` проверяется при каждом вызове, его отзыв действует
сразу. Добавление и удаление доверия, создание ключа и подпись — в аудите.

**Контрактные тесты:** CT-SIG-001 статус, объявленный пакетом, ничего не значит; CT-SIG-002 подпись
доверенного ключа своей области — `verified`, имя издателя — из списка пользователя; CT-SIG-003 любое изменение
состава, содержимого, области, имени издателя — `invalid`; CT-SIG-004 неизвестный ключ или чужая область —
`untrusted_key`; CT-SIG-005 список доверия: аудит, отказ при повреждении; CT-SIG-006 порт модуля: подпись только
при `signing.sign`, отзыв — со следующего вызова, после отключения — `unavailable`.

## 17. API Versioning

**Граница.** Версии контрактов, проверка совместимости при подключении, правила изменения.

**Состояние DKP-OS:** IMPLEMENTED (2M) — `core/api.py` (таблица версий, `ApiInfo`, `ContractError`), снимок сигнатур `tests/contracts/api_snapshot.json` и `tools/api_snapshot.py`, журнал совместимости [CONTRACT_COMPATIBILITY_LOG](CONTRACT_COMPATIBILITY_LOG.md). Тесты: `tests/contracts/test_ct_api.py`.

```python
# core/api.py — версия 1.0
CONTRACTS: dict[str, str] = {"commands": "1.0", "events": "1.1", "storage": "1.0", "audit": "1.0", ...}

@dataclass(frozen=True)
class ApiInfo:
    contracts: dict[str, str]
    def supports(self, contract: str, spec: str) -> bool: ...     # ">=1.0,<2"
```
**Правила.** MINOR — только обратно совместимые добавления (новые необязательные поля и методы);
MAJOR — всё остальное, с периодом поддержки предыдущей MAJOR не меньше одного выпуска DKP-OS;
изменение контракта сопровождается изменением его контрактных тестов и записи в этом документе;
JSON Schema данных (`$id` с версией) хранятся в `docs/contracts/` и проверяются тестами.

**Контрактные тесты:** CT-API-001 таблица версий соответствует фактическим модулям; CT-API-002
`supports()` корректно сравнивает диапазоны; CT-API-003 изменение публичной сигнатуры без изменения
версии ловится тестом-снимком сигнатур.

---

## 18. Сводка контрактных тестов

Каталог `tests/contracts/` (DKP-OS, файлы `test_ct_*.py`; Gate 2: контракты 2, 7, 8, 9, 10, 12, 17 —
реализованы в 2M) и будущий пакет `dkp_contract_tests` для подсистем: те же тесты
запускаются против реализации хоста (DKP-OS CI) и против двойников (CI Z.ai), чтобы подсистема
проверяла совместимость, не имея доступа к хосту.

| Контракт | Тесты | Где запускаются |
|----------|-------|-----------------|
| 1 Command Registry | CT-CMD-001…006 | DKP-OS, CE |
| 2 Event Bus | CT-EVT-001…005 | DKP-OS, CE |
| 3 Capability Registry | CT-CAP-001…003 | DKP-OS, CE, ACE |
| 4 Permission Manager | CT-PRM-001…006 | DKP-OS |
| 5 Agent Manager | CT-AGT-001…005 | DKP-OS, ACE |
| 6 Sandbox Manager | CT-SBX-001…006 | DKP-OS (Windows и Linux раздельно) |
| 7 Workspace Manager | CT-WSP-001…005 | DKP-OS |
| 8 Task Scheduler | CT-TSK-001…006 | DKP-OS |
| 9 Git Service | CT-GIT-001…005 | DKP-OS |
| 10 Storage Service | CT-STO-001…004 | DKP-OS, CE |
| 11 Identity Service | CT-IDN-001…003 | DKP-OS |
| 12 Audit Service | CT-AUD-001…003 | DKP-OS, CE |
| 13 Network Service | CT-NET-001…005 | DKP-OS |
| 14 Plugin Lifecycle | CT-PLG-001…005 | DKP-OS, CE |
| 15 UI Integration | CT-UI-001…004 | DKP-OS, CE |
| 16 Memory and Skill Exchange | CT-SKL-001…003, CT-MEM-001…002 | CE, ACE |
| 16.1 Подпись пакетов | CT-SIG-001…006 | DKP-OS |
| 17 API Versioning | CT-API-001…003 | DKP-OS |
