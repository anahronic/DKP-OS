# IMPLEMENTATION NOTE — Gates 7B–7I (mentored integration)

Date: 2026-12-10. Spec: DKP-AS-DEV-007 §2–§9.

## The causal gap this closes

The coordinator's repeated finding (DEV-007 §0): a C++ component is implemented
and unit-tested, but the Qt button keeps calling the old path, so the component
test is PASS and the product function is FAIL. The fix is architectural: ONE
application controller that GUI, CLI and host all call, so there is no second
path to drift.

## 7B — StudioController (`src/dkpas/application/studio_controller.py`)

- **Existing classes / call graph**: `gui/app.py::_play` built its own
  `NativeEngine` + `compile_session_to_native_graph` and called
  `_open_device("null")`; `host_adapter/worker.py` kept a fake `_state`/
  `_position`; `cli/main.py::cmd_render` used the Python `RenderEngine` with no
  transport. Three state machines, three export paths.
- **Solution**: `StudioController` owns `session` + `stack` (UndoStack) +
  `NativeEngine` (lazy) + `DeviceConfig`. `execute_edit` → UndoStack →
  `_publish_revision` → live graph recompile/swap (no device restart on fader
  moves). `snapshot()` returns an immutable deepcopy + loader; `export()`
  compiles a throwaway graph from the snapshot — the live engine is never
  touched by export (verified: `ctrl._engine is None` after export).
  `status()` returns REAL `poll_meter` telemetry. Python `RenderEngine` stays
  an independent oracle (`use_native=False` is an honest choice, never a hidden
  fallback).
- **RED→GREEN**: `test_as7_integration::TestControllerExport::
  test_export_does_not_mutate_live_engine` asserts the live engine is not
  created by export; `test_host_contract_module_boot` asserts the host now opens
  a real project before render (was `{"accepted": True}`).

## 7C — unified export (`render_plan.py`)

- **Cause**: `_export` and `render_to` hardcoded `int(sr*4)`; `worker._render`
  hardcoded `48000*2`; the CLI used `graph.total_samples(tail)`. Same project,
  three durations.
- **Solution**: `clip_frame_span` honours both timebases (sample = frames;
  beat = tempo-map conversion, not max tick across mixed timebases).
  `make_render_plan` resolves start/end from clips OR explicit `end_tick`, adds
  `ceil(tail*rate)` + device tails, validates end≥start, raises
  `EmptyProjectError` for an empty project. All three callers go through it.
- **RED→GREEN**: `TestRenderPlan::test_mutation_4s_constant_makes_plan_wrong`
  asserts the plan total ≠ a hardcoded 4 s (negative control);
  `test_gui_native_session::test_export_uses_current_revision` asserts frames
  == plan (120000) not 4 s.

## 7D — playback + mixer

- **Cause**: `NativeEngine.start` hardcoded `_open_device("null")` mode=0;
  `_on_mute` wrote `tr.muted` directly; `_update_meters` read stale fields.
- **Solution**: `DeviceConfig` (backend/id/mode/rate/channels/bs);
  `select_device`; `_effective_device` upgrades to DUPLEX when a track is
  record-armed; `_open_device_for` opens the chosen device with its mode (no
  hardcoded null). Mixer gain/pan/mute/solo via `controller.set_*`
  (`cmd_set_gain/mute/solo/pan`, undoable). `_update_meters` → `ctrl.status()`
  → `poll_meter`.
- **RED→GREEN**: `TestMixerEdits` 4× undo restores all four fields;
  `test_play_drives_native_runtime` callbacks=29 frames_out=7424.

## 7E — SessionCompiler

- **Cause**: `compile_session_to_native_graph` excluded the master track (its
  gain was never applied), ignored mute/solo, referenced the absent
  `session.input_channels`, and silently `continue`d on unknown FX.
- **Solution**: master gain folded into each track's gain node (linear master =
  master_gain × mix); `any_solo` + `_suppressed` skip muted/non-soloed tracks
  (zero contribution); unknown enabled FX raises `ValueError`; bypassed
  (`enabled=False`) FX honoured; `tr.input_channels`.
- **RED→GREEN**: `TestSessionCompiler` muted→silent, master −40 dB→~100×
  quieter, unknown FX raises, bypassed FX compiles.

## 7F — record + capture I/O

- **Cause**: `record_clicked` was emitted but unconnected; `record_input`
  generated a sine in Python; `capture_writer`/`stop_capture` ignored every
  I/O return (truncated WAV reported as success).
- **Solution (C++)**: `capture_writer` checks each `fwrite` (==3), latches
  `io_error`, drains the ring after error (producer not blocked), counts only
  fully-written samples; `setvbuf _IONBF` so short writes hit immediately;
  `stop_capture` returns `DKPAS_ERR_DEVICE` on any error, does NOT rename, keeps
  the .tmp, leaves the old file unchanged. **Solution (Python)**:
  `NativeEngine.start_capture_bridge`/`stop_capture_bridge` wrap the C API;
  `record_clicked` → `controller.start/stop_recording`; success commits
  Asset+Take+Clip as ONE undoable composite command.
- **RED→GREEN**: coordinator `probe_capture_io` RED (rc=0, truncated) → GREEN
  (rc=-4, captured=1350, no rename); `TestCapture::test_capture_success_commits_undoable_take`
  (undo removes the recorded asset/take/clip); `test_capture_io_failure_commits_no_asset`.

## 7H — host adapter

- **Cause**: `worker.py` play/stop only flipped `_state`, `_position` never
  advanced, `as.project.open` always returned `{"accepted": True}`, render was
  a 440 Hz demo or silence.
- **Solution**: `ASHandler` wraps `StudioController`; `as.project.open`
  scope-checks (realpath under state_dir) + loads + returns session_id/revision;
  `as.render` renders the LOADED project via `controller.export` (no demo, no
  silent fallback); typed errors; AI keeps requiring `ai.generate`.
- **RED→GREEN**: `test_host_contract_module_boot` (5) PASS, incl. open+render
  from a real project with plan-derived frames.

## 7I — GUI / storage

- **Cause**: `_file_open` used `getOpenFileName` then `isdir`; Save As wrote
  only the Session JSON (no asset copy); piano roll duplicated the last note
  and appended assets outside the UndoStack; `_build_mixer` re-added a layout.
- **Solution**: `save_project_as` copies assets + SHA-verifies + writes MIDI
  bytes (self-contained bundle); `_file_open` accepts a dir or manifest.json;
  `_on_piano_note` de-duplicates + creates clip/asset via one undoable
  composite; `_build_mixer` reuses the layout.
- **RED→GREEN**: `TestSaveAs` survives source removal + cwd change; SHA
  mismatch rolls back.
