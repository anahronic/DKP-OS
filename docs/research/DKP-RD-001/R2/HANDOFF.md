# DKP-RD-001-R2 — Handoff

**Задание:** DKP-RD-001-R2 «Independent Verification and Final Corrections»
**Исполнитель:** Z.ai (инженер-исследователь) · **Дата:** 2026-11-30
**Архив:** DKP-RD-001-R2.zip · **Статус:** все пункты обзора координатора R2 выполнены
**Важно:** исследовательский прототип НЕ готов к производственной интеграции
без отдельного решения координатора (как и требует обзор §7).

## 1. Итог исправлений R2

| Замечание | Статус | Доказательство |
|---|---|---|
| Независимый прогон: 20 passed / 1 failed (test_ffmpeg_cancel_discards_partial) | Исправлено структурно | gate-worker: отмена только после получения gate-события; real-ffmpeg тест синхронизируется по первому progress-событию. Никаких sleep-гонок |
| Семантика отмены после успешного завершения | Добавлено и зафиксировано тестами | завершённое задание никогда не становится отмененным; отмена до публикации → cancelled без публикации. Оба порядка детерминированы |
| RD-R1-001 (CRITICAL): race при публикации | Исправлено | no-clobber публикация через os.link, per-job staged имена, all-or-nothing rollback; атака координатора (файл из progress-callback) → «collision», файл пользователя цел. repro_rd_r1_001.py: v2 OVERWROTE vs v3 REFUSED |
| RD-R1-002 (HIGH): JobSpec не глубоко неизменяем | Исправлено | рекурсивный freeze (MappingProxyType/tuple); мутации вложенных dict/list блокируются; изоляция от исходного dict; JSON round-trip. repro_rd_r1_002.py |
| RD-R1-003 (HIGH): OpenCV не сохраняет | Исправлено | cv2.imencode('.png') + запись байтов; выход читается самим OpenCV. repro_rd_r1_003.py |
| RD-R1-004 (MEDIUM): resize отклоняется схемой | Исправлено | 'size' в схеме (пара положительных int), обязателен при resize; негативные случаи отклоняются. repro_rd_r1_004.py |
| A01–A12 (замечания по коду) | 10 исправлено, 2 исправлено-код/документировано-как-UNVERIFIED (Windows) | таблица в CHANGE_REPORT §3; kill-tree POSIX проверен (pgrep пуст), bounded capture <60MB на 300k строк, stall watchdog реально срабатывает, test-ops отделены от production-реестра |
| Решения основателя/координатора | Применены | AGPL-3.0-or-later; CalculiX RESTRICTED (subprocess ≠ лицензионное решение); Natron→Phase 5; Prototype E→Phase 3; коммерческий анализ разрешён без покупок; Phase 1 = завершающая стадия |

**Тесты: 72 passed / 0 failed / 0 skipped × 3 прогона (~24 с), Linux.**
Воспроизведение: REPRODUCE.md. Полный маппинг замечание→тест: TEST_RESULTS.md.

## 2. Подтверждённые выводы (обновлённые)

1. Лицензия проекта: AGPL-3.0-or-later (решение основателя). 63/64
   движков реестра — OK для link/aggregate; 1 RESTRICTED (CalculiX);
   9 позиций с обязательствами/перепроверкой на каждую сборку
   (FFmpeg build flags, libmpv build, GEGL core vs plugins,
   dual-license выборы) + R1-список UNVERIFIED.
2. Prototype E v3 реализует и подтверждает тестами ключевые
   архитектурные механизмы: no-clobber атомарная публикация, глубокая
   неизменяемость спецификации, watcher-отмена (в т.ч. молчащих
   процессов), kill-эскалация по группе процессов, stall-watchdog,
   ограниченный захват вывода, аудит, изоляция risky-движков (refusal
   policy до Phase 3 worker-pool).
3. Четыре уровня интеграции не смешиваются: 39 theoretical / 26
   documented / 6 experimental / 0 in-DKP-OS (прототип не
   интегрирован; Phase 1 — отдельная работа основной команды,
   завершающая стадия).

## 3. Неподтверждённые гипотезы / открытые вопросы

1. Windows: все ветки кода есть, но НЕ проверены (killpg→terminate/kill,
   os.link на NTFS, fallback). Совместимость с Windows НЕ заявляется.
2. Worker-pool для risky-движков (bpy, opencv в продакшене) — дизайн
   Phase 3; сейчас изоляция = отказ.
3. UNVERIFIED-лицензии из R1 (VST3 SDK MIT raw, Little CMS, Cairo,
   OpenSubdiv, SageMath, Ardour/Natron/LibreCAD or-later статусы,
   Blender/GIMP/Ardour AI-политики) — не изменилось.
4. CalculiX: требуется разъяснение upstream («version 2» vs «or later»);
   до этого — только отдельный процесс, и то после подтверждения формы
   интеграции как mere aggregation.

## 4. Выполненные эксперименты (R2)

| Эксперимент | Результат |
|---|---|
| 72 автотеста Prototype E v3 (Linux) | 72/72 × 3 прогона |
| repro_rd_r1_001 (атака координатора) | v2: OVERWROTE (баг воспроизведён) · v3: REFUSED (исправлено) |
| repro_rd_r1_002 (мутации JobSpec) | все блокируются, изоляция и сериализация ok |
| repro_rd_r1_003 (OpenCV save) | v3 сохраняет, выход валиден для cv2.imread |
| repro_rd_r1_004 (resize schema) | позитив + 5 негативных случаев корректны |
| kill-tree (POSIX) | внучерный процесс убит группой, pgrep пуст |
| bounded capture | 300k stderr-строк: хвост ≤300KB, RSS <60MB, no deadlock |
| stall watchdog | срабатывает (state=stalled); выключен по умолчанию |
| реестр R2 | 64×20, вердикты AGPL, фазовый план |

Баги, найденные новыми тестами в самом v3 (4 шт.: os.link не убирает
staged; отсутствие тест-схем; ложное предположение о staged во время
выполнения; policy не в JobSpec) — исправлены и задокументированы в
TEST_RESULTS.md (honesty section).

## 5. Невыполненное и почему

1. Windows-прогон тестов — нет Windows в песочнице (задача для Claude Code).
2. MLT/GIMP/ImageMagick/OptiX/NVENC — нет root/GPU (R0-сценарии актуальны).
3. Коммерческий анализ JUCE/Tracktion/Rubber Band/Potrace — разрешён,
   но вне объёма R2; таблица-каркас в LICENSE_COMPATIBILITY §5.
4. Юридическая верификация UNVERIFIED-лицензий — требует доступа к
   первоисточникам/Windows-машине.

## 6. Вопросы для координатора

1. Прототип v3 (1046 строк + 72 теста) готов как затравка Phase 3;
   требуется ли отдельное решение об интеграции сейчас или отложить до
   начала Phase 3?
2. CalculiX: направить запрос upstream о статусе «version 2» или сразу
   зафиксировать правило «только отдельный процесс + подтверждение
   mere aggregation»?
3. Запускать ли Windows-верификацию (pytest + Job Objects tree-kill
   spike) у Claude Code в ближайшем спринте?

## 7. Задачи для Claude Code (Windows-машина; не мешая текущей работе)

1. Прогнать `python3 -m pytest test_prototype_e_v3.py -v` на Windows;
   зафиксировать фактические результаты (ожидаемы skip/fail в
   TestKillTree и, возможно, RSS-тесте — это документированные
   ограничения, не заявленные возможности).
2. Спайк Job Objects для tree-kill + named shared memory (предпосылка
   shm-архитектуры).
3. R0-сценарии: melt headless, GIMP batch, ImageMagick, OptiX/NVENC.
4. Доверификация UNVERIFIED-лицензий (список §3.3 + R1 §7).
5. AI-политики Blender/GIMP/Ardour.

## 8. Файловая карта архива

```
DKP-RD-001-R2.zip
├── DKP-RD-001_REPORT.md          основной отчёт (R2)
├── CHANGE_REPORT.md              разбор всех замечаний (ID/статус/причина/фикс/тест/результат/ограничения)
├── TEST_RESULTS.md               72/72 + маппинг + честные ограничения среды
├── REPRODUCE.md                  инструкции воспроизведения
├── HANDOFF.md                    этот файл
├── ENGINE_ADAPTER_PROPOSAL.md    архитектура (R2)
├── LICENSE_COMPATIBILITY.md      лицензионная карта (после решения AGPL-3.0-or-later)
├── ENGINE_REGISTRY.xlsx          64×20, R2-вердикты и фазовый план
├── ENGINE_INTEGRATION_MATRIX.csv машинночитаемая версия
├── ENGINE_PROTOTYPES/
│   ├── prototype_e_v3.py         исправленный прототип (R2)
│   ├── test_prototype_e_v3.py    72 теста
│   ├── repro_rd_r1_001..004.py   воспроизведения багов (v2 vs v3)
│   ├── prototype_e_v2.py         R1-версия (для сравнения до/после)
│   └── (R0/R1 артефакты: A_ffmpeg, B_blender, C_video, D_raster, E_adapter_v0)
└── license_data/                 58 текстов лицензий + VERIFICATION_LOG.md (R1, без изменений)
```

Факты/гипотезы/эксперименты разделены как и в R1: колонки L_exp/L_doc
(факты), L_theor (гипотеза), UNVERIFIED (открытые), тестовые
доказательства — в TEST_RESULTS/CHANGE_REPORT. Основной репозиторий не
изменялся; работа Claude Code и Phase 1 не затрагивались.
