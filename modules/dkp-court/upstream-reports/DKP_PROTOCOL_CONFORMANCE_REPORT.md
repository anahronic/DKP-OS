# DKP PROTOCOL CONFORMANCE REPORT

**ТЗ-002 §16.** Независимая проверка реализации DKP-ядра против
канонических протоколов Дикенократии (репозиторий github.com/anahronic/World,
commit `aad3e86…`, release 2026-10-04; все 41 SHA-256 хешей SHA256SUMS
верифицированы программно при построении корпуса).

Таблица: нормативное требование → ссылка на протокол → реализация → тест →
статус соответствия → отклонения.

| Требование | Протокол | Реализация | Тест | Статус | Отклонения |
| --- | --- | --- | --- | --- | --- |
| Iᵢ = (Sᵢ(t₁)−Sᵢ(t₀))/Bᵢ, точная арифметика | IMPACT §5 | `core/impact.measure_channel` (Decimal) | test_measurement_formula | ✅ CONFORMANT | — |
| пересечение границы \|Iᵢ\|≥1 | IMPACT §5 | `boundary_crossing` | test_boundary_crossing_flag | ✅ | — |
| Rᵢ без критерия → неполный вывод | IMPACT §7 | `reversible=None` → INSUFFICIENT_DATA | test_missing_reversibility | ✅ | — |
| Xᵢ при пересечении границы | IMPACT §8 | `X=boundary_crossing` | test_boundary_crossing | ✅ | — |
| агрегация каналов запрещена | IMPACT §3,§10 | ImpactSet без aggregate-API | test_no_aggregation_possible | ✅ | — |
| межслойная изоляция | IMPACT §11 | frozen dataclasses, ядро не принимает внешние объекты | test_full_determinism | ✅ | — |
| каждый ущерб атрибутируем | IDENTITY §4 | `bind_responsibility` | test_no_attribution | ✅ | — |
| NO_ATTRIBUTION при низкой уверенности, без каскада | IDENTITY §4.1 | `OutputState.NO_ATTRIBUTION` | test_low_confidence | ✅ | — |
| делегирование не передаёт ответственность | IDENTITY §5 | `Subject.proxy_for` | model | ✅ | — |
| пропорциональное распределение | IDENTITY §6 | `normalise_weights` (точное деление) | test_proportional | ✅ | — |
| аксиомы — ограничения, не члены оптимизации | AXIOMS §3,§7 | `AxiomsConstraintSet` без score-API | test_no_scoring_api | ✅ | — |
| приоритет A1..A7 фиксирован | AXIOMS §6 | `AxiomPriority` | test_violations_ordered | ✅ | — |
| δίκη: входы только IMPACT/IDENTITY/AXIOMS | JUSTICE §2 | сигнатура `compute_justice`; PTL-данные только через OracleAdapter | imports review | ✅ | — |
| 4 домена независимо | JUSTICE §5 | всегда 4 домена | test_all_four_domains | ✅ | — |
| Restitution ≤ измеримого ущерба | JUSTICE §6 | clamp-пропорция | test_restitution_capped | ✅ | — |
| Rest-/Isol-/Excl — только research/simulation | ТЗ-002 §17 (по v0.1.0 ТЗ §17) | `simulation_context` → NO_OUTPUT вне | test coercive domains | ✅ | — |
| распределение по весам | JUSTICE §10 | пропорции | test_multi_subject | ✅ | — |
| Dispute Exception Clause | JUSTICE §11 | `JusticeLedger` append-only + дельта | test_dispute_* | ✅ | — |
| без освобождения по статусу | JUSTICE §12 | входы без полей статуса | test identity invariance | ✅ | — |
| детерминизм/аудируемость | JUSTICE §14 | inputs_hash + digest; 100× идентично | bench + tests | ✅ | — |
| протоколы неизменяемы | JUSTICE §15 | корпус читает протоколы, SHA-верификация | test_protocols_verified | ✅ | — |
| обязательные эпистемические метаданные | EB §5 | `EpistemicMetadata` на всех выводах ядра | test_operational_validity | ✅ | — |
| No-Output приоритет | EB §10 | `OutputState.NO_OUTPUT` | tests | ✅ | — |
| апелляция через ERROR-механизм | DKP-4-ERROR | `file_dispute` | tests | ✅ | — |
| PTL-данные только через предусмотренный интерфейс | ORACLE §9 | `OracleAdapter` INTEGRATION_PENDING; user evidence = NOT_PTL_VERIFIED | integration tests | ✅ | — |

## Отклонения и их исправления (v0.1.0 → v0.2.0)

| Отклонение v0.1.0 (обнаружено аудитом §16) | Статус v0.2.0 |
| --- | --- |
| ❌ **Использование израильского лимита мелких исков (39 900 ILS) как порога канала Дикенократии** в `build_civil_impact_set` — внешняя юрисдикционная величина внутри DKP Justice | ✅ ИСПРАВЛЕНО: bound — caller-supplied research-параметр (по умолчанию нейтральные 1 000 000 юнитов, сообщается вызывающему); отображение помечено `experimental: true` и текстно отделено от нормативного результата; нормативный δίκη без PTL-данных → честный SPECIFICATION_GAP/INDETERMINATE |
| ❌ unit_note v0.1.0 автоматически переводил нормализованную реституцию в ILS через лимит | ✅ удалено; конверсия сообщается только вместе с research_bound |
| Отсутствие формулы → молчаливые предположения | ✅ все отсутствующие нормативные формулы → SPECIFICATION_GAP (см. предложения в PROTOCOL_TRACEABILITY_MATRIX.md) |

## Исследовательское отображение гражданских дел в Impact/Responsibility

Статус v0.2.0: отображение денежного требования в канал `economic_assets`
существует ТОЛЬКО как экспериментальное research-отображение
(`dkp_justice.research_mapping.experimental = true`), с атрибуцией «NOT
PTL-verified» в каузальной цепочке и confidence ниже порога — нормативный
результат δίκη на гражданских делах без PTL-данных остаётся
INDETERMINATE/SPECIFICATION_GAP. Ограничения внешней юрисдикции в DKP
Justice не переносятся (§16).
