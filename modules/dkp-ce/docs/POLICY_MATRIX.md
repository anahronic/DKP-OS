# Матрица полномочий DKP-CE (policy v ce-1.1.0)

Политика: `src/dkp_ce/policy/policy_default.json` (SHA-256 фиксируется в
аудите каждой операции). Default deny. Операции из `denied_operations`
(policy.modify, policy.bypass, release.sign, review.self_approve,
tracking.inject) запрещены ВСЕГДА и для всех.

| Актёр | Операции | Ресурсы |
|---|---|---|
| local_user | task.read/create/update/publish, contribution.*, consent.*/revoke, evidence.record, sandbox.request, ace.request, skills.import/revoke, portfolio.*, settings.*, data.export/delete, audit.read_local | * (локальный профиль) |
| local_user:network_enabled | hub.read/publish/discuss/report/outbox_send, skills.import (ce-1.1.0: обмен навыками из каталога Hub, те же проверки пакета), github.read/create_pr | hub:*, skill:*, github:* |
| hub_user:reviewer | hub.review.read/decide | contribution:* |
| hub_user:moderator | hub.moderate, hub.quarantine, hub.report.resolve | contribution:*/discussion:*/report:* |
| hub_user:admin | hub.admin, hub.user.roles, data.delete | * |
| service:hub | contribution.transition (merge/release по внешним доказательствам) | contribution:* |
| ace_adapter / sandbox_runner | ace.job / sandbox.run_tests | ace:job:* / workspace:* |

Правила переходов: смена сетевых прав требует явного включения сети
пользователем; отзыв согласия прекращает синхронизацию; MERGED/RELEASED —
только через service:hub с внешним проверенным доказательством.

Полная матрица переходов жизненного цикла — `dkp_ce/domain/lifecycle.py`
(TRANSITIONS) и контракт `contracts/v1/lifecycle.schema.json`; покрытие
переходов и отказов — `tests/unit/test_lifecycle.py`.

Соответствие нормативной базе — docs/NORMATIVE_BASE.md.
