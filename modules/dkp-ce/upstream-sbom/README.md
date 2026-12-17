# SBOM DKP-CE v0.2.0

Собственные пакеты: dkp-ce 0.2.0 (src/dkp_ce), dkp-ce-hub 0.2.0 (server/dkp_ce_hub).
Сторонние зависимости (лицензии всех совместимы с AGPL-3.0-or-later, см.
docs/DEPENDENCIES.md, NOTICE):

| Компонент | Область | Лицензия |
|---|---|---|
| PySide6 6.12.1 | desktop UI | LGPL-3.0 (Qt exceptions) |
| fastapi 0.128.0 | server extra | MIT |
| uvicorn 0.44.0 | server extra | BSD-3-Clause |
| SQLAlchemy 2.1.9 | server extra | MIT |
| psycopg 3.3.9 (binary) | PostgreSQL driver (deployment, v0.2.0) | LGPL-3.0 |
| PyJWT 2.12.1 | server extra | MIT |
| pytest 9.0.2 / pytest-qt / pytest-cov / httpx / jsonschema / Pillow | dev | MIT / BSD-3 / MIT |

Точные версии окружения прогона: sbom/runtime-deps.txt (pip freeze на дату
сборки). Секретов и персональных данных в архиве нет.
