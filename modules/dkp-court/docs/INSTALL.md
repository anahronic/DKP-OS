# Установка и запуск DKP Court

## Требования

- Python ≥ 3.11 (рекомендуется 3.12)
- poppler-utils (для `pdftotext` — извлечение текста из официальных PDF;
  без него — автоматический fallback на pypdf)
- ~200 МБ диска (seed-корпус ~20 МБ + SQLite)

## Вариант 1: pip

```bash
python -m venv .venv && source .venv/bin/activate
pip install .            # зависимости: fastapi, uvicorn, pydantic, networkx, cryptography, pypdf
# dev: pip install -e .[dev]

python -m dkp_court.cli serve --port 8600
# Web UI:  http://localhost:8600
# API:     http://localhost:8600/api/v1/system/health
# MCP:     http://localhost:8600/mcp/v1/tools
```

## Вариант 2: Docker

```bash
docker compose up -d          # сборка + запуск, healthcheck встроен
docker compose logs -f dkp-court
```

## Вариант 3: из исходников (разработка)

```bash
make dev                     # pip install -e .[dev]
make test                    # 154 теста
make build-corpus            # построить корпус в $DKP_COURT_DATA (или дефолт data/)
make bench                   # бенчмарки: детерминизм + производительность
make validate                # научная валидация (метрики/Brier/калибровка)
make serve
```

## Конфигурация

| Переменная | Назначение | По умолчанию |
| --- | --- | --- |
| `DKP_COURT_DATA` | каталог данных (corpus.db, seed-корпус, журнал доступа, ключ vault) | `<репо>/data` |
| `DKP_COURT_HOST` / `DKP_COURT_PORT` | адрес сервера | 0.0.0.0 / 8600 |
| `DKP_COURT_MASTER_KEY` | мастер-ключ vault (SHA-256 от значения); при отсутствии генерируется key-file `.master_key` с правами 0600 | — |

**Первый запуск** автоматически строит корпус из seed-данных в
`data/corpus/` (реестр Кнессета + тексты законов + протоколы DKP с
верификацией SHA256SUMS + проверенные факты). При свежем `DKP_COURT_DATA`
seed копируется автоматически.

## Проверка установки

```bash
curl -s http://localhost:8600/api/v1/system/health
# {"status":"ok","version":"0.1.0"}

curl -s "http://localhost:8600/api/v1/corpus/stats"
# documents: 2070, laws: 2064, full texts: 2...

python -m dkp_court.cli check        # тестовый набор
```

## Обновление корпуса

```bash
python -m dkp_court.cli build        # полный ребилд (идемпотентен:
                                     # дедупликация по SHA-256 контента)
```

Инкрементальное обновление реестра требует актуализации CSV в
`data/corpus/register/` из официальных open-data пайплайнов Кнессета
(см. LEGAL_CORPUS_SOURCES.md, KNOWN_LIMITATIONS.md).

## Поиск проблем

| Симптом | Причина | Решение |
| --- | --- | --- |
| corpus 0 документов | seed не найден | проверьте `data/corpus/register/` в `DKP_COURT_DATA` |
| PDF-текст пустой | нет poppler | `apt-get install poppler-utils` (fallback pypdf включён) |
| SQLite thread error | старая версия | v0.1.0 использует RLock — обновите код |
| порт занят | — | `DKP_COURT_PORT=8601 make serve` |
