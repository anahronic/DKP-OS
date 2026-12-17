# DKP-DEV-011-R1 — независимый аудит 1 (red team), рабочая копия 4a65cc0..6452d18 и незакоммиченные изменения

Аудит выполнил отдельный агент без контекста разработки, только чтение кода (без запуска тестов, сборок и сети),
2026-12-17. Ниже — его отчёт полностью по содержанию (на английском, как он был сдан; разметка списков
сжата). Рассмотрение каждого замечания,
исправления, коммиты и регрессионные тесты — в разделе «Рассмотрение» в конце документа.

---

Red-team review — DKP Audio Studio worktree (4a65cc0..6452d18 + uncommitted)

Reviewed read-only. The worktree was being modified during my review (test_r1_project_ops.py, project_ops.py,
audio_panel.py changed under me); line numbers are from the latest state I read. Key lines re-verified at the end.

## Findings (most severe first)

### 1. CRITICAL — Trusted audio broker (unsandboxed) trusts ring geometry from module-writable shared memory → sandbox escape
`dkpreadeditor/native/audio_broker/broker.cpp:58-69` (`pull_playback`: `ch = h->channels`, `ring_get(g_pb,
h->capacity, ch, …)`, `memset(out + take*ch, …)`), `:78-83` (`push_capture`: `ring_put(g_cap, h->capacity,
h->channels, w, in, n)`), `:188-198` (`test_null_clock` writes `buf` sized from the start-time channel count using
`g_hdr->channels`); `dkp_audio_shm.h:68-81`.
The ring file is created in `state_dir/audio/` (inherits the AppContainer SID's full-control ACE; the engine maps it
RW by design). On every device callback the broker re-reads `capacity`, `channels` and the counters from that file
with no local copy and no bound against the mapping size or the device buffer.
Failure scenario: sandboxed code (module, or a plugin host in the same AppContainer) sets `h->channels = 0x10000`
or `h->capacity = 0xFFFFFFFF` and chosen `pb_write/pb_read/cap_write`. `ring_get` then writes `take*ch` floats
(attacker-chosen values) past miniaudio's output buffer; `ring_put` writes at `g_cap + ((w+i)%capacity)*ch`, an
attacker-chosen offset up to many GB from the mapping → memory corruption, very likely code execution, in an
unsandboxed process with the user's rights. The engine side (`device_backend.cpp` `shm_pump`) does copy `ch`/`cap`
locally; only the trusted side is unprotected. No test tampers with the header from the module side
(`test_r1_broker` only checks engine-side validation of the broker).
Fix: in `main` keep `sr/ch/capacity/period` and the ring pointers in broker-local constants and never re-read them
from `Header`; bound every counter difference by the local capacity; size/iterate `test_null_clock` with the local
channel count; ideally put configuration in a separate read-only mapping. Add a test where a script rewrites the
header while the broker runs.

### 2. HIGH — After any recovery event autosave is disabled until an explicit Save; restore deletes the only on-disk copy
`studio_controller.py:436` (`… or self._recovery: return None`), `:278`, `:536-538`, `:541-545`.
`open_project` sets `_recovery = {"autosave": …, "takes": […]}`. `restore_autosave` pops `"autosave"` (leaving
`{"takes": []}`, still truthy), deletes the autosave file, then calls `autosave_now()` which returns `None` because
of that truthy dict; the background loop also keeps getting `None`. Same after "discard", after restoring a take,
and after a damaged autosave is reported (the panel offers no discard for that case).
Failure scenario: module crashes (e.g. a plugin crash) → user reopens and restores the autosave (file deleted,
session now only in memory) → works for an hour with zero autosaves → a second crash loses both the restored session
and the new work. No test checks that autosave resumes after restore/discard.
Fix: block autosave only while an unanswered usable autosave is pending (`self._recovery and
self._recovery.get("autosave")`); in `restore_autosave` write the new autosave before deleting the old (or replace
atomically).

### 3. HIGH — Graceful module stop loses an in-progress recording and unsaved edits; a grant change now triggers that stop silently
`studio_controller.py:1342-1353` (`shutdown`: `stop_autosave()` first, then `stop_recording()`); `:1321-1326` (take
committed only to the in-memory session, then `remove_rec_note`); `modules.py:216-217` (any grant change
deactivates the running module); `modules_ui.py:311-312` (enable→activate with no warning).
Failure scenario: user is recording and toggles any permission in Subsystems (or disables the module / closes DKP
OS). `dkp.shutdown` → `ctrl.shutdown()`: the take is committed only into the in-memory session and its `.rec.json`
note is deleted; no final autosave is written; process exits. On next open `find_interrupted_takes` sees no note, so
the WAV in `assets/rec` is an orphan never offered for recovery; edits since the last autosave (≤60 s) are lost too.
Live slot recordings (`live_service.py:543-548`) never write a note at all, and native engine shutdown
(`engine.cpp:786`) renames their capture to a final WAV no asset references.
Fix: in `shutdown`, after stopping the recording, write a final autosave (with fix #2) before stopping the autosave
thread; remove the rec note only once the take is in a saved manifest or an autosave; write notes for Live slot
captures; have the UI warn before restarting a running module with unsaved work / active recording.

### 4. HIGH (in combination with #1; MEDIUM alone) — Untrusted project can make the studio execute an arbitrary native binary
`plugin_service.py:24-30` (`dev.plugin_path` from the project manifest is used if the file exists); `host.py:429-430`
(`sandboxed()` ⇒ trusted); `model.py:633`. No check that the path is a scanned registry entry or within
`plugins.read` folders; quarantine and scan-time SHA-256 are bypassed; `plugins.read` not required at all.
Failure scenario: a `.dkpas` project ships `assets/x.clap` (DLL/.so) and a device with `plugin_path =
<bundle>/assets/x.clap`. User copies the project into the studio folder, opens it, presses Play/Export →
`dkpas_plugin_host` loads attacker code inside the AppContainer, from where it can rewrite the broker ring header (#1).
Fix: resolve plugins only via `registry.find(plugin_id)` restricted to granted plugin folders and verify the recorded
SHA-256; treat `plugin_path` as a hint that must lie inside a granted folder; refuse quarantined/changed plugins.

### 5. MEDIUM — `plugins.read` revocation is not enforced for system plugin folders on Windows; the new test only checks module cooperation
`sandbox.py:461-466` (skip grant because "already readable by every AppContainer"), `sandbox_win.py:204`,
`module_host.py:276-288` (revocation only drops `DKPAS_PLUGIN_DIRS`), `worker.py:441-445` (voluntary refusal).
The AppContainer is not LPAC (`sandbox_win.py:556-558`), so ALL APPLICATION PACKAGES can read `Program
Files\Common Files\CLAP|VST3` regardless of the permission.
Failure scenario: after the user revokes `plugins.read`, compromised module code (or a project via #4) can still
read and load system-installed plugins; `test_revoking_a_grant_of_a_running_module_takes_effect_at_once` passes only
because the module checks an env var, not because the sandbox enforces anything. The permission dialog implies a
boundary that does not exist.
Fix: either use LPAC (then the check must look at S-1-15-2-2) or state plainly that `plugins.read` gates only user
folders; fix #4 so the module itself never loads paths outside granted folders; add a test that tries to open a
Common Files file after revocation.

### 6. MEDIUM — DKP OS reads/writes at module-supplied paths (confused deputy)
`dkpreadeditor/shell/audio_panel.py:665,673` (`last_export = r.get("path")` from the module result), `:677-684`
(`copy_export`: `os.path.isfile` then `shutil.copyfile(self.last_export, dest)`), `:466-471` (`import_file` writes
into `state_dir/inbox`).
Failure scenario (export copy): a compromised module returns `path = "%APPDATA%\…\secrets"` or (Linux) a symlink in
its folder → `~/.ssh/id_rsa`; when the user clicks "Save copy", unsandboxed DKP OS copies that file wherever the user
picks — defeats the sandbox's read restriction. (Import, Linux): module replaces `state_dir/inbox` with a symlink →
DKP OS writes the user's file outside the module folder. Neither goes through `core/safefile.py` (CLAUDE.md
DKP-QA-001 requires it for new file-writing code).
Fix: keep the DKP-OS-computed export path (or re-resolve: `realpath` inside `state_dir`, no link/reparse along the
way, refuse otherwise); use `safefile`/no-follow semantics for the inbox write and check `inbox` is not a link.

### 7. MEDIUM — Race: `open_project` swaps project state without the controller lock while the autosave thread snapshots
`studio_controller.py:261-279` (no `self._lock`) vs `autosave_now` `:433-441`; `_store_save` `:411-425` also unlocked.
Failure scenario: old project dirty; in the window after `self.session = sess` but before `project_root` is
updated, the autosave thread snapshots the new project's session and writes it into `<old project>/autosave/
autosave.json`. Next time the old project is opened it is offered as "an autosave newer than the project"; accepting
replaces the old project with the other project's content.
Fix: do the whole swap in `open_project`/`new_project`/`_store_save` under `self._lock`; store the root inside the
autosave payload and check it on read.

### 8. MEDIUM — Normal recording during a Live slot recording kills the live recording
`live_service.py:546` (`start_capture_bridge` without setting `ctrl._capturing`), `studio_controller.py:1187`,
`:1232-1242`.
Failure scenario: while a slot is recording, `as.record.start` passes the `_capturing` check, swaps the device
(`_open_device_for`), native start fails with ERR_STATE, then `_release_device(eng); eng.stop()` — the running
Live performance and its take are cut off.
Fix: one capture-ownership flag in the controller set by both paths; refuse before touching device/engine.

### 9. MEDIUM/LOW — PID-based stale-lock takeover is wrong inside bubblewrap's PID namespace
`project_io.py:139-146`, `:184-190`; `sandbox_linux.py:44` (`--unshare-pid`).
Lock PIDs are namespace-local. A module process restarted after being killed mid-save usually gets the same
in-namespace PID → `pid != os.getpid()` false → no takeover → Save fails `LockedByOtherWriter` for
`LOCK_STALE_SECONDS` (600 s). Conversely a PID from another namespace/machine (shared drive) is judged dead and a
live writer's lock is removed. Takeover itself is racy (two processes both remove and `O_EXCL`-recreate, both
believe they hold it).
Fix: write hostname + boot/namespace id + process start time into the lock and only take over when they match; or
use OS file locks (`msvcrt.locking`/`fcntl.flock`) held for the save.

### 10. LOW — Error-code passthrough lets real failures disappear
`sandbox_service.py:84-96`, `module_host.py:357-361`, `worker.py:327-331`, `commands_ui.py:71`. The worker maps
plugin `crashed`/`timeout`/`refused`/`unavailable` → `context_unavailable`; the shell's `bind()` silently drops
`context_unavailable` (no log, no `on_error`). A plugin crash becomes invisible when invoked from a bound
action/palette; a module can also launder its own failures into `permission_denied` in the command audit.
Fix: pass through only `invalid_params`/`cancelled` (maybe `budget_exceeded`); map everything else to `failed`, keep
the module's code in `details`.

### 11. LOW (weak test) — Fuzzer cannot find bugs in two of its targets
`autosave.py:88` (`read_autosave` catches every `Exception`) → the "autosave" fuzz target can never record a
finding. `project_store.py:362-363` converts every `load_session` exception (TypeError/KeyError/RecursionError…)
into `StoreError`, which `fuzz_parsers.py:137,263` counts as a "typed refusal".
Impact: "0 findings in 30 min" evidence for project/autosave parsers is largely meaningless; downstream consumers of
the parsed session (`restore_autosave`, `verify_assets`, compiler, `project_ops.state`) are not exercised.
Fix: classify only explicitly raised validation errors as refusals; after a successful parse run `open_project` +
compile + `state()` on the result.

### 12. LOW — Third-party source tree verification is self-referential
`build_native.py:67-75`, `:102`. Expected file hashes are stored in `.dkp-extracted` inside the same writable cache
directory; anyone who edits a header can rewrite the marker. Symlinks are recorded only as `"link"` (target
re-pointing undetected).
Fix: recompute expected hashes from the verified tarball's members on every build (or just re-extract), include
symlink targets.

### 13. LOW — Leftover files / unbounded growth
No cleanup of stale `state_dir/audio/*.ring` after a DKP OS crash (up to ~49 MB each at 384 kHz/8 ch) or of
`plugin-streams/plugin-*.shm` after the module is killed; every import leaves a full copy of the source in
`inbox/`; `set_midi_clip` replacing a clip leaves the old in-memory MIDI asset in `session.assets`
(`project_ops.py` `ap` closure) — written as an orphan `.mid` on every Save, base64'd into every autosave,
deep-copied into undo snapshots.
Fix: sweep stale rings/shm on module/session start; delete the inbox copy after import; drop superseded in-memory
assets in the edit (with undo restoring them).

## Checked and found sound
- `modules.py` restart-on-grant-change: old process stopped before new grants visible, brokers/net closed in
  `deactivate`, no deadlock (RLock, `_exited` early-returns while stopping).
- `AudioService`: grant checks on DKP OS's copy, record/loopback require `audio.record`, device ids validated by
  charset, each broker flag consumes its value (no arg injection), `MAX_STREAMS`, audit fail-closed, brokers stop on
  stdin EOF and on module exit/crash.
- Engine-side broker ring use: validates header, copies capacity/channels, bounds-checks counters.
- `project_store` `resolve`/`check_rel_path`: links/reparse points, traversal, reserved names (case-sensitive only —
  minor).
- Interrupted-save roll forward/back logic and torn journal line handling: correct.
- WAV recovery: `repair_wav_header` only truncates to complete frames present; 4 GiB RIFF limit not reachable by the
  capture writer.
- Plugin host: separate stdin reader thread (no pipe-fill deadlock); `proc_plugin` RT path never waits, offline wait
  bounded by heartbeat.
- `live.cpp` RT paths reviewed: no allocation/locks in the audio thread.
- `readable_by_all_app_packages`: ACL/ACE offsets parsed correctly, deny ACEs honoured; ACL grants revoked at session
  cleanup.
- `build_native` tar extraction uses `filter="data"`; `clean_archive_check.safe_extract` rejects absolute/`..`/drive
  paths.

---

## Рассмотрение

Все 13 замечаний проверены на ревизии 8f17ded (последняя до исправлений) и подтверждены: ошибочных нет. Для каждого
есть регрессионная проверка, которая на прежнем коде не проходит (для №1 и №4 это проверено отдельно: прежний брокер
падал с 0xC0000005, прежний модуль запускал библиотеку из проекта). Длительные испытания, затронутые исправлениями,
повторены на исправленной ревизии (раздел «Повторные испытания» ниже), второй независимый аудит — раздел «Аудит 2».

| № | Важность | Исходный статус | Исправление | Коммит | Регрессионная проверка | Итог |
|---|---|---|---|---|---|---|
| 1 | критическая | подтверждено (воспроизведено: прежний брокер падал 0xC0000005) | брокер берёт геометрию кольца только из своих проверенных аргументов, не из памяти, доступной модулю | b3f5fcb | `tests/test_audio_broker_tamper.py` (враждебная перезапись заголовка во время работы) | исправлено |
| 2 | высокая | подтверждено | автосохранение приостанавливается только пока ждёт решения пригодное автосохранение; восстановление записывает восстановленный сеанс как новое автосохранение (атомарная замена), прежнее не удаляется заранее | 37982cd | `dkpas_tests/test_r1_audit_data.py` (после восстановления, отказа, повреждённого файла) | исправлено |
| 3 | высокая | подтверждено | штатная остановка (закрытие DKP OS, отключение подсистемы, смена прав) завершает идущую запись, обычную и слота Live, затем пишет автосохранение; заметка дубля живёт, пока его не держит проект или автосохранение; «Подсистемы» предупреждают перед перезапуском | 37982cd | `test_r1_audit_data.py`; `tests/test_audio_plugins_sandbox.py::test_a_permission_change_during_a_recording_loses_nothing`, `::test_closing_dkp_os_during_a_recording_loses_nothing` | исправлено |
| 4 | высокая | подтверждено (воспроизведено: прежний модуль запускал библиотеку из проекта в песочнице) | в песочнице запускается только запись реестра поиска: файл в выданной папке (ссылки и точки соединения раскрыты), не в карантине, с SHA-256 из поиска; `plugin_path` проекта не используется | 0bd5c62 | `dkpas_tests/test_r1_audit_plugins.py` (11); `tests/test_audio_plugins_sandbox.py::test_a_project_cannot_make_the_studio_run_a_plugin_it_ships` | исправлено |
| 5 | средняя | подтверждено; LPAC не решает: `Common Files` открыт и ALL RESTRICTED APPLICATION PACKAGES (S-1-15-2-2), менять это может только администратор | право принуждается самой студией (без права: нет поиска, плагин не запускается, процесс плагина не стартует); ограничение ОС прямо сказано в описании модуля; папки пользователя без права закрыты песочницей | 0bd5c62 | `tests/test_audio_plugins_sandbox.py`: проверка ACL для LPAC, папка пользователя закрыта в песочнице, отзыв права при папке, доступной любой песочнице | исправлено (граница ОС задокументирована) |
| 6 | средняя | подтверждено | `safefile.path_inside`/`open_inside`/`create_inside`: только внутри каталога модуля, без перехода по ссылкам (POSIX — openat+O_NOFOLLOW; Windows — проверка до и после и совпадение файла); «Сохранить копию» и импорт идут через них | 4f84faa | `tests/test_safefile_inside.py` (9); `tests/test_audio_panel.py::test_the_panel_copies_and_writes_only_inside_the_studio_folder` | исправлено |
| 7 | средняя | подтверждено | смена проекта — под блокировкой контроллера; автосохранение чужого проекта распознаётся и не предлагается | 37982cd | `test_r1_audit_data.py` (3 с переключений против автосохранения каждые 10 мс; чужое автосохранение) | исправлено |
| 8 | средняя | подтверждено | запись и запись слота Live взаимно отказывают до обращения к устройству и движку | 37982cd | `test_r1_audit_data.py` (взаимный отказ) | исправлено |
| 9 | средняя/низкая | подтверждено | блокировка записи проекта — блокировка файла ОС (flock / LockFile), снимается ОС с завершением процесса в любом пространстве PID; содержимое файла не учитывается | af411ba | `dkpas_tests/test_r1_audit_lock.py` (свой PID в файле, живой писатель с несуществующим PID, 8 потоков × 20 и 6 процессов — побеждает ровно один) | исправлено |
| 10 | низкая | подтверждено | действие меню показывает отказ модуля; падение/зависание плагина во время вызова — `failed`; аудит и событие помечают коды, сообщённые самим модулем (`origin=module`) | 92c42c5 | `tests/test_module_error_codes.py` (3) | исправлено; коды отказа модуля `permission_denied`/`context_unavailable` сохранены как коды команды (их используют интерфейс и агенты), но больше не выдаются за решения DKP OS |
| 11 | низкая | подтверждено | методика 2: разбор без общих перехватчиков, затем использование принятого (открытие, состояние, граф, экспорт доли, сохранение и чтение), надзорный процесс для падений нативного кода. Новая методика сразу нашла 4 класса дефектов, исправлены: типы полей документа сессии (проверка по аннотациям и диапазоны), NaN/Inf в импортируемом файле, ошибки типов в разборе манифеста | 68eac9f | `dkpas_tests/test_r1_fuzz_smoke.py` (отрицательные контроли обеих фаз и падения процесса; 20 найденных входов повторяются без находок) | исправлено; прежние результаты фаззинга не засчитываются |
| 12 | низкая | подтверждено | ожидаемые хэши дерева сторонних исходников вычисляются из самого проверенного архива при каждой сборке; цели символических ссылок сравниваются | ac80c5f | `dkpas_tests/test_r1_bootstrap.py` (переписанная отметка, подменённая ссылка; вариант с жёсткой ссылкой) | исправлено |
| 13 | низкая | подтверждено | при запуске модуля убираются кольца потоков и файлы обмена плагинов, оставшиеся после аварии; копия импорта удаляется после импорта; замена MIDI-клипа не оставляет прежний ресурс (отмена возвращает) | 6be1156, 4f84faa | `dkpas_tests/test_r1_audit_cleanup.py` (5), `tests/test_audio_service_sweep.py` (3), `test_audio_panel.py` (папка inbox пуста после импорта) | исправлено |

Попутно найдено и исправлено: служба Live читала устаревшую позицию транспорта (запись слота не заканчивалась без
опроса панели и терялась при остановке; немедленная запись слота начиналась до первого кадра и не фиксировалась) —
37982cd; ответы и команды, пришедшие после удаления панели, вызывали ошибку Qt — 4f84faa.

### Сохранность несохранённых данных (пункт 8 решения)

Каждый сценарий проверен с идущей записью и несохранёнными правками; итог — повторное открытие проекта предлагает
автосохранение, восстановление возвращает правки и дубль.

| Сценарий | Проверка |
|---|---|
| аварийное завершение процесса студии (убит во время записи и во время сохранения) | `dkpas_tests/test_r1_crash_recovery.py` (9: окна прерванного сохранения, убийство во время записи, повреждённый файл записи) |
| аварийное завершение во время записи слота Live | `dkpas_tests/test_r1_audit_data.py::test_a_crashed_live_slot_recording_is_found_and_restored` |
| штатное закрытие DKP OS (главное окно) | `tests/test_audio_plugins_sandbox.py::test_closing_dkp_os_during_a_recording_loses_nothing` |
| отключение подсистемы, штатная остановка контроллера | `test_r1_audit_data.py` (обычная запись и запись слота) |
| смена и отзыв прав работающей подсистемы (перезапуск) | `test_audio_plugins_sandbox.py::test_a_permission_change_during_a_recording_loses_nothing`, `::test_after_revoking_plugins_read_…` |
| перезапуск подсистемы после сбоя (блокировка сохранения не держится) | `dkpas_tests/test_r1_audit_lock.py`, `test_r1_crash_recovery.py` (окно 4) |
| восстановление проекта (автосохранение, отказ от него, повреждённое и чужое автосохранение, незавершённый дубль) | `test_r1_audit_data.py`, `test_r1_crash_recovery.py` |
