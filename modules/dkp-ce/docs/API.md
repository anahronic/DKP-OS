# DKP-CE API

## Hub REST API v1 (OpenAPI: GET /docs при запущенном сервисе)
База: `http://<hub>/api/v1`. Аутентификация: `Authorization: Bearer <JWT>`
(локальная dev-идентичность — POST /auth/register, /auth/login; production —
OIDC, локальная отключена guard-ом). Мутации требуют заголовок
`Idempotency-Key` (повтор ключа → тот же ответ; ключ с другим payload → 409).

| Метод | Путь | Назначение |
|---|---|---|
| GET | /health, /version | состояние, версии (hub, policy, schema) |
| POST | /auth/register, /auth/login | dev-идентичность (production: OIDC) |
| GET/POST | /tasks | поиск (q/module/language/risk/page) / публикация |
| GET | /tasks/{id} | задача (анонимно — если оператор включил) |
| GET | /tasks/{id}/history | история изменений задачи: события + версии вкладов |
| GET | /contributions | список вкладов (task_id/state/mine/page; mine — свои) |
| POST | /contributions | отправка/обновление вклада (версия — optimistic concurrency) |
| GET | /contributions/{id} | публичная проекция (без author_id) |
| GET | /contributions/{id}/history | история вклада: события, версии, ревью, доказательства |
| POST | /reviews | решение ревьюера (роли reviewer/admin; самопроверка → 403; digest mismatch → 409); тело `{"review": {...}}` (плоская форма v0.1.0 принимается) |
| GET | /reviews/{cid} | список ревью |
| POST | /contributions/{id}/external-evidence | merge/release по внешнему доказательству (admin) |
| GET/POST | /discussions | обсуждения (модерация — человек; фильтр task_id) |
| POST | /reports, /reports/{id}/resolve | жалобы и модерация (moderator/admin); resolve скрывает обсуждение по action=hide_discussion |
| GET | /reports, /reports/{id} | очередь модерации со снимками целевых объектов (target_snapshot); фильтр status_filter=open/resolved/all |
| GET | /skills, /skills/{id}, POST /skills/{id}/revoke | каталог навыков (q/tag/state/latest_only/page), отзыв с карантином зависимых |
| POST | /skills | публикация навыка из принятого вклада (merged/released + consent_ref автора; supersedes — новая версия) |
| POST | /skills/{id}/versions | публикация следующей версии навыка (обновление) |
| GET | /skills/{id}/versions | история версий (lineage через supersedes) + origin |
| GET | /skills/{id}/package | скачать пакет навыка (skill.json+payload.json+README.md) для импорта в другой экземпляр |
| GET | /notifications, POST /notifications/read | уведомления о состоянии вклада/ревью/модерации/навыков; прочитанность (по id или все) |
| POST | /admin/backup | снапшот всех таблиц (JSON, SHA-256; admin) |
| GET | /admin/backups | список снапшотов с проверкой контрольных сумм (admin) |
| POST | /admin/restore | восстановление из снапшота (admin; DKP_CE_HUB_ALLOW_RESTORE=1 + confirm=true) |
| GET | /users/me/export, DELETE /users/me/data | экспорт/удаление данных пользователя |
| GET | /sync/feed?since= | лента изменений (последовательные seq) |

Миграции БД: при старте сервиса `create_all` + инкрементальные шаги
(`dkp_ce_hub/migrations.py`, таблица `schema_migrations`); вручную:
`python -m dkp_ce_hub.migrations [db_url]`. Клиент (адаптер
`hub_http.HubHTTPClient`): восстановление соединения — повторы с
экспоненциальной задержкой при обрывах сети/таймаутах/502–504; ответы
клиента (4xx/5xx, кроме 502–504) повторами не «забиваются».

Ошибки: `{"error": "<machine_code>", "message": "<текст>"}` (409 —
version_conflict/digest_mismatch; 403 — self_review_forbidden/роль; 401 —
аноним/токен; 429 — rate limit; 422 — валидация).

## Локальный CLI
`dkp-ce init|status|migrate|export|delete-data|self-test|version` (см.
docs/USER_GUIDE.md). Скрипты CI: `tools/run_evidence.py`.

## ACE-протокол v1 (контракт contracts/v1/ace_protocol.schema.json)
capabilities() • submit(job_type∈{draft_spec,explain,split_task,propose_patch,
propose_tests,translate,candidate_skill}, scope: paths/network=false/tools/
expiry, budget) • status(job_id) • cancel(job_id) • result(job_id)→
предложенные артефакты + provenance. Провайдеры: null (честный отказ), manual
(детерминированный ручной), http (настраиваемый реальный endpoint, ключ
пользователя, без логирования). Применение результатов — отдельное решение
человека.
