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

Все правки относительно поставщика видны в истории Git (`git log -- modules/dkp-ace`). Сводка — ниже, по мере
доработки.
