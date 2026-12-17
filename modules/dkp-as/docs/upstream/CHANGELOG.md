# CHANGELOG — DKP-AS

## v0.7.0 (2026-12-10) — Mentored integration: one controller, connected product functions

Coordinator decision on v0.6.0: CHANGES_REQUIRED. The coordinator acted as technical
mentor (DEV-007): root-cause + architectural route for each defect, not just a list.
The recurring failure mode ("component C++ test PASS, Qt button still drives the old
path") is closed by a single application controller that GUI, CLI and host all call.

### Fixed (AS7-01..18, RED reproduced on baseline before GREEN)
- **AS7-01 clean build**: `device_backend.cpp` had no `<cmath>` and used the
  non-standard `M_PI`; a clean SDK-free archive required a forced `-include cmath`.
  Fixed with `#include <cmath>` + `#include <numbers>` and `std::numbers::pi_v<double>`.
  SDK-free (Release+Debug) and SDK-enabled builds all pass with NO forced flags; 17/17
  ctest each. Coordinator `as7-build.log` reproduced the RED.
- **AS7-10 capture I/O**: `capture_writer`/`write_wav_header`/`finalize_wav`/`stop_capture`
  ignored every fwrite/fflush/fseek/fclose return; a truncated WAV (RLIMIT_FSIZE) was
  reported as success and the old file overwritten. Now every I/O return is checked,
  the writer is unbuffered (`setvbuf _IONBF`) so short writes are caught immediately,
  `io_error` is latched, `captured` counts only fully-written samples, and `stop_capture`
  returns `DKPAS_ERR_DEVICE` WITHOUT renaming — the recoverable .tmp is kept, the old
  file unchanged. Coordinator `probe_capture_io` GREEN: `stop_rc=-4 captured=1350`.
- **AS7-02 one controller**: `src/dkpas/application/studio_controller.py` —
  `StudioController` owns Session+UndoStack+NativeEngine+DeviceConfig; GUI/CLI/host all
  call it. Offline export compiles a throwaway graph from an immutable snapshot
  (`snapshot()` deepcopy); the live engine/transport are never mutated by export. Python
  `RenderEngine` stays an independent oracle, never an invisible fallback.
- **AS7-04 unified export**: `make_render_plan` + `clip_frame_span` (honours both
  timebases, explicit end_tick, tail, device tails). GUI `_export`/`render_to`, host
  `as.render` no longer hardcode 4 s / 2 s. Mutation guard: replacing the plan with a
  constant makes the test FAIL.
- **AS7-03 mixer + meters**: gain/pan/mute/solo via `controller.execute_edit`
  (`cmd_set_gain/mute/solo/pan`, undoable); `_on_mute` no longer edits the field
  directly; `_update_meters` calls `poll_meter` (real C++ meters/position).
- **AS7-07 SessionCompiler**: master gain folded into each track gain node (was
  dropped — master track excluded); mute/solo routing suppresses non-contributing
  tracks (zero signal reaches master); `session.input_channels` (absent) →
  `tr.input_channels`.
- **AS7-08 strict lowering**: an enabled unsupported FX raises (was silent `continue`);
  a bypassed (`enabled=False`) FX is honoured.
- **AS7-09 record UI**: `TransportBar.record_clicked` is now wired (was emitted but
  unconnected); `_record` toggles `controller.start/stop_recording` (real C++ capture);
  a successful capture commits Asset+Take+Clip as ONE undoable composite command; an
  I/O failure commits nothing.
- **AS7-06 Save As**: `save_project_as` copies every asset file into the new bundle,
  SHA-verifies each, writes MIDI bytes (piano-roll `_smf_bytes`); the bundle is
  self-contained (loads + renders from any cwd after the source dir is removed);
  SHA mismatch rolls back the partial bundle.
- **AS7-16 host service**: `host_adapter/worker.py` rewritten over `StudioController`:
  `as.project.open` scope-checks + returns session_id/revision; `as.render` renders the
  LOADED project (no 440 Hz demo, no silent fallback); typed errors
  (not_found/permission_denied/invalid_params/state); AI keeps requiring the
  `ai.generate` grant.
- **AS7-06 piano roll**: the last note was duplicated (prepended AND in
  `piano.notes`); now a single de-duplicated source of truth; new clip+asset created
  via one undoable composite command.

### Honest gaps (NOT faked as PASS)
- AS7-13/14/15: VST3 graph-node lowering + reusable PluginInstance API + broker/worker
  + CLAP host NOT_IMPLEMENTED (standalone VST3 host+gain remain).
- AS7-17: live scenes / quantized launch NOT wired to the controller transport.
- AS7-08: missing take/asset still `continue` (clips/MIDI strict lowering partial).
- AS7-09: reopen+playback of a recorded take not asserted end-to-end.
- AS7-12/AT-08/AT-28: 30m/60m long runs NOT_RUN (budget); 2-min smoke PASS.
- AS3-15: Windows build NOT_RUN (no runner; CMake MSVC guards + Build.ps1 supplied).
- AS3-17/AS3-12: real DKP-OS SandboxManager isolated run BLOCKED.

### Checkpoints (source-only ZIP+SHA, saved after each GREEN stage)
Gate7A `65d0c8e8` · Gate7BCF `753b65ed` · Gate7E `3db67233` · Gate7I `1cb6ad27`

## v0.6.0 (2026-12-09) — Production audio path, functional completion, real host contract

Coordinator decision on v0.5.0: CHANGES_REQUIRED. Progress acknowledged (13/13 ctest,
oracle free=0). Nine AS6R defect groups found, including host adapter incompatibility
with the real DKP-OS Module Host. This iteration closes the user workflow from project
open to render/record/export + real host contract.

### Fixed (AS6R-01..09, all reproduced + verified)
- **AS6R-01**: set_graph validates sample_rate/channels/layout before ownership transfer;
  mismatch -> DKPAS_ERR_INVALID, graph stays with caller. No OOB write.
- **AS6R-02**: process after Stop -> STATE + silence (no advance/generation change);
  cb_active quiescence barrier; separate dkpas_engine_process_offline for offline render.
- **AS6R-03**: retire saturation backpressure (no owner loss); generation only for applied;
  g_graphs_live counter (live==0 after shutdown).
- **AS6R-04**: MetricRing per-slot sequence stamps (race-free snapshot under TSan).
- **AS6R-05**: device format negotiated from engine; real device ID; correct capture/duplex;
  fake devices A/B; unknown ID rejected.
- **AS6R-06**: native_bridge rc/capacity/single-producer; GUI Play uses C++ device (no Python
  _transport_loop); C++ metering (get_meter).
- **AS6R-07**: worker.py rewritten to REAL dkp-module-rpc/1 (entry->handler; method/result;
  real render file; AI denial).
- **AS6R-08**: ACCEPTANCE_MATRIX.json v3.0 + tools/validate_evidence.py; matrix mutation tests.
- **AS6R-09**: CMake --wrap Linux-only; Build.ps1 + verify.ps1.

### New
- Native graph Input node (input->output routing). Streaming capture path (callback->SPSC
  ring->writer->atomic WAV). tools/run_long_capture + run_long_live. tests/fixtures/module_boot.py
  (unmodified read-only). Gate 6C golden project (>=20s). Live mixer gain/undo + export >10s.

### Tests
- 17/17 native ctest (+as6r_lifecycle, fake_devices, golden_project, streaming_capture).
- host_adapter(7) + host_contract_module_boot(5) + matrix_mutation(10) + live_mixer_export(3).
- ASan/UBSan + TSan on as6r_lifecycle PASS. Coordinator probe_v050: failures 0 (was 6).

### Open (honest)
- Gate 6E plugin worker: PARTIAL. Native graph sidechain/nested/fades/reverse/stretch: NOT_IMPLEMENTED.
- 30/60-min long runs: NOT_RUN (scripts supplied). Windows: NOT_RUN (CMake+Build.ps1 supplied).
- Physical device/soak: NOT_RUN_HARDWARE. DKP-OS SandboxManager run: BLOCKED.

## v0.5.0 — RT-safe graph lifecycle (AS4R-01..08); free=3 -> free=0. Gates A/B/G/H.
## v0.4.0 — Source recovery, native/core restored. 9/9 ctest.
## v0.3.0 — Native C++ core, VST3 plugin, GUI bridge.
## v0.2.0 — Session model, DSP, instruments, effects.
## v0.1.0 — Initial scaffold.
