# REQUIREMENTS_TRACEABILITY — DKP-ACE v0.1.0

Матрица ACE-R01…R17 → код → тесты/эксперименты → evidence → статус.

| Требование | Код | Проверка | Evidence | Статус |
|---|---|---|---|---|
| R01 Стек/поставка, веса не в ZIP, офлайн по умолчанию, extras | pyproject.toml, model_service.register_gguf | unit/test_storage (модели), integration (регистрация), MANIFEST без весов | archive, BENCHMARK_REPORT | IMPLEMENTED |
| R02 Слои, порты, Standalone/Embedded, create_embedded_widget, без прав/записи в чужое | src/dkp_ace (domain без Qt), host_standalone/host_embedded, main_window | test_storage (запись вне ace запрещена, секретные ключи), test_ui (embedded factory), ui-тесты 12 экранов | test_run log | IMPLEMENTED |
| R03 17 контрактов, версии, capability statuses, UTC/UUID/correlation_id/CancelToken/ContractError, таблица mapping | ports/host_services, HOST_CONTRACT_MAPPING.md | CT-API-001/002, CT-CMD/EVT/CAP/AUD/STO subset | test_run log | IMPLEMENTED (mapping-документ) |
| R04 InferencePort/AgentProvider, llama.cpp loopback, CPU обязателен, привязка к хешу/версии, стриминг, отмена, без облака | llamacpp.py, model_service, api/server | AT-02: реальная генерация офлайн (21.7 ток/с), стриминг, отмена, context overflow; no-cloud тест | e1_llm_*.json, chat sample | IMPLEMENTED |
| R05 Hardware discovery, psutil+vendor API, unknown, статусы, SSD=хранилище | adapters/hardware | test_real_flows (инвентаризация, монитор, honest unknown) | test_run log | IMPLEMENTED |
| R06 Профили, квоты, предохранители, гистерезис, журнал решений, без выдуманных процентов | resource_service, policy (гранты) | test_real_flows (профили/решения/guards/cooldown) | test_run log | IMPLEMENTED |
| R07 Память 5 типов, Record-поля, scope до выдачи, гибридный поиск, инъекции=данные, TTL, экспорт/удаление, отзыв согласия | memory_service, sqlite_store | test_memory_sleep_skills (13 тестов), CT-MEM-001/002, E2 | e2.json | IMPLEMENTED |
| R08 Sleep state machine, бюджет, отмена, checkpoint, DREAM отдельное пространство, транзакционный commit, без наблюдения | sleep_service | test_sleep (7 тестов), E4 | e4.json | IMPLEMENTED |
| R09 L1–L4, датасет-реестр (лицензия/согласие/хеши/сплиты/anti-leak), replay, неизменность базы, метрики до/после, без авто-подключения | learning_service | test_real_flows (сплит без утечки, обучение улучшает holdout, enable/disable, LoRA BLOCKED), E3 | e3.json | IMPLEMENTED (n-грамм); LoRA — BLOCKED (KL-ACE-001) |
| R10 Skill engine, CE v0.2.0 schema, ZIP-лимиты, карантин, сигнатура не из JSON, отзыв каскадом, личная память не экспортируется | skill_service | 11 unit-тестов навыков, CT-SKL, CE-подмножество экспорта валидируется | test_run log | IMPLEMENTED |
| R11 Лаборатория: заявленные кандидаты, фиксированный оценщик, отчёт, без автоактивации, ручной импорт заблокирован без песочницы | lab_service, lab_candidates/ | test_real_flows (6 тестов), E5: дефектный rejected, хороший eligible | e5.json | IMPLEMENTED |
| R12 Внешний PolicyGateway, default deny, гранты/срок/бюджет, revocation, fail-closed, AI-SUBJECT §§1–9 | policy/gateway, policy_default.json | test_policy (10 тестов), security | test_run log | IMPLEMENTED (нормативный блокер §6 документирован) |
| R13 Остановка, stop_all, дочерние процессы, graceful→force, сеть deny/loopback, без shell/секретов | Services.stop_all, llamacpp.stop, api/server | test_stop_all_kills_child, LLM-прогон (pgrep: none), тесты сети API | test_run log | IMPLEMENTED |
| R14 GUI/CLI, RU/EN/HE+RTL, темы, без блокировки GUI, кнопки реальные | ui/, cli/ | test_ui (12 экранов, стриминговый чат в фоне, RTL, темы), test_i18n | test_run log | IMPLEMENTED |
| R15 CE HTTP adapter: loopback, Bearer, лимиты, 7 job types, только предложенные артефакты, roundtrip с CE | api/server | test_api_ce_interop: РЕАЛЬНЫЙ HTTP-раундтрип с HTTPACEProvider DKP-CE v0.2.0 (все 7 типов, отказ без согласия, отмена, 401/404) | test_run log | IMPLEMENTED |
| R16 Атомарные записи, schema version, миграции, бэкап/восстановление, checksums, dry-run, повреждённый бэкап отклоняется, model swap | storage, backup_service | test_storage (бэкап/restore/tamper/newer-rejected) | test_run log | IMPLEMENTED |
| R17 Полный архив, SBOM, отчёты, хеши, сборка из чистой распаковки, реальные/имитированные тесты раздельно | весь архив | прогон из распакованного ZIP (см. итог), MANIFEST.sha256 | archive | IMPLEMENTED |

## Нормативные ограничения (не закрываются кодом)

AI-SUBJECT §§1–9 отображены в политику и SECURITY_REPORT; §6.1–6.2 —
нормативный блокер: автономная оптимизация ВЫКЛЮЧЕНА (KL-ACE-011);
активация технических кандидатов — только человек (ACE-7G).
