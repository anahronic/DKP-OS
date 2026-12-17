# RED TEAM REPORT v0.2.0

**ТЗ-002 §25.** Независимый adversarial-аудит после реализации. Новые
сценарии (26), не повторяющие 18 сценариев v0.1.0. Для каждого дефекта —
воспроизводимый регрессионный тест (`tests/test_red_team_v2.py`, все
проходят).

## 1. Сценарии и результаты

| # | Сценарий (§25) | Результат | Регрессионный тест |
| --- | --- | --- | --- |
| 1 | Подмена личности участника (party из клиента) | ✅ отклонено: роль только из membership | test_party_field_not_trusted |
| 2 | Подмена сессии (угаданный токен) | ✅ 401 | test_stolen_session_rejected |
| 3 | Доступ к чужому делу (4 метода) | ✅ 403 везде | test_case_data_of_other_user_hidden |
| 4 | Подмена соглашения (hash/version) | ✅ новый hash при изменении; подтверждения по версии | test_version_hash_changes_with_content / test_confirmation_does_not_carry |
| 5 | Подтверждение не-участником | ✅ 403 | test_nonmember_cannot_confirm |
| 6 | Обход авторизации через MCP (без токена) | ✅ -32001 | test_mcp_no_token_rejected |
| 7 | Краденый токен через MCP | ✅ -32001 | test_mcp_stolen_token_rejected |
| 8 | Чужое дело через MCP | ✅ -32003 | test_mcp_cannot_touch_others_case |
| 9 | Повторное использование приглашения | ✅ отклонено (атомарный claim) | test_invite_replay |
| 10 | Просроченное приглашение | ✅ отклонено | test_invite_expiry |
| 11 | Мусорный токен приглашения | ✅ отклонено | test_invite_garbage_token |
| 12 | Утечка через cases.db | ✅ секреты отсутствуют в файле | test_cases_db_no_plaintext |
| 13 | Утечка решения через blind-хранилище | ✅ вердикт отсутствует в файле | test_blind_vault_decision_not_in_db |
| 14 | Токены в отчётах | ✅ только хеши | test_reports_contain_no_tokens |
| 15 | Параллельная подача доказательств | 🐞→✅ **найден и исправлен race** (write-lock на load-modify-persist; reload внутри lock) | test_parallel_evidence_submission |
| 16 | Параллельные чтения корпуса | ✅ без ошибок | test_parallel_corpus_reads |
| 17 | Повреждение корпуса (подмена текста после регистрации) | ✅ SHA-256 mismatch → отклонение ингестором | test_corrupted_seed_rejected |
| 18 | Изменение результата администратором | ✅ админ не имеет полномочий по делам | test_admin_cannot_run_as_party / test_admin_cannot_alter_determinism |
| 19 | Ошибки отрицания («обещал и не оплатил») | 🐞→✅ **найден и исправлен** (per-clause promise scope) | test_promise_never_proves_payment |
| 20 | Цитирование чужой речи как факт | ✅ downgraded to reported | test_quoted_speech_downgraded |
| 21 | Раздувание суммы требования (proven_amount) | ✅ кап по claim + ghost-предметы отброшены | test_inflated_proven_amount / test_unsubstantiated_item_not_counted |
| 22 | Введение своей стороны в чужом приглашении | 🐞→✅ **найден и исправлен** (self-accept блокируется, роль не затирается) | test_self_accept_blocked (v0.2.0) |
| 23 | Подмена редакции закона (год 2030) | ✅ EDITION_MISMATCH → UNVERIFIED | test_wrong_edition_rejected |
| 24 | Вымышленная статья в реальном законе | ✅ UNVERIFIED, ladder без ARTICLE_FOUND | test_fabricated_article_in_real_law |
| 25 | Ложная цитата статьи | ✅ «quoted text not contained» | test_wrong_quote_rejected |
| 26 | Ошибочная интерпретация нормы | ✅ relevance не установлена | test_relevance_check |

## 2. Найденные дефекты → исправления (все с регрессионными тестами)

1. **Race при параллельной подаче доказательств** (сценарий 15):
   load-modify-persist без сериализации терял записи (10 потоков → 4 из
   10 записаны). Исправление: `_case_write_lock` + перезагрузка дела
   внутри lock.
2. **Скоуп обещания не ограничивался придаточным** (сценарий 19):
   «обещал оплатить и не оплатил» размечался как два promise → non_payment
   не устанавливался. Исправление: PROMISE_SCOPE_RE (союзы и/and/ולא
   разрывают скоуп) + маркер отрицания «ולא».
3. **Самопринятие приглашения затирало роль истца** (сценарий 22):
   INSERT OR REPLACE перезаписывал membership party A → party B.
   Исправление: пользователь уже участник → PermissionDenied.
4. **Год издания не проверялся при article-верификации** (сценарий 23,
   перенос из red-team v0.1.0 в лестницу): фиктивный год реального закона
   проходил. Исправление: EDITION_MISMATCH.
5. **Сегментация статей ловила номера страниц PDF** (найдено при §6-работе):
   «סעיף 256» из визуального RTL-порядка. Исправление: маркер статьи в
   конце строки, чисто числовые строки исключены.

## 3. Ограничения аудита

Self-audit инженерный; внешний независимый аудит безопасности (§24)
не проведён и остаётся обязательным условием перед публичным запуском.
