# Руководство по интеграции DKP-CE в DKP-OS (для Claude)

## Проверенная база
- Репозиторий DKP-OS: https://github.com/anahronic/DKP-OS, HEAD на момент
  аудита: `c8a488adbe0675187affa7bfb1ab1df026f92c7f` (тег v1.5.0, релиз
  e2c9c29a). Интеграция НЕ выполнялась в стабильную установку (по ТЗ);
  фактические сигнатуры хоста сняты с указанного commit — см. ниже.

## Что встраивается
`dkp_ce.ui.main_window.create_embedded_widget(host: HostContext) -> CEWindow`:
- **не создаёт QApplication** (требуется существующий экземпляр — иначе
  Error[invalid_state]); не владеет event loop;
- принимает parent, locale (ru/en/he), theme (light/dark), user_data_path
  (изолированный профиль CE), register_command (реестр команд хоста),
  shutdown_hook;
- единый Engine со standalone (`python -m dkp_ce`); host-ошибки не мешают
  запуску OS (регистрация команд обёрнута, тест closeEvent/shutdown).

## Фактические сигнатуры хоста (commit c8a488adb)
DKP-OS Phase 1: `dkpreadeditor/core/commands.py` — `CommandRegistry.register(
Command(id, title, handler, params, result, context, permissions, category))`,
`Caller`, `execute(id, caller=...)`; `dkpreadeditor/core/events.py` —
`BUS.subscribe("a.*", fn)`, события `document.opened`, `command.executed`…;
`dkpreadeditor/core/permissions.py` — `AgentPolicy` (fail-closed права).
Предлагаемые команды CE: community.open, community.new_idea, community.tasks,
community.contributions, community.settings — маппинг выполнить через
`register_command` (адаптер CE уже вызывает его, если хост предоставляет).

## Порядок интеграции (предложительный — host не модифицировался)
1. `pip install -e .` в venv DKP-OS (или скопировать src/dkp_ce в vendor/).
2. Feature flag хоста (настройка host): `community_engine_enabled=False`
   по умолчанию (ТЗ §3: участие выключено по умолчанию).
3. В месте сборки UI хоста (после QApplication):
```python
from dkp_ce.ports import HostContext
from dkp_ce.ui.main_window import create_embedded_widget
if settings.community_engine_enabled:
    host = HostContext(parent=main_window, locale=app_locale,
                       theme=current_theme,
                       user_data_path=os.path.join(profile, "dkp_ce"),
                       register_command=lambda cid, title, fn:
                           COMMANDS.register(Command(cid, title, fn,
                                                     permissions={"ui"})),
                       shutdown_hook=app.aboutToQuit.connect)
    ce_widget = create_embedded_widget(host)  # QWidget — вкладка/панель host
```
4. Smoke-тест: `python -m dkp_ce` standalone работает; в host — открыть
   вкладку CE, выполнить все 9 экранов, закрыть host без ошибок БД.
5. Отключение: flag → False; CE не пишет в БД/настройки host; удаление —
   удалить профиль `.dkp-ce` + ветку vendor.
6. Откат: git revert подключения (патч тривиален — один вызов фабрики).

## Конфликты и миграции
- Нет пересечений с файлами DKP-OS (CE — отдельный пакет и профиль).
- i18n хоста — своя система (`_t` в dkpreadeditor); CE использует свою
  (dkp_ce.i18n) — коллизий нет, RTL-поддержка включается CE самостоятельно.
- Изменения UI-контрактов CE — версионированные контракты contracts/v1.

## Что требует от владельца
Утверждение матрицы полномочий (docs/POLICY_MATRIX.md), OIDC для production
Hub, реальные ключи выпуска (вне области агента), решение о лицензии DCO.
