# IMPLEMENTATION_REPORT — DKP-ACE v0.1.0 (DKP-ACE-DEV-001)

Дата: 2026-12-02. Задача: DKP-ACE-DEV-001 — практическая реализация
самостоятельного DKP-ACE (GUI, ядро, локальный инференс, память, сон,
навыки, ресурсы, лаборатория). Интеграционные задачи — за Claude
(CLAUDE_PENDING_TASKS.md). DKP-OS и DKP-CE не изменялись.

## Этапы ROADMAP (ACE-0S…ACE-11S) и фактические статусы

| Этап | Результат | Статус | Evidence |
|---|---|---|---|
| ACE-0S | Порты/ADR/модель угроз/инвентаризация | IMPLEMENTED | src/dkp_ace/ports (17 контрактов), docs/ADR, docs/HOST_CONTRACT_MAPPING, docs/SECURITY_REPORT |
| ACE-1S | Реальный локальный инференс, каталог, потоковый чат | IMPLEMENTED | n-грамм движок (реальный) + llama.cpp: реальная генерация Qwen2.5-0.5B офлайн 21.7 ток/с; отмена, стриминг; evidence/benchmarks/e1* |
| ACE-2S | Внешний шлюз, бюджеты, аудит, остановка | IMPLEMENTED | policy/gateway (default deny, fail-closed), аудит-цепочка SHA-256, stop_all с дочерними процессами; tests/security |
| ACE-3S | Память (5 типов), поиск, происхождение, экспорт/удаление | IMPLEMENTED | application/memory_service, FTS5+scope, TTL, противоречия, секреты отклоняются; tests/unit + E2 |
| ACE-4S | Телеметрия, профили, планировщик, fallback | IMPLEMENTED | adapters/hardware (psutil+nvidia-smi, honest unknown), resource_service (детерминированные решения, гистерезис, предохранители); E1 |
| ACE-5S | Сон, консолидация, версии, checkpoint | IMPLEMENTED | sleep_service: WAKE→QUIESCE→SLEEP→DREAM→VERIFY→RESUME, checkpoint, отмена, синтетика отдельным пространством; E4 |
| ACE-6S | Каталог навыков, CE schema, карантин | IMPLEMENTED | skill_service: контракт 16 + CE v1.1 маппинг, валидация ZIP, карантин, отзыв каскадом; CT-SKL, CT-MEM |
| ACE-7S | Лаборатория сравнения заявленных кандидатов | IMPLEMENTED | lab_service + lab_candidates: изолированный стенд, независимый оценщик, rejected/eligible; БЕЗ автоактивации; E5 |
| ACE-8S | Адаптер, датасеты, replay, evaluator | PARTIAL: n-грамм адаптер — реальный (E3: ppl 406M→1.76); LoRA — BLOCKED (стенд/GPU/данные — интегратор), рецепт воспроизводим | learning_service, docs/LEARNING_RU.md |
| ACE-9S | Замена модели, миграции, восстановление | IMPLEMENTED | Storage: schema_version, backup API + контрольные суммы, verify/restore с проверкой повреждений; model_swap_check; AT-12 |
| ACE-10S | GUI, API, сквозные сценарии | IMPLEMENTED (standalone) | 12 экранов (offscreen-тесты), HTTP-адаптер CE v1 (реальный interop с HTTPACEProvider DKP-CE v0.2.0 по loopback HTTP), CLI 13 команд |
| ACE-11S | Полный ZIP, SBOM, матрица, отчёты | IMPLEMENTED | этот архив: MANIFEST.sha256, docs/*, evidence/*; сборка из чистой распаковки проверена |

## Тесты (фактический прогон)

**157 passed, 0 failed** (evidence/test-logs/test_run_20261202T201943Z.txt;
exit 0; QT_QPA_PLATFORM=offscreen). Состав: unit (домен/политика/
хранилище/память/сон/навыки), integration (реальное оборудование,
реальная генерация, лаборатория, API CE interop по HTTP), contract
(CT-CMD/EVT/CAP/AUD/STO/API/MEM/SKL; схемы ACE v1 и CE v1.1), ui
(offscreen 12 экранов, RTL, темы), security (инъекции, секреты,
изоляция, stop_all без сирот, fail-closed), benchmark (E1–E5).
Повторная проверка: `QT_QPA_PLATFORM=offscreen python -m pytest tests -q`.

Явно: число тестов — это проверка корректности кода, а НЕ доказательство
эффективности обучения; эффективность — только в BENCHMARK_REPORT.

## Ключевые технические решения

1. **Два честных движка**: статистическая n-граммная модель (ядро, всегда
   офлайн, обучаемая на разрешённом корпусе, реальные метрики) и
   llama.cpp через loopback для настоящих LLM; ни один не имитирует
   другой; capabilities объявляют только фактическое.
2. **17 контрактов HostServices** типизированы в ports; standalone
   реализует те же порты локально; embedded передаёт службы хоста как
   есть, отсутствующая => функция отключается (никакой подмены).
3. **Память со scope-изоляцией до выдачи**: FTS-поиск с фильтром
   пространства в SQL; противоречия помечаются, не перезаписываются;
   секреты отклоняются на входе; DREAM-синтетика навсегда synthetic.
4. **Нормативный шлюз**: policy_default.json (ace-1.0.0): гранты с
   сроком/бюджетом; denied_operations (self.optimize, human.manage,
   participation.optimize, release.sign…) недоступны никому;
   fail-closed при отказе аудита (тест).
5. **Лаборатория без самоулучшения**: только заявленные кандидаты,
   отдельный процесс-стенд, независимый оценщик, решение
   eligible_for_human_review; API активации не существует по построению.
6. **Реальное обучение с честными метриками**: perplexity до/после,
   holdout по источникам, replay-контроль забывания; включение адаптера
   — только явное действие человека.

## Известные ограничения и переданное интегратору

- LoRA-стенд, GPU/NPU, подписи пакетов, Sandbox Manager, keyring,
  продакшн-разворачивание — CLAUDE_PENDING_TASKS.md.
- Полный перечень ограничений — docs/KNOWN_LIMITATIONS.md.
- Нормативные блокеры (AI-SUBJECT §6.1–6.2) не сняты: автономная
  оптимизация выключена; это решение владельца, не техники.
