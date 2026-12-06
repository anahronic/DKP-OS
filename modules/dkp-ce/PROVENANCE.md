# DKP-CE в DKP OS — происхождение рабочей копии

| Поле | Значение |
|------|----------|
| Подсистема | DKP-CE (Community Engine) |
| Исходный артефакт | `DKP-CE_IMPLEMENTATION_v0.2.0.zip`, SHA-256 `d1f19770c3a1ce5ac242df6c5a9d969869b800cf6093cec433f4d805f358bc97`; хранится неизменяемым вне Git ([учёт](../../docs/architecture/integration/DKP_CE_SOURCE_ARTIFACTS.md)) |
| Автор исходной реализации | Z.ai (задание DKP-CE-DEV-001) |
| Лицензия | AGPL-3.0-or-later (`LICENSE`, `NOTICE` поставщика сохранены) |
| Основание доработки | S-25 §2, §7 (2P): доработка и интеграция — Claude |
| Открытые находки | [DKP_CE_OPEN_ISSUES](../../docs/architecture/integration/DKP_CE_OPEN_ISSUES.md) (CE-F01…F24) |
| Дата переноса | 2026-12-06 |

## Перенос (первый коммит рабочей копии)

Файлы скопированы из распаковки проверенного архива **без изменений содержимого** (распаковка заново из
неизменяемого хранилища побайтно совпала). Изменена только раскладка:

| В архиве | В рабочей копии |
|----------|-----------------|
| `src/dkp_ce/` | `dkp_ce/` |
| `tests/` | `dkp_ce_tests/` |
| `server/` (Hub, `dkp_ce_hub`), `contracts/`, `docs/`, `examples/`, `evidence/`, `Dockerfile.hub`, `docker-compose.yml` | те же имена |
| `sbom/`, `tools/` | `upstream-sbom/`, `upstream-tools/` |
| `pyproject.toml`, `PROJECT_STATE.json` | `upstream-pyproject.toml`, `upstream-PROJECT_STATE.json` |

Не перенесён `MANIFEST.sha256` (содержит хеш самого себя, CE-F22).

Контрольная сумма перенесённого дерева (пути и содержимое 129 файлов, до правок): SHA-256
`70ecd452cda4b1b66c68464c49d91a65c40128020972dd852d1251d3d0914e1d`.

## Изменения DKP OS

Все правки относительно поставщика видны в истории Git (`git log -- modules/dkp-ce`).

| № | Что | Где | Почему |
|---|-----|-----|--------|
| 1 | пути тестов без `src/` и без путей машины поставщика (`/home/z/my-project/...`), импорт `dkp_ce_tests` | `dkp_ce_tests/` | раскладка рабочей копии, общий прогон DKP OS |
| 2 | символическая ссылка в Windows без прав разработчика — пропуск `PLATFORM:` | `dkp_ce_tests/integration/test_git_adapter.py` | правило DKP OS для WinError 1314 |

Зависимости сервера Hub: `SQLAlchemy`, `PyJWT` (MIT), `fastapi`, `uvicorn`; драйвер PostgreSQL (`psycopg`, LGPL) —
только для развёртывания, в среду DKP OS не ставится.
