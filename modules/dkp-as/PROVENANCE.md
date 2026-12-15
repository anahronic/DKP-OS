# DKP Audio Studio в DKP OS — происхождение рабочей копии

| Поле | Значение |
|------|----------|
| Подсистема | DKP Audio Studio (запись, сведение, MIDI, экспорт; нативный движок C++20 и домен на Python) |
| Исходный артефакт | `DKP-AS_IMPLEMENTATION_v0.7.0.zip`, SHA-256 `7b5fd4c39b4b0fd7dc9835b4a7fc2275be99a654f48c5c4889e6d15c8f8dbcaf` (248 записей); совпадает с файлом сумм поставщика; хранится неизменяемым вне Git (`Z.ai DKP-OS дополнения/DKP Sound studio/`) |
| Справочный комплект | `DKP-AS_ZAI_INPUT_v0.7.0.zip`, SHA-256 `f6fcd94fd2e8a19094d2e6894edc0ee6490ce9b6f66c183e3e01fcbabeb4584e` (DEV-001…007, QA, база v0.6.0 `f741b3ad…` для контроля регрессий) — не импортируется |
| Статус базы | разрешённая база импорта (D-095, S-31); не принятый продукт |
| Автор исходной реализации | Z.ai (задания DKP-AS-DEV-001…007) |
| Лицензия | AGPL-3.0-or-later (заявлена поставщиком; полный текст — `LICENSE`, официальный текст GNU, SHA-256 `0d96a4ff…`); сторонние: miniaudio 0.11.26 (MIT-0 / public domain), VST3 SDK и CLAP (MIT) — исходники не входят в репозиторий, получаются по закреплённым версиям с проверкой SHA |
| Основание доработки | S-30 §6 (этап D, AS8R-01…09, D10…D13), D-095 |
| Дата переноса | 2026-12-13 |
| Способ получения | `tools/vendor_import.py extract --strip DKP-AS --case-conflicts exclude`; код поставки при переносе не запускался |

## Перенос (первый коммит рабочей копии)

Файлы скопированы **без изменений содержимого**, каждый сверен по SHA-256 (`SOURCE_MANIFEST.json`). Раскладка:

| В архиве (`DKP-AS/…`) | В рабочей копии |
|------------------------|-----------------|
| `src/dkpas/` | `dkpas/` |
| `tests/` | `dkpas_tests/` |
| `native/`, `host_adapter/`, `fixtures/`, `localization/`, `resources/`, `tools/` | те же имена (`host_adapter/dkp-plugin.json` → `upstream-dkp-plugin.json`) |
| `docs/`, отчёты и состояние поставщика (`CHANGELOG.md`, `CLAUDE_PENDING_TASKS.md`, `PROJECT_STATE.*`, `README.md`, `THIRD_PARTY_SOURCES.md`, `dependency-lock.json`, `NOTICE`, `INPUT_ACK.json`) | `docs/upstream/` — заявления поставщика, не доказательства |
| `pyproject.toml` | `upstream-pyproject.toml` |
| `CMakeLists.txt`, `CMakePresets.json`, `Makefile.native.in` | те же имена |

Контрольная сумма перенесённого дерева (211 файлов; SHA-256 строк `путь\0sha256\n` по возрастанию пути):
`cbd51902454527d18cb8bba5268450a95c61ca6ab84e7d8eea8ab5d5094a9f4d`.

## Не перенесено (полный список с SHA-256 — `SOURCE_MANIFEST.json`, `not_imported`)

| Что | Почему |
|-----|--------|
| `DKP-AS/core` (53 420 032 байт) | дамп памяти процесса Linux (ELF ET_CORE); входил в манифест поставщика — целостность не означает безопасность; не вскрывается |
| `tools/Build.ps1`, `tools/build.ps1` | имена различаются только регистром (в Windows один затирает другой); сборка — собственная DKP OS |
| `evidence/` (18 файлов) | журналы поставщика; проверки DKP OS выполняются заново |
| `examples/demo/` (7 файлов) | готовые результаты демонстрации (WAV, проект) |
| `.github/`, `dkp-as`, `dkp-as.cmd`, `.gitignore`, `ui/dkp_as_viewer.html` | CI, лаунчеры и вспомогательные файлы поставщика |
| `licenses/` (2 файла), `LICENSE` | текст отличался от официального — заменён официальным текстом GNU |
| `MANIFEST.sha256` | манифест поставки (включал дамп) — заменён `SOURCE_MANIFEST.json` |

## Воспроизведение исходной поставки (до правок DKP OS)

Linux (WSL Ubuntu 22.04, g++ 11.4, CMake 3.22, miniaudio 0.11.26 с проверкой SHA): сборка Release, CTest **17/17**;
`dkpas_tests/test_as7_integration.py` — 17 тестов проходят, затем **Segmentation fault** (exit 139) в
`NativeGraph.destroy` ← `StudioController.shutdown` ← `test_capture_success_commits_undoable_take` (AS8R-01, как в
доказательствах координатора 2026-12-13).

## Изменения DKP OS

Каждое изменение — с регрессионным тестом; перечень — `CHANGELOG.md` модуля и итоговый отчёт DKP-DEV-011.

## Исходные технические задания (D9)

`docs/specifications/DKP-AS-DEV-001…007.md` — без изменений из входного комплекта `DKP-AS_ZAI_INPUT_v0.7.0.zip`
(SHA-256 `f6fcd94fd2e8a19094d2e6894edc0ee6490ce9b6f66c183e3e01fcbabeb4584e`, импорт `tools/vendor_import.py`;
SHA-256 каждого файла совпадает с манифестом комплекта). Из них `tools/build_catalog.py` строит
`docs/ACCEPTANCE_CATALOG.json` и `.md`; статусы и поля инвентаризации — только `docs/inventory/current.json`
(проверено в DKP OS; исходная инвентаризация DKP-DEV-011-R1 — `docs/inventory/baseline_4a65cc0.json`), заявления
поставщика из `docs/upstream/ACCEPTANCE_MATRIX.*` не переносятся.
