# DKP-ACE в DKP OS — происхождение рабочей копии

| Поле | Значение |
|------|----------|
| Подсистема | DKP-ACE (Adaptive Compute Engine) |
| Исходный артефакт | `DKP-ACE_IMPLEMENTATION_v0.2.0.zip`, SHA-256 `a2d971297dfae29e04af0a7e0068960961d9f6e4b64498bf1f846118889109e3` (совпадает с файлом поставщика); хранится неизменяемым вне Git ([учёт](../../docs/architecture/integration/DKP_ACE_OPEN_ISSUES.md)) |
| Автор исходной реализации | Z.ai (задание DKP-ACE-DEV-001) |
| Лицензия | AGPL-3.0-or-later (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` поставщика сохранены) |
| Основание доработки | S-25 §2, §6 (2O): доработка и интеграция — Claude, без возврата заданий Z.ai |
| Дата переноса | 2026-12-05 |

## Перенос (первый коммит рабочей копии)

Файлы скопированы из распаковки проверенного архива **без изменений содержимого**. Изменена только раскладка:

| В архиве | В рабочей копии |
|----------|-----------------|
| `src/dkp_ace/` | `dkp_ace/` |
| `tests/` | `dkp_ace_tests/` (уникальное имя пакета тестов в общем прогоне DKP OS) |
| `lab_candidates/`, `docs/`, `evidence/` | те же имена |
| `tools/`, `scripts/`, `constraints/` | `upstream-tools/`, `upstream-scripts/`, `upstream-constraints/` (справочно, в DKP OS не запускаются) |
| `pyproject.toml`, `PROJECT_STATE.json`, `dkp-plugin.json` | `upstream-pyproject.toml`, `upstream-PROJECT_STATE.json`, `upstream-dkp-plugin.json` |

Не перенесены:
* `.github/` — CI поставщика, в DKP OS работает общий CI;
* `MANIFEST.sha256` — содержит хеш самого себя; целостность подтверждается суммой архива.

Контрольная сумма перенесённого дерева (пути и содержимое 141 файла, до правок): SHA-256
`e84232da3e48b8458dbaefd307f076f297787e4c4589fb0428d59dc281b55b48`.

## Изменения DKP OS

Все правки относительно поставщика видны в истории Git (`git log -- modules/dkp-ace`). Сводка:

| № | Что | Где | Почему |
|---|-----|-----|--------|
| 1 | `require("commands", "1.0")` вместо диапазона | `adapters/host_embedded.py` | ACE-C01: активация обрывалась |
| 2 | `global_event_bus()` вместо обращения к функции | `adapters/host_embedded.py` | ACE-C02: активация обрывалась |
| 3 | отказ аудита — исключение `POLICY_DENIED` | `policy/gateway.py` | ACE-S01: действие выполнялось без журнала (fail-open) |
| 4 | аудит через `audit.record` хоста | `application/context.py` | ACE-C03: `append` у хоста нет, актора ставит хост |
| 5 | `HostPolicyGate`: разрешено только если разрешают и хост, и политика ACE | `policy/gateway.py`, `application/context.py` | ACE-C04: ACE выдавал права сам себе |
| 6 | события без `source` | `adapters/host_embedded.py` | ACE-C05: события молча терялись |
| 7 | команды — тип `Command` хоста; `ace.status`, `ace.stop_all` | `adapters/host_embedded.py` | ACE-C06: команды не регистрировались |
| 8 | манифест DKP OS `dkp-plugin.json` (права в формате хоста) | корень модуля | ACE-C07 |
| 9 | окно: службы активированного модуля, язык и тема хоста; исправлен `NameError` фабрики | `adapters/host_embedded.py`, `ui/main_window.py` | ACE-U01; встроенное окно не открывалось |
| 10 | `torch.load(..., weights_only=True)` | `learning/neural_trainer.py` | загрузка контрольной точки не исполняет код (pickle) |
| 11 | статус QLoRA без torch — честное «недоступно» | `learning/neural_trainer.py` | экран обучения падал без torch |
| 12 | каталог лаборатории без `src/` | `application/lab_service.py` | раскладка рабочей копии |
| 13 | тесты: импорт `dkp_ace_tests.conftest`, кодировка UTF-8, пропуск без необязательных пакетов, путь к DKP-CE, llama-server — пропуск `PLATFORM:`, проверка fail-closed на уровне служб | `dkp_ace_tests/` | общий прогон DKP OS, Windows |
| 14 | команда `ace.generate` — поставщик службы DKP OS `ai.generate` для других подсистем: только локальные движки, `external: False`, память ACE не подмешивается, запрос и ответ не сохраняются; происхождение — поставщик, модель, seed | `adapters/host_embedded.py` | S-25 §8.4; COURT-F15 |
| 15 | стенд лаборатории в DKP OS — в песочнице DKP OS уровня isolated (`isolated_runner`, каталог этапа в данных ACE); импорт недоверенного кандидата: проверка без исполнения, прогон только в изолированной среде, отчёт тем же оценщиком; выбор файла в интерфейсе вместо заглушки | `adapters/host_embedded.py`, `application/lab_service.py`, `ui/screens/adaptive.py`, `i18n` | ACE-P02, S-26 |
| 16 | статус подписи пакета навыка — только от службы DKP OS `signing` (`signature_checker`): поле `signature` манифеста не читается, `signature.json` разрешён в пакете, при активации доверие ключу перепроверяется; экспорт пишет `signature_status: unsigned` | `adapters/host_embedded.py`, `application/{skill_service,context}.py`, манифест, тесты | ACE-S02, D-083 |
| 17 | задачи вычислений в общем планировщике DKP OS: `TaskService` (`ace.task`, `ace.task_status`, `ace.task_cancel`; проверка права перед запуском и на каждом фрагменте, результат — владельцу, сверка после перезапуска, отмена всех по `agent.stop_all`), `chat(..., token=...)` — токен задачи планировщика | `application/{task_service,chat_service,context}.py`, `adapters/host_embedded.py` | ACE-T10, D-084 |
| 18 | процессы движков (llama.cpp, Colibri) в DKP OS запускает хост через порт `tasks` (`adapters/service_process.py`: `spawn`/`release`; `LlamaCppServer`/`ColibriServer(process_port=...)`, `ModelService._process_port`); манифест требует `tasks >=1.1` | `adapters/{service_process,llamacpp,colibri}.py`, `application/model_service.py`, манифест, тесты | ACE-P01, D-085 |
| 19 | заморозка локального кодового агента по решению владельца DKP OS: во встроенном режиме `run_llm_analysis` отказывает (POLICY_DENIED) до обращения к модели, кнопка LLM-анализа в окне лаборатории недоступна с пояснением; отдельный режим поставщика и остальные службы не изменены | `application/lab_service.py` (`llm_frozen`), `adapters/host_embedded.py`, `ui/screens/adaptive.py`, тест `tests/test_ace_module.py::test_local_code_agent_is_frozen_in_dkp_os` | S-28 §3.3, D-092 |

Зависимости: `psutil`, `numpy` (у поставщика не была указана, хотя используется), `fastapi`/`uvicorn` (HTTP-адаптер), необязательный `torch` (CPU, `requirements-learning.txt`).
