# DKP-DEV-011-R1 — независимый аудит 2 (red team) исправлений по аудиту 1, 8f17ded..7dcd76a

Аудит выполнил отдельный агент без контекста разработки, только чтение кода (без запуска тестов, сборок и сети),
2026-12-17, по решению координатора (пункт 11: повторный аудит после устранения замечаний, особое внимание —
регрессиям исправлений). Ниже — его отчёт полностью по содержанию (на английском, как он был сдан). Рассмотрение
каждого замечания — в разделе «Рассмотрение» в конце документа.

---

Red-team review 2 — R1 audit fixes 8f17ded..7dcd76a (HEAD), read-only (no tests, builds or network).

**Summary:** nothing critical. The broker fix (#1) and plugin resolution (#4) hold. One serious defect in how
untrusted files are handled: older than these fixes (introduced in 23ad59c), and neither audit nor the fuzzer covers
it (H1). The main regressions come from two things together: the new document check runs only on read, and autosave
now resumes after a "damaged" autosave. #3, #5 and #11 are only partly closed.

## Findings (most severe first)

### H1. HIGH (pre-existing since 23ad59c, not a regression) — a crafted Save-As marker deletes the studio folder
- Where: `project_store.py:315-343` (`recover`), run on every open (355, 362), in-place save (414) and Save As (437).
- Cause: the `staging` and `backup` names come from `.<name>.dkpas.dkpas-txn.json` next to the bundle and only pass
  through `basename()` (326-327); `shutil.rmtree(staging, ignore_errors=True)` (339) runs whenever the marker exists
  and staging is a directory other than dest. `basename(".") == "."` and `basename("") == ""`, so staging becomes the
  parent folder. Projects live directly in the module state dir, so a marker `{"staging": "."}` deletes every project,
  autosave and recording of the studio (only the final rmdir fails, and that error is ignored).
  `"staging": "Album.dkpas"` deletes one sibling project; `"backup": "Album.dkpas"` renames a sibling to
  `<name>.replaced-…`.
- Scenario: an archive with `Song.dkpas/` plus the hidden marker is extracted into the studio folder (the same "user
  copies a project into the studio folder" path as audit-1 #4); the user opens Song.
- Fix: accept only the exact names `_save_as` generates (`.{stem}.staging-[0-9a-f]{8}.dkpas`, `.{stem}.backup-…`); on
  anything else report the marker as damaged and delete nothing; never rmtree a link or any directory that is not a
  staging directory by name; add the marker to the fuzz targets.

### M1. MEDIUM (regression, 68eac9f/7dcd76a) — the studio saves values its own reader refuses, so the project no longer opens
- Where: the check is `model.py:938-954` (`from_dict` → `check_document`) with `_RANGES` at 999-1025. Nothing
  equivalent runs on edit or save; `save_session` and `_save_in_place` never read the result back.
- Reachable examples:
  - `as.clip.move` / `as.clip.import` with `start_s` above about 2.29e7 s at 48 kHz → `start_tick` > 2^40
    (`project_ops.py:489-496`, 541-557, 196). The schema is a plain number with no maximum (`worker.py:216`, 236); an
    agent passing milliseconds for a 7-hour position is enough.
  - `as.live.slot.set` with `follow_after` > 1e6: `studio_controller.py:838-842` copies it raw, and
    `SessionSlot.__post_init__` only requires ≥ 0. Reader limit at 1017.
  - `as.live.learn` with `scene` < -1 or > 100000: `worker.py:527` and `live_service.py:704-707` set no bound. Reader
    limit at 1018.
  - Untrusted input: a crafted `assets/rec/*.wav.rec.json`. `channels`, `sample_rate` and `position` are not checked
    (`autosave.py:183-192`). If the user accepts the recovery prompt, `restore_take` (`studio_controller.py:603-635`)
    creates an asset or clip outside `_RANGES`.
  - Same class, pre-existing: `live_set_slot` on a cell that is being slot-recorded. `_finish_record` then appends a
    second slot for that cell (`live_service.py:649`), and `__post_init__` refuses it on read as "duplicate slot".
- Effect: Save succeeds silently and the next open fails with `invalid_project`; the autosave of that session is
  reported damaged, then overwritten (M2); a crash during Save As rolls back to the old copy
  (`_is_valid_project(staging)` is false). Before 68eac9f these projects opened.
- Fix: one validation table on both sides — run `check_document` (or the per-field ranges) in `execute_edit` or before
  save and autosave, and refuse with a typed `invalid`; bound the command parameters and the note fields; consider
  clamping or repairing non-structural range violations on read instead of refusing the whole project.

### M2. MEDIUM (regression from the #2 fix) — a damaged or "foreign" autosave is silently overwritten
- Where: `studio_controller.py:283-286` and 498-502 (`_autosave_pending_decision` is false for damaged/foreign),
  autosave loop at 510-520.
- Effect: the next autosave, at most 60 s after the first edit, replaces the file. "Damaged" now covers everything the
  stricter parser refuses: autosaves from earlier versions (68eac9f itself says the standalone GUI's `"0"*64`
  in-memory hash is now refused), any M1 value, or a single bad field. Before, autosave was blocked, so the file stayed
  on disk. The panel only shows a status-line text (`audio_panel.py:292-293`).
- Fix: before autosave resumes, move a damaged or foreign autosave aside (e.g. `autosave/damaged-<ts>.json`, bounded
  count) and tell the user where it is.

### M3. MEDIUM (#3 only partly closed) — a take whose crash note was released for an autosave is lost if that autosave is not restored
- Where: `studio_controller.py:491-495` releases the note after every autosave; 289-293: takes held by the autosave
  are not offered on open; `autosave.py:161-195`: only notes lead back to takes.
- Scenario: the user records; a normal stop or a crash happens after an autosave. On next open the prompt asks
  "Restore autosave?". The user answers No, presses Esc or closes the dialog (`audio_panel.py:296-300`: anything but
  Yes means `discard`). The autosave is deleted; the take WAV stays in `assets/rec` with no note and is never offered
  again. The same happens if that autosave is damaged (M1/M2) or overwritten (M4).
- Fix: release a note only when a saved manifest holds the take (`_store_save`); on discard, re-run
  `find_interrupted_takes` against the saved session and offer the takes the discarded autosave held; make dismissing
  the prompt mean "decide later", not discard.

### M4. MEDIUM/LOW (new shutdown ordering) — the final autosave can be replaced by an older one
- Where: in `shutdown` (`studio_controller.py:1441-1466`) the final `autosave_now()` (1461) runs while the autosave
  thread may still be writing an older snapshot; the thread is joined only at 1464 (`stop_autosave`).
- Cause: `_atomic_write` (`autosave.py:34-49`) has no serialization and no revision check, so the last `os.replace`
  wins.
- Effect: the final call's `_release_notes` has already deleted the take's note based on the newer snapshot; the take
  is orphaned and the last edits are lost. The same race exists for the explicit `autosave_now()` in `restore_take`
  (635) and `restore_autosave` (593). Minor: 489-495 set `_autosaved_revision` and `last_autosave` from a write that
  belonged to the previous project; only `_release_notes` is guarded by `root == self.project_root`.
- Fix: call `stop_autosave()` before finishing the recording and writing the final autosave; serialize autosave writes
  and never replace a file that holds a newer revision; release notes only for the revision actually on disk.

### L1. LOW/MEDIUM — long takes exceed the 5-second graceful-stop window
- Cause: `module_boot.py:143-145` replies to `dkp.shutdown` before it calls `handler.shutdown()`; DKP OS then gives 5 s
  before `kill_tree` (`module_host.py:488-491`, `sandbox_service.py:298-310`). In that window the module computes the
  SHA-256 of the whole take (`studio_controller.py:1397`), writes the autosave and joins the autosave thread for up to
  5 s (528-532).
- Effect: with a multi-GB take the module is killed first. The take is still recoverable through its note, but edits
  since the last periodic autosave are lost. The tests record only 0.5-1 s.
- Fix: write the final autosave before the hash (or hash during capture), and let the module ask for more time or
  signal completion within a generous bound.

### L2. LOW (#11 only partly closed) — the fuzzer still counts catch-alls as refusals, and some whole input classes are not fuzzed
- Catch-alls counted as refusals: `render()` turns every Exception, including MemoryError and TypeError, into
  RenderError (`render_service.py:261-270`), and RenderError is in `use_refusals` (`fuzz_parsers.py:131-140`) — so
  nothing in the export pipeline can become a finding, nor can MIDI/asset consumption when the native engine isn't
  built. `Session.from_dict` wraps AttributeError/TypeError/KeyError/ValueError/OverflowError/IndexError from the whole
  deserializer, including every `__post_init__` (`model.py:948-954`). `ProjectStore.open` wraps
  ValueError/TypeError/KeyError/OSError of `load_session`, including migration (`project_store.py:367`). Import wraps
  ValueError/RuntimeError/OSError (`project_ops.py:186`).
- No hang detection: "slow" is measured only after the call returns (`fuzz_parsers.py:479`), and the supervisor's
  `subprocess.run` (514) has no timeout. An infinite loop or deadlock stalls the run without a finding.
- Not fuzzed at all: the Save-As marker (H1), the journal, `.rec.json` notes (M1), `plugins.json`, asset files inside a
  bundle, and command parameters (where M1 lives).
- Fix: treat a typed error whose `__cause__` is not an explicit refusal as a finding; add a per-iteration watchdog
  that kills the worker and records `current.bin`; add targets for the marker, journal, notes and registry, plus a
  command-sequence fuzzer that ends in save → reopen.

### L3. LOW (regression, 4f84faa) — importing a file whose name contains ':' or '\' fails on Linux/macOS
- `audio_panel.py:526-540` builds the inbox name from the user's file name, and `create_inside` refuses names
  containing `/\:\0` (`safefile.py:269`). "Intro: Take 2.wav" imported fine before.
- Fix: replace those characters in the name instead of refusing.

### L4. LOW (same class as #6, outside the panel) — DKP OS follows a module-planted link at `state_dir/audio`
- Where: `audio_broker.py:94-111` (`os.listdir` follows a linked `audio` folder); 193-195 (`mkdir(exist_ok=True)`
  accepts the link); the unsandboxed broker then creates the ring with O_CREAT|O_TRUNC / CREATE_ALWAYS
  (`dkp_audio_shm.h:126-127`, 156).
- Effect on Linux/bwrap: the module points `audio` at any user-writable directory; the broker writes ~49 MB
  `<uuid>.ring` files there, containing microphone audio; the sweep deletes `<hex32>.ring` files there. Windows: the OS
  restricts junction creation from an AppContainer to targets the sandbox can already write, so nothing is gained
  there. The sweep's docstring says links are never followed. Also on Linux: the module can `ftruncate` the ring,
  which kills the broker with SIGBUS — that only stops its own stream.
- Fix: `lstat` the folder (no link or reparse point) and open the ring through a directory fd with
  O_NOFOLLOW|O_EXCL.

### L5. LOW — DKP OS-side failures are labelled as coming from the module
- `module_host.py:361` sets `details.module_code` for every ContractError from `service.call`, including DKP-side ones
  (call timeout, closed channel, dead process). The audit log and `command.failed` record `origin=module` for them,
  and `bind` shows a DKP-side `context_unavailable` as a module refusal.
- Fix: set `module_code` only when the error came from the module's own reply.

### L6. LOW — a filesystem without file locks looks like "locked by another writer"
- `project_io.py:139-150` (`_os_lock`) treats every OSError as "lock held". On a filesystem without flock
  (ENOLCK/ENOTSUP; some FUSE/CIFS mounts) every save fails with LockedByOtherWriter after 2 s and there is no fallback.
  On Windows there is no O_NOFOLLOW, so a LOCK that is a reparse point is followed (only an empty file can be created
  that way).
- Fix: distinguish "would block / access denied" from "not supported" and report the latter as such.

### INFO
- Plugin hash cache: `verify_unchanged` (`plugin_service.py:57-80`) trusts size and mtime_ns; an edit that keeps the
  size and restores the mtime is not re-hashed. Needs write access to a granted plugin folder (outside the threat
  model). Hashing a large VST3 bundle on first attach blocks the graph build.
- Lock order: `shutdown` takes the controller lock then the Live lock; Live `poll`, `_finish_record` and
  `_commit_tempo` take them the other way round. Not reachable today (commands are dispatched on one thread, the
  autosave thread never takes the Live lock), but it deadlocks if a second thread ever polls Live.
- 7dcd76a checked: the import limits (1 kHz..768 kHz, zero-frame refusal) are sound; the 0..16 gain range matches
  every writer in the tree; the harness fixes work (`new_uuid` calls `uuid.uuid4` by attribute, so the
  deterministic-id patch applies).

## Verdicts for the original 13

| # | Verdict | Evidence / residual |
|---|---|---|
| 1 | FIXED | `broker.cpp:53-59, 63-92, 194-205, 265-268`: geometry and ring pointers are local, counters bounded, indices modulo the local capacity; the tamper test is real. Residual: Linux ftruncate stops only the module's own stream; L4. |
| 2 | FIXED, with regression M2 | `studio_controller.py:498-502, 589-595`: restore writes a new autosave by atomic replace. |
| 3 | PARTIALLY FIXED | Shutdown finishes normal and slot recordings and autosaves (1441-1466); notes kept; UI warning (`modules_ui.py:313`). Gaps: M3, M4, L1. |
| 4 | FIXED | `plugin_service.py:88-110`: only a registry entry in a granted folder runs (links resolved), not quarantined, SHA-256 checked; the project's `plugin_path` is ignored. |
| 5 | PARTIALLY FIXED (documented OS limitation) | Enforcement in the module only; a compromised module or plugin can still read Common Files. Documented. |
| 6 | FIXED for the panel | `safefile.py:166-323`, `audio_panel.py:526-540, 745-769`. Residual: L3, L4. |
| 7 | FIXED | Swap under the controller lock; a foreign autosave is detected. Minor point in M4. |
| 8 | FIXED | `studio_controller.py:1287`, `live_service.py:539`; single-threaded dispatch. |
| 9 | FIXED | `project_io.py:135-201`: flock / LockFile per handle, fds not inherited, unlock then close. Residual: L6. |
| 10 | FIXED (caveat L5) | `ops_code`, `commands_ui.py:70-80`, `commands.py:276-289`; a module can still return `permission_denied` as the command code, now labelled `origin=module`. |
| 11 | PARTIALLY FIXED | Methodology 2 is real (supervisor, use phase, negative controls), but see L2. |
| 12 | FIXED | `build_native.py:55-131`; the archive is re-hashed before `tree_ok` on every build; link targets compared. |
| 13 | FIXED | Residual: L4. |

## Are the regression tests real?
Would fail on the old code: #1 (real broker, hostile header rewrites), #4 (real `resolve`, symlink/junction/hard-link
cases), #6 (Windows junction race via patched `os.open`; POSIX symlinks), #8 (old code: "failed", not "state"), #9
(threads and real processes), #10 (real `bind`, real audit records), #12 (rewritten marker, retargeted link, hard
link), #13.
Caveats: `test_r1_audit_data.py` is skipped as a whole when the native library is not built (module-level
`pytestmark`), including the #2 and #7 tests that need no native code; the #7 race half is probabilistic (the
regression value is in the deterministic "foreign autosave" half); the #3 tests record 0.5-1 s with no autosave thread
running, so M4 and L1 are untested; the #1 test is skipped if the broker isn't built, the #12 tests without the
fetched third-party cache; the #11 negative controls use a synthetic target, so they cannot detect the catch-alls
inside the real targets (L2), and the replay set passes partly because RenderError counts as a refusal.

## Checked and found sound
Broker (no geometry from the shared header; local capacity; local channel count for the test clock). safefile
(`path_inside` / `open_inside` / `create_inside`: same normalisation for check and open, case-insensitive on Windows,
FIFO cannot block, hard links refused, failed create removes only its own file, the Windows post-open check catches a
swapped component). Panel (the copy keeps the verified handle across the save dialog, writes through `write_atomic`;
the `_alive` guard drops late replies). Plugin resolver (project `plugin_path` never used in the sandbox; `inside()`
resolves links and junctions, refuses other drives; quarantine and SHA checks). OS lock (threads exclude each other;
the lock dies with the process in any PID namespace; old PID-format LOCK files harmless; no handle leaks).
`parse_autosave` (every in-tree writer of in-memory MIDI records a matching sha256 and size). `check_document` types
(compatible with `to_dict`; v1→v2 migration additive). Sweeps (strict names, regular files by lstat, a hard link loses
only its name; plugin-stream sweep once per process, never in the shared temp folder). Error mapping. MIDI clip
replacement (superseded asset removed only if unused; undo restores). Import (NaN/Inf, rates, zero frames refused;
inbox copy removed). Locking (`open_project` and `_store_save` under the controller lock without deadlocking against
the autosave thread).

---

## Рассмотрение

Все замечания аудита 2 проверены на ревизии 7dcd76a и подтверждены; ошибочных нет. Исправления — один коммит
«Audit R1-2» (хеш — в таблице итогов аудита 1 и в итоговом отчёте), для каждого — регрессионная проверка.

| Замечание | Важность | Исходный статус | Исправление | Регрессионная проверка | Итог |
|---|---|---|---|---|---|
| H1 | высокая | подтверждено (существовало с 23ad59c) | запись «Сохранить как» принимается только с именами, которые делает студия (`.<имя>.staging-<8 hex>.dkpas`, `.backup-…`), не ссылкой, для этого проекта; иначе — отказ «ничего не изменено» | `dkpas_tests/test_r1_audit2.py` (9 вариантов: «.», «», «..», соседний проект, файл, чужая рабочая папка, backup на соседний проект, dest; рабочая папка-ссылка; настоящая прерванная запись восстанавливается); цель фаззинга `marker` | исправлено |
| M1 | средняя (регрессия) | подтверждено | одна проверка для записи и чтения: `execute_edit` применяет правку, только если `validate_session` (ссылки, уникальность, типы, диапазоны) её принимает, иначе — откат и отказ `invalid` (стек повтора сохраняется); заметки о дублях проверяются; запись слота заменяет клип, поставленный в ячейку во время записи, а установка клипа в пишущуюся ячейку отклоняется | `test_r1_audit2.py` (перемещение за 2^40 тиков, follow_after, 6 испорченных заметок); цели фаззинга `commands` (последовательности команд → сохранение → открытие) и `note` | исправлено |
| M2 | средняя (регрессия) | подтверждено | повреждённое или чужое автосохранение откладывается (`autosave/damaged-…`, `foreign-…`, последние 5), панель показывает, где оно | `test_r1_audit2.py` (7 открытий, ограничение 5), `test_r1_audit_data.py` | исправлено |
| M3 | средняя | подтверждено | заметка дубля снимается только сохранением проекта; отказ от автосохранения или «решить позже» снова предлагают дубли, которые оно держало; закрытие вопроса в панели — «решить позже» (автосохранение откладывается, не удаляется) | `test_r1_audit2.py` (отказ и «позже»: дубль предложен снова, восстановлен, сохранён) | исправлено |
| M4 | средняя/низкая | подтверждено | записи автосохранения последовательны (снимок и файл под одной блокировкой); при остановке поток автосохранения останавливается первым; служебные поля обновляются только для текущего проекта | `test_r1_audit2.py` (медленная старая запись не побеждает новую) | исправлено |
| L1 | низкая/средняя | подтверждено | модуль завершает работу (запись, автосохранение) до ответа на `dkp.shutdown`, DKP OS ждёт до 120 с; правки пишутся в автосохранение до хеширования длинного дубля | `tests/test_audit2_dkp.py` (порядок, отказ завершения, тайм-аут) | исправлено |
| L2 | низкая | подтверждено | методика 3: типизированный отказ, за которым скрыт дефект (MemoryError, RecursionError, отказ движка из-за недопустимых значений; в экспорте также TypeError/AttributeError/KeyError/IndexError/ValueError), — находка; сторож зависаний (60 с) и тайм-аут надзорного процесса; новые цели `marker`, `note`, `registry`, `commands`. Новая цель `registry` сразу нашла дефект (повреждённый `plugins.json` ронял все команды плагинов) — исправлен; 30-минутный прогон нашёл, что компилятор брал число кадров из записи ресурса, — берёт из декодированного звука | `test_r1_fuzz_smoke.py` (отрицательные контроли: отказ со скрытым дефектом, сторож; новые цели; повтор найденных входов) | исправлено |
| L3 | низкая (регрессия) | подтверждено | недопустимые символы имени копии импорта заменяются | `tests/test_audit2_dkp.py` | исправлено |
| L4 | низкая | подтверждено | ссылка вместо папки `audio` убирается (цель не затрагивается), уборка по ссылке не идёт; брокер создаёт кольцо только новым файлом и без перехода по ссылке (POSIX: каталог открыт с O_NOFOLLOW, файл — openat O_CREAT\|O_EXCL\|O_NOFOLLOW; Windows: CREATE_NEW) | `tests/test_audit2_dkp.py` (папка-ссылка; брокер не пишет в существующий файл) | исправлено |
| L5 | низкая | подтверждено | метка `module_code` — только для ошибки из ответа модуля; тайм-аут и закрытый канал — `dkp_code` | `tests/test_audit2_dkp.py`, `tests/contracts/test_ct_sandbox_service.py` | исправлено |
| L6 | низкая | подтверждено | ФС без блокировок — `LockUnsupported` с понятным сообщением сразу; `LOCK`-ссылка (и точка соединения Windows) отклоняется | `test_r1_audit2.py` | исправлено |
| INFO (кэш хеша плагина, порядок блокировок) | — | принято к сведению | кэш по размеру и времени требует права записи в выданную папку плагинов (вне модели угроз); порядок блокировок недостижим (одна нить команд) — без изменений, отмечено | — | без изменений |

Оговорки по тестам аудита 1 тоже учтены: тесты №2 и №7 больше не пропускаются без нативной сборки (пропуск —
только у тестов с записью); тест №3 дополнен проверкой гонки автосохранения (M4).
