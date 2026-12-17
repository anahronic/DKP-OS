# Интеграция в DKP-OS (DKPReadEditor)

## Точка интеграции
Студии DKPReadEditor: `dkpreadeditor/studios/` + HandlerRegistry
(ADR-0003, `register_builtin`). Базовый коммит dkp-os: **c8a488a**
(release v1.5.0, ветка main). Лицензия AGPL-3.0 — модуль совместим.

## Что сделано (ветка graphics-studio в dkp-os)
- `dkpreadeditor/studios/graphics/` — пакет студии: `GraphicsStudioHost`
  (одно окно редактора на оболочку, ленивая инициализация) +
  регистрация обработчика `graphics.edit` для 17 форматов (dkpg/psd/psb/
  ora/растры/svg) с приоритетом над fallback-просмотрщиком PDF-студии
  (который ранее получал изображения).
- `mainwindow.py`: свойство `graphics` (хост студии).
- Файлы студии не тянут dkpgraphics при импорте (try/except ImportError)
  — оболочка работает и без модуля.
- Патч: `integration-dkpos-graphics-studio.patch` (git format-patch,
  один коммит e0c3160 поверх main).

## Правила (AGENTS.md dkp-os)
Z.ai не пишет в основной репозиторий (роль исследователя/аудитора) —
ветка подготовлена локально и прилагается патчем; слияние — штатным
процессом проекта (решение владельца). Модуль dkpgraphics поставляется
отдельно (pip install) и самодостаточен (ТЗ §1.2: собственное ядро,
тесты, API; ни один обязательный сценарий не требует внешних редакторов).

## Проверка интеграции
1. применить патч к main: `git am integration-dkpos-graphics-studio.patch`
2. `pip install -e /путь/к/dkp-studio`
3. в DKPReadEditor открыть .png/.dkpg → откроется Graphics Studio.
4. Автономный запуск: `dkpgraphics studio`.
