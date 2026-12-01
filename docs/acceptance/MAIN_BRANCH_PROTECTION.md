# Как включить защиту ветки main на GitHub (для основателя)

Зачем: сейчас ветку `main` защищают только локальная проверка `tools/verify.py` и хук на этом
компьютере. На сервере GitHub защиты нет, это видно по публичному API (`python tools/verify.py
protection`). Правила ниже действуют для всех, включая ИИ-агентов, работающих от вашего имени.

Агент включить их не может: нужны права администратора репозитория. Извлекать токены агентам
запрещено.

## Что получится
* Прямой push в `main` запрещён — только через Pull Request.
* Pull Request можно слить, только когда пройдены проверки CI на **Windows** и **Linux**.
* Если в ветку добавили новый коммит, проверки должны пройти заново для актуального кода
  (обязательная актуальность ветки).
* Запрещены force push (переписывание истории) и удаление `main`.
* Исключений нет никому. Обход обязательных проверок не предусмотрен.
* Одобрение ревьюера **не требуется**: вы единственный владелец, а GitHub не даёт одобрить
  собственный PR; внешние ИИ без учётных записей GitHub ревьюерами быть не могут. Независимый аудит и
  ваше решение подтверждаются файлом приёмки (ниже).
* Теги версий (`v*`) после создания нельзя удалить или переставить на другой коммит.

## Шаги (около 5 минут)
1. Откройте https://github.com/anahronic/DKP-OS и войдите в свою учётную запись.
2. Вверху страницы репозитория — вкладка **Settings** (Настройки).
3. Слева в разделе **Code and automation** выберите **Rules → Rulesets**.
4. Нажмите зелёную кнопку **New ruleset** и в списке — **Import a ruleset**.
5. Выберите на компьютере файл `E:\007. DKPReadEditor\.github\rulesets\main-protection.json`.
6. Проверьте открывшуюся форму:
   * **Enforcement status:** `Active`;
   * **Bypass list:** пусто;
   * **Target branches:** `Default` (это `main`);
   * отмечены **Restrict deletions**, **Require a pull request before merging** (Required approvals:
     `0`), **Require status checks to pass** с проверками `windows-latest / Python 3.12` и
     `ubuntu-latest / Python 3.12`, включено **Require branches to be up to date before merging**,
     отмечено **Block force pushes**.
7. Внизу нажмите **Create**.
8. Повторите шаги 4–7 для файла `E:\007. DKPReadEditor\.github\rulesets\release-tags.json` (правило
   для тегов).
9. Сообщите агенту — он выполнит `python tools/verify.py protection` и подтвердит, что защита видна
   на сервере.

**Если кнопки «Import a ruleset» нет**, создайте правило вручную: **New ruleset → New branch
ruleset**, имя `DKP OS: main`, Enforcement `Active`, Target branches → **Add target → Include default
branch**. Отметьте правила из шага 6. В **Require status checks to pass** нажмите **Add checks** и
добавьте обе проверки по имени. Затем **Create**.

## Порядок приёмки фазы и слияния в main
1. Разработчик готовит кандидат (`vX.Y.Z-rc.N`) и пакет аудита. PR остаётся черновиком.
2. Независимый аудитор (сейчас ChatGPT, D-036) проверяет кандидат и пишет `FINDINGS.md`.
   Разработчик исправляет замечания и пишет `RESPONSE.md`. Цикл повторяется до отсутствия открытых
   CRITICAL и HIGH.
3. Архитектор (ChatGPT, DKP-ARCH-001) принимает решение о приёмке.
4. Вы даёте решение. Разработчик фиксирует файл приёмки
   `docs/reviews/<фаза>/ACCEPTANCE.md` со словом **ACCEPTED**, полным SHA принятого кода, ссылками на
   FINDINGS, RESPONSE, решение архитектора и ваше решение.
5. Вы переводите PR из черновика в «Ready for review» и нажимаете **Merge pull request** — когда CI
   на Windows и Linux зелёный.
6. Разработчик ставит стабильный тег (`tools/verify.py release-tag --tag vX.Y.Z --acceptance …`) и
   делает контрольный резерв.

Локальные хуки и `tools/verify.py` остаются дополнительной защитой, но не заменяют правила сервера.
