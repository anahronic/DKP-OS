# Constraints

* requirements-freeze.txt — зафиксированные версии стенда разработки
  (Linux x86_64, Python 3.12.16): `pip install -r
  constraints/requirements-freeze.txt`.
* pyproject.toml — диапазоны зависимостей (основные: psutil, PySide6;
  optional extras: [server], [dev], [lora]).
* Веса моделей и бинарник llama-server в поставку не входят
  (docs/INSTALL_RU.md).
