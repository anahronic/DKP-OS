# ADR-0001: стек — Python 3.12 + PySide6 + SQLite/FTS5, тяжёлое в extras

Контекст: совместимость с DKP-OS (Python 3.12, PySide6 — версия хоста
6.11.2/6.12.x проверена), офлайн по умолчанию, веса не в поставке.
Решение: ядро — psutil+PySide6; FastAPI/uvicorn — extra [server];
torch/peft — extra [lora]; llama.cpp — внешняя сборка по рецепту.
Последствия: ядро ставится без сети; LLM-путь явно опционален.
