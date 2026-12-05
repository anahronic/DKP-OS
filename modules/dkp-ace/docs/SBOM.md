# SBOM DKP-ACE v0.1.0

Собственные пакеты: dkp-ace 0.1.0 (src/dkp_ace). Все сторонние
зависимости совместимы с AGPL-3.0-or-later (см. THIRD_PARTY_NOTICES).

| Компонент | Область | Версия | Лицензия |
|---|---|---|---|
| psutil | аппаратная телеметрия (обязательно) | >=5.9 | BSD-3-Clause |
| PySide6 / Qt6 | desktop GUI (обязательно) | >=6.7,<7 | LGPL-3.0 (Qt exceptions) |
| fastapi [server] | HTTP-адаптер CE (optional) | >=0.115 | MIT |
| uvicorn [server] | HTTP-адаптер CE (optional) | >=0.30 | BSD-3-Clause |
| httpx [dev] | тесты API | >=0.27 | BSD-3-Clause |
| jsonschema [dev] | контрактные тесты | >=4.20 | MIT |
| pytest / pytest-qt / pytest-cov [dev] | тесты | >=8 / >=4.4 / >=5 | MIT / MIT / MIT |
| torch / peft / transformers [lora, optional] | экспериментальное обучение (BLOCKED без них) | >=2.2 / >=0.11 / >=4.44 | BSD-3-Clause / Apache-2.0 / Apache-2.0 |
| llama.cpp (внешняя сборка, НЕ входит в архив) | LLM-бэкенд | b6145+ (см. INSTALL_RU) | MIT |
| GGUF-модель (пользовательская, НЕ входит в архив) | веса LLM | пользователь выбирает | лицензия модели проверяется пользователем |

Зафиксированные версии фактически использованного стенда:
Python 3.12.16, PySide6 6.12.1, psutil 7.2.2, fastapi (см. constraints),
pytest 9.0.2, pytest-qt 4.5.0, uvicorn — constraints/requirements-freeze.txt.
