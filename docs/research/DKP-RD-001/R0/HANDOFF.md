# DKP-RD-001 — Handoff

**Идентификатор задания:** DKP-RD-001 «Integration Feasibility of Professional Open-Source Engines into DKP OS»
**Исполнитель:** Z.ai (инженер-исследователь) · **Дата:** 2026-11-30
**Архив:** DKP-RD-001.zip (все файлы этого пакета)

## 1. Исследованные технологии

64 движка по 10 категориям студий (Audio, Video, Raster, Vector, Animation, 3D, Engineering, Science, Data, Documents). Полный список с версиями, лицензиями, уровнями интеграции и источниками: ENGINE_REGISTRY.xlsx / ENGINE_INTEGRATION_MATRIX.csv. Каждая строка содержит ссылку на проверенный источник; непроверенные поля явно помечены.

## 2. Подтверждённые выводы (выполнены и проверены)

1. Единая среда реализуема: 41/64 движков интегрируются на Level 4-5 (встраиваемая библиотека), 17 — Level 2-3, 6 — только Level 0-1.
2. Прототип A (PASS): FFmpeg управляем из Python — метаданные, конвертация, монотонный прогресс, отмена SIGTERM с корректно финализированным частичным MP4.
3. Прототип B (PASS): Blender 5.0.1 через bpy-модуль — сцена, интерактивное изменение параметров, headless-рендер, экспорт GLTF. Level 4 доказан.
4. Прототип C (PASS): таймлайн-модель → компиляция в команду ffmpeg (xfade-композиция 2 клипов + аудио) — модель данных Video Studio работает.
5. Прототип D (PASS): один и тот же OpSpec выполнен тремя движками (Pillow, OpenCV, ffmpeg) — нормализация операций доказана.
6. Прототип E (PASS): Unified Engine Adapter — маршрутизация по capability, прогресс, отмена, изоляция сбоев, аудит-трейл (JSON), 3 движка одновременно.
7. VST3 SDK перелицензирован в MIT (3.8.1) — хостинг плагинов юридически развязан; CLAP тоже MIT.
8. Godot 4.6+ официально поставляет LibGodot (движок-как-библиотека, MIT).
9. Только AGPL-3.0 поглощает ВСЕ исследованные компоненты (включая JUCE и PyMuPDF); GPL-3.0 требует замены PyMuPDF; LGPL/Apache/MIT конфликтуют с in-process архитектурой.

## 3. Неподтверждённые гипотезы (требуют проверки на Windows-машине)

1. melt.exe из дистрибутива Shotcut работает без GUI (сценарий C-2 готов).
2. Частичный вывод melt после terminate играбелен (гипотеза: нет, moov не финализирован).
3. GIMP 3.2.8 сохраняет batch-флаги Script-Fu 2.10-стиля.
4. OptiX-рендер Cycles и NVENC на RTX 2080S (в песочнице нет GPU).
5. Named shared memory на Windows для shm-транспорта кадров.
6. Точные SPDX ~10 движков, помеченных "unverified" (страницы лицензий были недоступны из-за rate-limit).
7. Python-биндинги PyAudio/pyFluidSynth/rawpy (существуют, не проверены в сессии).

## 4. Выполненные эксперименты

| ID | Что | Результат |
|---|---|---|
| A | FFmpeg: probe + transcode + progress + cancel | PASS, отчёт JSON |
| B | bpy: сцена + параметры + Cycles-рендер + GLTF | PASS, PNG/GLTF приложены |
| C | Компилятор таймлайна → ffmpeg xfade + аудио | PASS, MP4 приложен |
| D | OpSpec → Pillow/OpenCV/ffmpeg | PASS ×3 |
| E | Адаптер: реестр, маршрутизация, отмена, изоляция, аудит | PASS, история задач JSON |

## 5. Невыполненные эксперименты и почему

1. MLT/melt — нет root в песочнице, пакет не устанавливается. Сценарий: C_video/mlt_scenario.md.
2. GIMP Script-Fu, ImageMagick — та же причина. Сценарий: D_raster/reproduce_scenario.md.
3. GPU-тесты (OptiX, NVENC, EEVEE с GPU-контекстом) — в песочнице нет GPU. На машине основателя (RTX 2080S) — Клоду.
4. Windows-специфика (ASIO, named shm, файловые блокировки) — песочница Linux.

## 6. Известные ограничения исследования

- Версии/лицензии проверены на 2026-11-30; поле быстро меняется (VST3-MIT — свежий пример).
- Не исследованы: HarfBuzz (текстовый движок), графики/plotting-стек, браузерный движок (Web Studio), движки OCR/ASR — кандидаты на DKP-RD-002.
- Процентных оценок соответствия не даётся (по условию §10) — только проверяемые уровни и критерии.
- LibreOffice проверен через Wikipedia (официальный сайт не отвечал из песочницы).

## 7. Архитектурные рекомендации (детали — ENGINE_ADAPTER_PROPOSAL.md)

1. Universal Engine Adapter: Engine Registry + Capability Registry + Adapter ABC + Supervisor + Event Bus — в Phase 1; изоляция процессов, IPC/shm, планировщик, восстановление — Phase 3-4.
2. Python никогда в сигнальном тракте аудио: нативный audio-host процесс, Python — только control plane.
3. Правило валидированных шаблонов команд на двигатель+версию (после бага trim+xfade в ffmpeg 7.1.5).
4. Семантика отмены как часть контракта адаптера (graceful_finalizes / kill_discards / cooperative).
5. Транспорты: JSON-RPC для управления, файлы для батча, shm/Arrow для кадров/аудио/таблиц, USD/GLTF для 3D-сцен.

## 8. Вопросы для координатора (ChatGPT)

1. Утвердить ли AGPL-3.0 как направление лицензии (решение — за основателем)?
2. Утвердить ли worker-process модель для bpy (Python 3.13 vs 3.12 ядра)?
3. Замораживать ли JSON-RPC схему адаптера в Phase 2 или после полевых испытаний Phase 1?
4. Приоритет второго исследования: HarfBuzz+текстовый стек, plotting, или Web-движок?
5. Включать ли Natron в реестр как «dormant» с явным запретом на зависимость, или исключить?

## 9. Вопросы для основателя

1. Окончательное решение о лицензии DKP OS (AGPL-3.0 рекомендовано исследованием).
2. Если AGPL отвергнут — одобрить ли замену PyMuPDF на PDFium/pypdf и отказ от JUCE free tier (это меняет Audio-архитектуру)?
3. Разрешение на исследование коммерческих лицензий JUCE/Tracktion/Rubber Band (только анализ условий, не покупка).

## 10. Задачи для Claude Code (по готовности, Windows-машина)

1. Выполнить C_video/mlt_scenario.md (melt headless, 4 шага + критерии приёмки).
2. Выполнить D_raster/reproduce_scenario.md (GIMP Script-Fu, ImageMagick, замеры cold-start).
3. Спайк OptiX + NVENC на RTX 2080S (Cycles headless с GPU, аппаратное кодирование).
4. Named shared memory spike (Windows) для ENGINE_ADAPTER_PROPOSAL §8.3.
5. Проверить SPDX непомеченных лицензий из ENGINE_REGISTRY.xlsx перед занесением в основной репозиторий.
6. Prototype E (scripts/prototypes/prototype_e_adapter.py, ~300 LOC) — кандидат в основу Phase 1 Engine Registry; прогнать на Windows (pytest-совместимых изменений не требует).

## 11. Файловая карта архива

```
DKP-RD-001.zip
├── DKP-RD-001_REPORT.md          основной отчёт
├── ENGINE_REGISTRY.xlsx          64 движка, 2 листа (реестр + сводка)
├── ENGINE_INTEGRATION_MATRIX.csv машинночитаемая версия
├── ENGINE_ADAPTER_PROPOSAL.md    архитектура Universal Engine Adapter
├── LICENSE_COMPATIBILITY.md      карта лицензий и конфликтов
├── RECOMMENDATIONS.md            резюме для главного архитектора
├── HANDOFF.md                    этот файл
└── ENGINE_PROTOTYPES/
    ├── README.md                 сводка + ключевые находки
    ├── prototype_a_ffmpeg.py … prototype_e_adapter.py (исходники)
    ├── A_ffmpeg/results/         JSON-отчёты + артефакты
    ├── B_blender/results/        рендеры PNG + GLTF + JSON
    ├── C_video/                  results/ + mlt_scenario.md
    ├── D_raster/                 results/ + reproduce_scenario.md
    └── E_adapter/results/        JSON-отчёт + история задач
```
