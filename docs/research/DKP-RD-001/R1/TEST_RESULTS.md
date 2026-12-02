# Prototype E v2 — Automated Test Results

**DKP-RD-001-R1 / 2026-11-30 / environment: Debian 13 sandbox,
Python 3.12.16, ffmpeg 7.1.5, Pillow 11.3, OpenCV 4.13 (headless), pytest.**

Run: `python3 -m pytest test_prototype_e_v2.py -v`

**Result: 21 passed, 0 failed, 0 skipped (verified in 3 consecutive runs;
timing stable at ~9 s per run).**

All destructive experiments (crash, hang, flood, cancel) run inside a
pytest tmp_path directory; nothing outside the test area is touched.

## Coverage vs the coordinator's required scenarios

| # | Required scenario | Test | State asserted | Result |
|---|---|---|---|---|
| 1 | successful job | test_successful_job | ok, output published | PASS |
| 2 | input error | test_input_error | error + message, nothing published | PASS |
| 3 | unsupported operation | test_unsupported_operation | rejected ("unsupported operation") | PASS |
| 4 | unknown parameter | test_unknown_parameter | rejected ("unknown parameter"), no output file created | PASS |
| 5 | missing engine | test_missing_engine (empty registry) | error ("no engine implements") | PASS |
| 6 | stderr flood | test_stderr_flood_no_deadlock | 200k stderr lines, completes < 15 s, no deadlock | PASS |
| 7 | cancel long op | test_cancel_long_operation | **cancelled** (not ok), thread joined, no output, no temp | PASS |
| 8 | cancel no-progress process | test_cancel_silent_process | cancelled on a process emitting zero output | PASS |
| 9 | hung process / timeout | test_timeout_kills_hung_process | timeout, killed promptly (< 8 s vs 1.5 s budget) | PASS |
| 10 | child crash | test_child_process_crash | crashed (native os.abort → SIGABRT in worker subprocess) | PASS |
| 11 | supervisor survives worker crash | test_supervisor_survives_worker_crash | next job ok after crash | PASS |
| 12 | worker restart | test_worker_restart_after_crash | fresh worker succeeds after 2 crashes | PASS |
| 13 | overwrite protection | test_existing_output_protected | rejected ("refusing to overwrite"), file content intact | PASS |
| 14 | temp file cleanup | test_temp_cleanup_on_error + test_temp_cleanup_on_cancel | no *.dkp-tmp remain on error or cancel | PASS |
| 15 | parallel jobs | test_parallel_jobs | 3 concurrent ffmpeg transcodes all ok | PASS |
| 16 | id uniqueness | test_job_id_uniqueness | 20 parallel jobs, all UUIDs distinct (also across history) | PASS |
| 17 | audit log | test_audit_log | states ok/rejected/crashed recorded; JSON round-trips | PASS |
| 18 | (extra) JobSpec immutability | test_jobspec_immutable | frozen dataclass; tuple fields; mutation raises | PASS |
| 19 | (extra) full transcode + progress | test_transcode_full_with_progress | ok; monotonic progress ratios; playable 10 s MP4 | PASS |
| 20 | (extra) real-ffmpeg cancel semantics | test_ffmpeg_cancel_discards_partial | cancelled mid-encode; partial MP4 NOT published; temp discarded | PASS |
| 21 | (extra) — (scenario 18 in list above) | — | — | — |

Note on scenario mapping: the coordinator's list has 18 items; items 14
(temp cleanup) and 16 (ids) map to two and one tests respectively, plus
three extra hardening tests (immutability, progress monotonicity,
real-ffmpeg cancel) — total 21 tests.

## Verbatim final output (3rd run)

```
test_prototype_e_v2.py::test_successful_job PASSED                       [  4%]
test_prototype_e_v2.py::test_input_error PASSED                          [  9%]
test_prototype_e_v2.py::test_unsupported_operation PASSED                [ 14%]
test_prototype_e_v2.py::test_unknown_parameter PASSED                    [ 19%]
test_prototype_e_v2.py::test_missing_engine PASSED                       [ 23%]
test_prototype_e_v2.py::test_stderr_flood_no_deadlock PASSED            [ 28%]
test_prototype_e_v2.py::test_cancel_long_operation PASSED                [ 33%]
test_prototype_e_v2.py::test_cancel_silent_process PASSED                [ 38%]
test_prototype_e_v2.py::test_timeout_kills_hung_process PASSED          [ 42%]
test_prototype_e_v2.py::test_child_process_crash PASSED                  [ 47%]
test_prototype_e_v2.py::test_supervisor_survives_worker_crash PASSED    [ 52%]
test_prototype_e_v2.py::test_worker_restart_after_crash PASSED          [ 57%]
test_prototype_e_v2.py::test_existing_output_protected PASSED           [ 61%]
test_prototype_e_v2.py::test_temp_cleanup_on_error PASSED               [ 66%]
test_prototype_e_v2.py::test_temp_cleanup_on_cancel PASSED              [ 71%]
test_prototype_e_v2.py::test_parallel_jobs PASSED                       [ 76%]
test_prototype_e_v2.py::test_job_id_uniqueness PASSED                   [ 80%]
test_prototype_e_v2.py::test_audit_log PASSED                           [ 85%]
test_prototype_e_v2.py::test_jobspec_immutable PASSED                    [ 90%]
test_prototype_e_v2.py::test_transcode_full_with_progress PASSED        [ 95%]
test_prototype_e_v2.py::test_ffmpeg_cancel_discards_partial PASSED      [100%]

============================== 21 passed in 8.64s ==============================
```

## Fixes found by the tests themselves (evidence the tests bite)

1. `slow_encode` was initially rejected as an unknown operation — schema
   vs test-worker mismatch, fixed by registering test ops in OP_SCHEMAS.
2. Staged-output suffix `.dkp-tmp` broke ffmpeg container autodetection
   ("Unable to choose an output format") — fixed with explicit `-f mp4`
   in the validated command template (now documented in the template
   registry principle).
3. `_total_sec` initially sat in `params` and was rejected by strict
   validation — moved to `policy` where supervisor-level metadata
   belongs. Strict validation is doing its job.
