# Protocol Traceability Matrix

**Версия протоколов Дикенократии:** release 2026-10-04 · канонический
репозиторий https://github.com/anahronic/World · commit
`aad3e86ca293d61c7c6d3a0a05741d23676f0e18` · все 41 хешей SHA256SUMS.txt
проверены программно при построении корпуса (`ProtocolSource`, результаты
верификации хранятся в метаданных каждого протокола в корпусе).

Трассировка: требование → раздел протокола → реализация → тест/бенчмарк.

| Протокол | Раздел | Требование | Реализация | Проверка |
| --- | --- | --- | --- | --- |
| DKP-1-IMPACT-001 | §5 | Iᵢ = (Sᵢ(t₁)−Sᵢ(t₀))/Bᵢ; \|Iᵢ\|≥1 — пересечение границы | `core/impact.py::measure_channel` (точный Decimal) | test_core_impact_identity |
| | §6 | границы Bᵢ неизменяемы, импортированы | `ChannelBounds` (frozen, >0, source_ref) | test_measurement_formula |
| | §7 | бинарная классификация обратимости; нет критерия → неполный вывод | `reversible=None` → INSUFFICIENT_DATA | test_missing_reversibility_rule_incomplete |
| | §8 | Xᵢ при пересечении границы; без явной границы — полная экстерналия | `measure_channel` | test_boundary_crossing_flag |
| | §9 | детерминированное распространение неопределённости | интервальная арифметика Uᵢ | test_measurement_formula |
| | §10, §3 | только поканальные выходы; агрегация запрещена | `ImpactSet` без aggregate-API | test_no_aggregation_possible |
| | §11 | межслойная изоляция | ядро не принимает объекты выше уровней | test_core_justice (сборка) |
| DKP-1-IDENTITY-001 | §3.1 | субъект — функциональное определение | `Subject` (human/legal_entity/collective/automated/hybrid) | test_agents_fsm_court |
| | §4 | каждый ущерб каузально атрибутируем | `bind_responsibility` | test_no_attribution |
| | §4.1 | NO_ATTRIBUTION при недостаточной уверенности; без enforcement-каскада | `OutputState.NO_ATTRIBUTION` + reason | test_low_confidence_no_attribution |
| | §5 | делегирование передаёт исполнение, не ответственность; автоматизация — прокси-субъект | `Subject.proxy_for`/`effective_id` | test_agents |
| | §6 | распределение пропорционально измеримому вкладу | `normalise_weights` | test_proportional_distribution |
| | §7 | временная персистентность | `AttributionBinding.temporal_persistence` | модель данных |
| | §8 | каскадная атрибуция (условия a/b/c) | `AttributionBinding.cascade` + causal_chain | модель данных |
| | §12 | нет освобождения по статусу | атрибуция не содержит полей статуса | test_no_claimant_advantage_by_identity |
| DKP-1-AXIOMS-001 | §3,§7 | аксиомы — ограничения, не члены оптимизации; запрещены взвешенные свёртки | `AxiomsConstraintSet`: только violations, API не имеет score | test_no_scoring_api |
| | §5 | оценка до любой оптимизации; неаддитивность | `evaluate_axioms` → justice precheck | test_violations_ordered_by_priority |
| | §6 | фиксированный порядок приоритетов A1..A7 | `AxiomPriority` (IntEnum) | test_violations_ordered_by_priority |
| | §8 | инвариантность с сохранением исправления ошибок применения | эпистемические метаданные на выводах | test_core_justice (epistemic) |
| DKP-1-JUSTICE-001 | §2 | входы только из IMPACT/IDENTITY/AXIOMS; нет прямого доступа к PTL | `compute_justice` сигнатура; PTL-путь только через OracleAdapter | test_full_determinism |
| | §4 | детерминированное отображение без морального языка/усмотрения | `core/justice.py` (только вычисления, без шкал) | test_restitution_proportional_and_capped |
| | §5 | 4 домена независимо; ни один не пропускается при триггере | `compute_justice` всегда возвращает 4 домена | test_all_four_domains_present |
| | §6 | Restitution: пропорционально, ≤ измеримого ущерба | `_restitution` с clamp-пропорцией | test_multi_subject_proportional_distribution |
| | §7 | Restriction: триггеры (граница/повторность/недостаточность) | `_restriction` | test_irreversible_impact_triggers_isolation_simonly (аналог) |
| | §8 | Isolation: необратимость/критическая экстерналия/системный риск | `_isolation` | test_irreversible_impact_triggers_isolation_simonly |
| | §9 | Exclusion: A1-совместимость; не уничтожение | `_exclusion` (NO_OUTPUT при A1-нарушении) | test_exclusion_blocked_by_A1 |
| | §10 | распределение по весам; никто не сверх вклада | пропорциональные доли | test_multi_subject_proportional_distribution |
| | §11 | переоценка по TTL; Dispute Exception Clause | `core/error.py::JusticeLedger` | test_dispute_re_evaluation_no_mutation |
| | §12 | без освобождения по статусу | входы не содержат статуса | test_no_claimant_advantage_by_identity |
| | §13 | межслойная изоляция; нарушение — критический breach | structurally: frozen dataclasses, только вычисление | code review + тесты сборки |
| | §14 | детерминизм/воспроизводимость/аудируемость | канонический inputs_hash + digest | bench: justice_determinism_100x |
| | §15 | изменение протокола только через UPGRADE | протоколы в корпусе только читаются (SHA256SUMS-верифицированы) | test_protocols_verified_against_sha256sums |
| DKP-1-EPISTEMIC-BOUNDARIES-001 | §5 | обязательные поля (validity/confidence/consistency/scope) | `EpistemicMetadata` | test_operational_validity |
| | §5.x | полнота на уровне производства вывода | `is_operationally_valid` | test_operational_validity |
| | §7 | Dispute: сохранение оригинала, новое событие, дельта | `JusticeLedger.file_dispute` | test_dispute_re_evaluation_no_mutation |
| | §10 | No-Output приоритет над degraded signal | `OutputState.NO_OUTPUT` в coercive-доменах | test_irreversible_impact_triggers_isolation_simonly |
| DKP-4-ERROR-001 | — | механизм апелляции/пересмотра (вход для споров) | `file_dispute` через appeal-механизм | test_dispute_* + integration |
| DKP-0-ORACLE-001 | §9 | PTL-данные только через предусмотренный интерфейс | `OracleAdapter` (INTEGRATION_PENDING) + `OracleStatus.NOT_PTL_VERIFIED` | test_auditor_blocks_nonexistent_citation (oracle_note), integration (11) |
| DKP-7-PRIVACY-001 | — | минимизация, изоляция, журнал | `privacy/crypto.py` (AES-256-GCM per-case), `AccessJournal` | test_vault_roundtrip, test_journal_records |
| DKP-7-SCOPE-001 | — | границы применимости выводов | scope_ref во всех эпистемических метаданных; applicability_limits провайдера | test_operational_validity |
| DKP-7-TRANSPARENCY-001 | — | прозрачность без нарушения конфиденциальности | отчёты с полными основаниями; конфиденциальное не раскрывается | test_context_isolation_* |
| DKP-8-AUDIT-001 | — | проверяемость каждого решения | `audit/report.py` (digest, все основания) | test_integration (16) |
| DKP-8-SIMULATION-001 | — | калибровка минимальной уверенности атрибуции | `MIN_ATTRIBUTION_CONFIDENCE` (конфигурируемый параметр) | test_low_confidence_no_attribution |
| DKP-8-INTEROP-001 | — | версионированные API и MCP-интерфейсы | `/api/v1`, `/mcp/v1` (MCP/1, 10 tools) | test_mcp_tools_and_call, E2E |

**Предложения по формализации протоколов** (ТЗ §2 — при обнаружении
недостаточной формализации формируются отдельные предложения, протоколы
самостоятельно не изменяются):

1. **DKP-1-JUSTICE-001 §6**: протокол задаёт ограничения реституции
   (пропорциональность, непревышение измеримого ущерба), но не задаёт
   единицы обязательства и правило начисления за время просрочки.
   Предложение: дополнить спецификацию единиц канала и
   temporal-compensation rule.
2. **DKP-1-JUSTICE-001 §7–§9**: триггеры Restriction/Isolation/Exclusion
   описаны качественно («repeated harmful behaviour», «systemic risk») без
   пороговых операционализаций. Предложение: формализовать измеримые
   триггерные предикаты per-channel.
3. **DKP-1-IDENTITY-001 §4.1**: минимальный порог уверенности атрибуции
   отсылает к калибровке DKP-8-SIMULATION-001, значение не зафиксировано в
   протоколе. Реализация задаёт его явным конфигурируемым параметром.
4. **DKP-1-IMPACT-001 §4**: перечень каналов «not limited to» — набор
   каналов открыт; для гражданско-правовых моделирований требуется
   нормативное объявление экономических каналов. Реализация маркирует
   такое отображение как research-допущение, не как протокольное правило.
