# REQUIREMENTS_TRACEABILITY — DKP-ACE v0.2.0 (DKP-ACE-DEV-002)

Матрица §§1–10 ТЗ DEV-002 → код → тесты/эксперименты → evidence →
статус. Базовая трассировка R01–R17 v0.1.0 остаётся в силе
(REQUIREMENTS_TRACEABILITY.md).

| § | Требование | Код | Проверка | Evidence | Статус |
|---|---|---|---|---|---|
| 1 | ResourceService → реальное исполнение | compute_plan.py, resource_service.py (план), model_service.apply_decision / _apply_decision_on_boundary | test_compute_engine (12), E1 v2 | e1_v2.json (флаги в /proc/cmdline) | IMPLEMENTED |
| 1 | Применение профилей / адаптация CPU-потоков | -t плана при запуске бэкенда | E1 v2: -t 1/-t 2 в аргументах процесса, 19.8→21.6 ток/с | e1_v2.json | IMPLEMENTED |
| 1 | Управление GPU-бэкендами | -ngl (llama.cpp), --gpu/--vram (Colibri), device cpu/auto/cuda/vulkan | unit-тесты профилей; фактические GPU — целевая машина (KL-017) | test_compute_engine | IMPLEMENTED (GPU-стенд — интегратор) |
| 1 | RAM/VRAM/SSD средствами движков | mmap llama.cpp (mlock убран: убивает процесс), --ram/--vram/--auto-tier Colibri | llamacpp.build_argv, colibri.build_argv + контрактный тест | код + тесты | IMPLEMENTED |
| 1 | Приоритеты задач | nice процесса бэкенда (NICE_LEVELS) | test_nice_levels | код | IMPLEMENTED |
| 1 | Периодическая переоценка | ResourceService.start_reevaluation (фоновый поток) | test_reevaluation_loop | код + тест | IMPLEMENTED |
| 1 | Гистерезис | cooldown + plan_signature | test_hysteresis / test_plan_signature | код + тесты | IMPLEMENTED |
| 1 | Модель отдельно от устройства | ComputePlan.device ≠ ModelInfo | test_cpu_only_plan_keeps_llm_on_cpu | код + тесты | IMPLEMENTED |
| 1 | cpu_only = настоящая LLM на CPU | decide(): llamacpp+gpu_layers=0 | test_cpu_only…, E1 v2 | e1_v2.json | IMPLEMENTED |
| 1 | Контекст при переключении бэкенда | история в ChatService, перепрефилл (KV-кэш НЕ мигрируется — честно) | документировано; тест generate-границы | ADR-0005 | IMPLEMENTED (честная семантика) |
| 1 | Не заявлять миграцию при смене отображения | applied=True только после реального перезапуска; RuntimeState | test_plan_needs_restart | e1_v2.json | IMPLEMENTED |
| 2 | Colibri: изучение исходного кода | JustVugg/colibri (Apache-2.0) изучен: coli serve/OpenAI SSE/--ram/--vram/--auto-tier//health//metrics | — | docs/INSTALL_RU §6 | DONE |
| 2 | Адаптер (модели/запуск/остановка/телеметрия/стриминг/отмена/RAM-VRAM-SSD/capabilities) | adapters/colibri.py | test_colibri_adapter (11, стаб документированного API) | код + тесты | IMPLEMENTED (реальный запуск — целевая машина) |
| 2 | Не требовать больших GLM-моделей в разработке | модели НЕ скачивались; стаб-контракт | — | KL-016 | DONE |
| 3 | FTS5 сохранён | memory_search_fts без изменений | прежние тесты | v0.1.0 | DONE |
| 3 | Локальный embedding-провайдер | LlamaEmbeddingProvider (GGUF, реальная нейросеть) + LocalSGNSEmbedder (обучаемый SGNS) | test_memory_engine | e2_v2.json | IMPLEMENTED |
| 3 | Гибридный семантический+лексический поиск | MemoryEngine.search: RRF + косинус | test_hybrid_fuses…, E2 v2 | e2_v2.json: гибрид 0.625–0.875 vs 0.0 лексика | IMPLEMENTED |
| 3 | Ранжирование (релевантность/достоверность/происхождение) | _rank с компонентами | test_ranking_prefers_verified | e2_v2.json | IMPLEMENTED |
| 3 | Долговременное хранение проверенного опыта | verified-записи + evidence | прежние тести + E2 | e2_v2.json | DONE |
| 3 | Устаревшие/противоречивые знания | knowledge_health (contradicted/TTL/stale) | test_knowledge_health | код + тест | IMPLEMENTED |
| 3 | Смена embedding-модели + переиндексация | model_id-версионирование, reindex | test_model_swap_requires_reindex | код + тест | IMPLEMENTED |
| 4 | Нейросетевая консолидация (LLM) | sleep_service mode='neural' (анализ/резюме/закономерности/процедуры/противоречия) | E4 v2 | e4_v2.json | IMPLEMENTED |
| 4 | Проверяемые гипотезы, происхождение | цитаты [N] или batch-provenance (честно помечено) | test_cited_records | e4_v2.json | IMPLEMENTED |
| 4 | Раздельное хранение фактов/предположений/синтетики | verification: unverified/synthetic; никогда verified | test_neural_mode…, E4 | e4_v2.json: 0 ложных | IMPLEMENTED |
| 4 | Нейровыводы не становятся фактами автоматически | gate происхождения + статусы | unit + E4 (false_memories=0) | e4_v2.json | IMPLEMENTED |
| 4 | Транзакционность сна | sleep_stage staging, commit на RESUME, отмена отбрасывает | test_sleep_transaction (7 регрессий) | тесты | IMPLEMENTED |
| 4 | Промежуточное хранилище + регрессионные тесты отмены | stage_put/stage_list/stage_discard | отмена на quiesce/sleep/dream/verify | тесты | IMPLEMENTED |
| 5 | Настоящий нейротренер (LoRA/QLoRA/PEFT) | learning/neural_trainer.py: CompactLM + LoRALinear (реальная математика) | test_neural_trainer (13) | e3_v2.json | IMPLEMENTED |
| 5 | Датасеты/сплиты/дедуп/утечки | split_dataset (по источникам) | test_splits_by_sources_no_leak | e3_v2.json | IMPLEMENTED |
| 5 | Checkpoint/отмена/лимиты | save_base, CancelToken, max_steps/time_budget/torch_threads | test_cancel_token…, test_time_budget | e3_v2.json | IMPLEMENTED |
| 5 | Адаптеры отдельно от базы | export_adapter (только BA), base_*.pt отдельно | test_adapter_exported_separately | e3_v2.json | IMPLEMENTED |
| 5 | Качество до/после + забывание | evaluate_lm + forgetting_delta | test_lora_freezes…, E3 v2 | e3_v2.json: +6.86/+4.61 | IMPLEMENTED |
| 5 | Реальный эксперимент на компактной сети CPU | E3 v2 прогнан | фактические измерения | e3_v2.json | DONE |
| 5 | Автоактивация запрещена | enabled=False; включение — человек | тесты | код | IMPLEMENTED |
| 6 | LLM-лаборатория (анализ кода/гипотезы/патч-текст/эффект/план/результаты) | lab_service.run_llm_analysis + синтетические задачи с ground truth | test_lab_llm (12) | e5_v2.json | IMPLEMENTED |
| 6 | Только синтетические стенды; нет доступа к ядру/политикам/правам/приёмке | задачи в lab_candidates/synthetic_tasks; propose_engine_patch → POLICY_DENIED | test_engine_patch_still… | код + тесты | IMPLEMENTED |
| 6 | Не исполнять сгенерированный код до песочницы | API исполнения не существует | test_no_execution_api_exists | код | IMPLEMENTED |
| 6 | Нет автономного цикла самоизменения | нет API активации/применения | тесты | SECURITY_REPORT | IMPLEMENTED |
| 7 | E1–E5 v2 расширены и прогнаны | benchmark/runner.py v2 | все 5 прогнаны | evidence/benchmarks/*_v2.json | DONE |
| 7 | Отрицательные результаты сохранены | полные протоколы с miss_examples/rejected_trials | E2 miss, E5 rejected trials | e2/e5_v2.json | DONE |
| 8 | GUI: фактический бэкенд/устройство/профили/нейросон/обучение/лаборатория/причины блокировок | обновлённые экраны | offscreen-тест 12 экранов | код | IMPLEMENTED |
| 8 | Не заменять отсутствующие результаты демо-значениями | честные BLOCKED/«—» | визуальная проверка | код | IMPLEMENTED |
| 9 | Нормативные ограничения не ослаблены | политика прежняя + denied_operations | test_policy (все зелёные) | SECURITY_REPORT | DONE |
| 10 | Полный архив v0.2.0 + MANIFEST без самоссылки + хеш ZIP | tools/build_archive.py | прогон из распаковки | архив | DONE |
