# DKP-ACE — Adaptive Compute Engine для DKP OS (v0.2.0)

Локальная вычислительная и обучающаяся среда DKP-OS
(https://github.com/anahronic/DKP-OS, миссия: https://dikenocracy.com):
инференс, долговременная память, искусственный сон, навыки и контролируемые
эксперименты — самостоятельный модуль, встраиваемый в DKP-OS интегратором
(Claude). Лицензия AGPL-3.0-or-later (см. LICENSE, NOTICE). DKP-OS и
DKP-CE v0.2.0 не изменялись.

## Что нового в v0.2.0 (DKP-ACE-DEV-002)
- **Dynamic Compute Engine**: решения планировщика ПРИМЕНЯЮТСЯ к
  реальному исполнению (флаги бэкенда доказуемы по аргументам
  процесса; cpu_only = LLM на CPU, не подмена статистикой; nice-
  приоритеты; периодическая переоценка; гистерезис; устройство
  отдельно от модели; запрошенный профиль отдельно от применённого
  плана).
- **Colibri-адаптер** (JustVugg/colibri, Apache-2.0): иерархический
  MoE-движок (VRAM/RAM/NVMe) — coli serve, телеметрия /health+
  /metrics, стриминг, отмена; контрактные тесты против стаба
  документированного API.
- **Memory Engine**: РЕАЛЬНАЯ семантика — GGUF-embedding через
  llama-server и локально обучаемый SGNS; гибридный поиск (RRF +
  косинус), ранжирование по релевантности/достоверности/
  происхождению/свежести; здоровье знаний; смена embedding-модели =
  переиндексация.
- **Dream Engine**: нейросетевая консолидация (mode=neural, локальная
  LLM: резюме/закономерности/процедуры, gate происхождения —
  нейровыводы никогда не становятся verified) + транзакционный сон
  (staging; отмена на любой фазе не теряет исходные записи).
- **Learning Engine**: настоящий нейротренер (torch CPU): компактный
  трансформер + настоящая LoRA-математика (база заморожена,
  адаптеры отдельно); сплиты по независимым источникам, дедупликация,
  проверка утечки, checkpoint/отмена/лимиты, честное измерение
  забывания; QLoRA-гейт по CUDA; автоактивация запрещена.
- **Evolution Lab**: LLM-анализ синтетического кода по явному заданию
  человека (гипотезы/патч-текст/план с измеримыми критериями),
  независимый фиксированный оценщик; сгенерированный код НЕ
  исполняется; автономного цикла нет.
- **E1–E5 v2** — фактические измерения: применение профилей доказано
  /proc/cmdline; гибридная память 0.625–0.875 grounded vs 0.0 без
  памяти; LoRA +6.86/забывание +4.61; DB-vs-neural консолидация
  (0 ложных воспоминаний); LLM-предложения на стенде (серия
  испытаний, отрицательные результаты сохранены).

## Возможности v0.1.0
- **Независимое вычислительное ядро**: статистическая n-граммная модель
  (реальный локальный язык, обучение на разрешённом корпусе, честные
  метрики perplexity, детерминизм по seed, стриминг, отмена) — всегда
  офлайн; **плюс** реальный LLM-путь: llama.cpp (llama-server) через
  loopback, CPU-обязателен, GGUF-модели регистрирует пользователь
  (sha256/размер/лицензия; веса в поставку не входят).
- **Оборудование**: инвентаризация CPU/RAM/GPU/NPU/диски/температуры
  (psutil + nvidia-smi); недоступный датчик — честный unknown;
  мониторинг с предохранителями OOM/thermal.
- **Ресурсы**: детерминированные профили interactive/balanced/idle/
  CPU-only; решения с журналом причин; гистерезис переключений; GPU —
  только при реальных операторах; SSD — только хранение.
- **Память (5 слоёв)**: working/episodic/semantic/procedural/parametric;
  происхождение, TTL, согласие/цель, статусы проверки; изоляция
  user:/project:/synthetic: пространств; противоречия не перезаписываются;
  секреты на входе отклоняются; FTS5-поиск + scope-проверка до выдачи.
- **Сон**: машина состояний WAKE→QUIESCE→SLEEP→DREAM→VERIFY→RESUME;
  дедупликация, TTL-очистка, индексация, синтетические гипотезы DREAM в
  отдельном пространстве (никогда не факты без проверки), контрольные
  точки, отмена, транзакционный commit.
- **Обучение L1–L4**: L1 retrieval (verified-only), L2 навыки из
  проверенного опыта, L3 детерминированные профили, L4 экспериментальные
  адаптеры: реальное n-грамм дообучение с честными метриками до/после и
  контролем забывания; LoRA — рецепт + BLOCKED без стенда (никакой
  имитации обучения).
- **Навыки**: формат контракта 16 + совместимость с пакетами CE v0.2.0;
  валидация ZIP (path traversal, zip-бомба, symlink, дубли, хеш);
  неподписанные/неподтверждённые — карантин; отзыв каскадом; личная
  память не экспортируется.
- **Лаборатория**: сравнение заявленных кандидатов изолированным стендом
  (отдельный процесс, таймаут); независимый оценщик; решения только
  rejected / eligible_for_human_review — автоактивации нет;
  недоверенные кандидаты заблокированы до Sandbox Manager.
- **Нормативный шлюз**: deny-by-default, гранты principal/operation/
  resource/expiry/budget, fail-closed при отказе аудита, запрещённые
  операции (self.optimize, human.manage, participation.optimize…)
  недоступны никому; автономная оптимизация ВЫКЛЮЧЕНА (AI-SUBJECT §6).
- **GUI (12 экранов)**: обзор/чат (стриминг, стоп)/оборудование/ресурсы/
  память/сон/навыки/обучение/лаборатория/задания/настройки/справка;
  RU/EN/HE + RTL, светлая/тёмная темы; длительный I/O вне UI-потока;
  видимый Stop All.
- **CLI**: doctor, chat, models, memory, sleep, skills, learning, lab,
  jobs, serve, benchmark, export, restore — те же use cases, что GUI.
- **CE-адаптер**: HTTP API протокола ACE v1 (127.0.0.1, Bearer-токен без
  записи в БД, rate limit, лимиты) — совместим с HTTPACEProvider
  DKP-CE v0.2.0 (проверено реальным interop-тестом по HTTP).

## Быстрый старт
```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .            # ядро + GUI (psutil, PySide6)
pip install -e .[dev]       # + тесты и HTTP-адаптер
python -m dkp_ace           # GUI standalone
dkp-ace doctor              # диагностика окружения
QT_QPA_PLATFORM=offscreen python -m pytest tests -q   # тесты (157 passed)
# эксперименты (только фактические измерения):
dkp-ace benchmark e1   # инференс: 3 повтора, median/p95 TTFT, RAM
```

## Реальный LLM (llama.cpp)
Веса моделей НЕ входят в поставку — пользователь регистрирует локальный
GGUF (лицензию модели проверяет пользователь):
```bash
# собрать llama-server (см. docs/INSTALL_RU.md) и положить GGUF:
dkp-ace models --register ./qwen2.5-0.5b-instruct-q4_k_m.gguf --license "Apache-2.0"
dkp-ace models --start                       # запуск бэкенда (loopback)
dkp-ace chat "объясни консолидацию памяти"   # реальная генерация
```
Фактический замер на стенде (2 ядра CPU, офлайн): Qwen2.5-0.5B-Instruct
q4_k_m — **21.7 ток/с, p95 TTFT 0.34 с** (evidence/benchmarks/
e1_llm_qwen2.5-0.5b_q4km.json; tools/run_llm_experiment.py).

## Структура
`src/dkp_ace` (domain/application/policy/ports/adapters/storage/api/cli/
ui/i18n/benchmark; ядро без Qt) • `lab_candidates` (стенд + 2 кандидата) •
`tests` (unit/integration/contract/ui/security/benchmark) • `docs`
(IMPLEMENTATION_REPORT, REQUIREMENTS_TRACEABILITY, BENCHMARK_REPORT,
HOST_CONTRACT_MAPPING, SECURITY_REPORT, KNOWN_LIMITATIONS, SBOM,
INSTALL_RU, LEARNING_RU, CLAUDE_PENDING_TASKS) • `evidence`
(test-logs, benchmarks) • `contracts` • `tools` • `constraints` • CI.

Интеграция в DKP-OS: docs/HOST_CONTRACT_MAPPING.md и
CLAUDE_PENDING_TASKS.md; автономная оптимизация отключена до решения
владельца (AI-SUBJECT §6.1–6.2).
