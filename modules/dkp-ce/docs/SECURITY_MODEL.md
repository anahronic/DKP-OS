# Модель безопасности DKP-CE

## Границы доверия
1. **Домен+приложение (доверенные)** — валидация, матрица переходов, CP.
2. **Policy Gate** — единственный арбитр привилегированных путей; default
   deny; fail-closed при недоступном аудите; политика read-only для агента
   (изменение — только владельцем по DKP-4-UPGRADE-001).
3. **Недоверенные данные**: вывод ИИ (ACE), issue/PR, файлы, патчи, архивы
   навыков, ответы Hub — НИКОГДА не трактуются как инструкции (см. тест
   prompt-injection). Prompt-injection из идеи сохраняется как текст и не
   меняет состояние (approved_by_human по умолчанию False).
4. **Недоверенный код** (тесты/патчи) исполняется ТОЛЬКО в песочнице
   (контейнер/namespace: сеть off, лимиты, одноразовая копия); без бэкенда —
   исполнение отключено. Команды — allowlist (python/pytest/pip), без
   shell-метасимволов (тест инъекций).
5. **Git**: worktree на задачу, пин базового коммита, оригиналы и main не
   изменяются (тест), paths — только внутри worktree, без symlink (тест),
   hooks отключены, патч валидируется до применения.

## Модель угроз (ТЗ §9)
| Угроза | Контроль | Тест |
|---|---|---|
| Инъекция из issues/файлов/навыков | данные≠инструкции, ручное утверждение | test_security (prompt injection) |
| Отравление пакета навыка | allowlist записей zip, размер, манифест, лицензия | test_security (malicious archives) |
| Подделка доказательств | evidence привязан к SHA-256 артефакта; STALE при изменении | test_cp, test_services |
| Подделка аудита | цепочка SHA-256 prev_hash→integrity, verify_chain | test_storage, test_domain_model |
| IDOR / чужие данные | автор вклада проверяется на Hub; public-проекции без author_id | test_hub_server |
| Самопроверка | запрет на сервере и в сервисах | test_hub_server, test_services |
| Replay | Idempotency-Key + fingerprint payload (409 при подмене) | test_security, test_hub_server |
| Обход матрицы переходов | единая apply_transition, external evidence для MERGED/RELEASED | test_lifecycle |
| Path traversal / symlink | валидация путей и архивов | test_git_adapter, test_security |
| Subprocess-инъекция | allowlist команд без shell | test_sandbox_ace |
| Исчерпание ресурсов | rate limits Hub, бюджеты Job, лимиты ввода | test_security (rate limit) |
| Утечка секретов | токены не в логах/аудите; JWT без refresh-хранилища; scrypt-пароли | test_security (secrets) |
| Скрытая телеметрия/трекинг | нет network-операций без явного включения; ссылки без utm | test_services (сеть) |

## Аутентификация Hub
development/demo: локальная идентичность (scrypt + JWT HS256, 30 мин).
production: guard требует OIDC (DKP_CE_HUB_OIDC_ISSUER/AUDIENCE) и
DKP_CE_HUB_JWT_SECRET; сервер отказывается стартовать с локальной
идентичностью. Анонимное чтение — только по флагу оператора.
