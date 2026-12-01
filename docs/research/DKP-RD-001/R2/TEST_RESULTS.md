# Prototype E v3 — Automated Test Results (DKP-RD-001-R2)

**Environment: Debian 13 sandbox · Python 3.12.16 · ffmpeg 7.1.5 ·
Pillow 11.3.0 · OpenCV 4.13.0 (headless) · pytest 9.2 · Linux
(x86_64, POSIX process groups). Windows NOT tested (see limitations).**

Run: `python3 -m pytest test_prototype_e_v3.py -v`
Reproduction instructions: REPRODUCE.md.

**Result: 72 passed, 0 failed, 0 skipped (3 consecutive runs, ~24 s each:
24.11 / 23.64 / 23.65 s).** All destructive experiments (crash, hang,
flood, cancel, kill) run inside pytest tmp_path only.

## Fixes proven by the tests (bug id -> test)

| Bug id | Test(s) | What is proven |
|---|---|---|
| RD-R1-001 | TestNoClobberPublish (7 tests) | concurrent file created from progress callback is NOT overwritten (state=error, "collision", user file intact); symlink targets protected (link not followed, victim intact); hardlink publish shares inode, staged name removed; source file never modified; two parallel jobs on the SAME output path: exactly one ok, no overwrite, both temps cleaned; multi-output collision rolls back earlier outputs; per-job staged names unique (no cross-job temp deletion) |
| RD-R1-002 | TestDeepImmutability (5 tests) | nested dict mutation blocked (TypeError); nested list mutation blocked (tuple); original caller dict mutated after construction does NOT affect spec; mutation attempts after submit fail; to_json round-trips frozen structures |
| RD-R1-003 | TestOpenCVAdapter (4 tests) | OpenCV grayscale end-to-end ok (imencode-based save, output loadable by cv2); blur+resize pipeline ok with exact output dimensions; bad input -> error "could not read", no output; concurrent creation during OpenCV job -> collision, not overwrite |
| RD-R1-004 | TestResizeSchema (11 tests) | resize success for BOTH pillow and opencv adapters (exact 32x16 result); missing size rejected; invalid sizes rejected ([0,10], [10,-3], [10], "32x16", [10.5,3], [4,2,1]); unknown raster step rejected |
| §2 deterministic cancel | TestDeterministicCancel (5 tests) | gate-worker sync: cancel mid-job (provably mid-job via gate event) -> cancelled, nothing published; cancel BEFORE publish (worker holding result at gate) -> cancelled, nothing published; NO retroactive cancel (finished job stays ok; if a fast job published before a preset cancel, state is ok, never flipped); silent process cancel; real-ffmpeg cancel deterministic via first progress event as sync point, partial MP4 never published |
| A01/A02 | TestKillTree (2 tests) | POSIX: group kill reaches spawned grandchild (pgrep finds no survivor); kill_tree on exited process is a no-op. Windows branch exists but UNVERIFIED (documented limitation) |
| A03 | TestBoundedCapture | 300k stderr lines: no deadlock, counters exact (>=300k), tail <= 300 KB, truncated flag set, RSS growth < 60 MB |
| A04 | TestCallbackGuard (2 tests) | progress callback raising on every call: job still ok for in-process AND process engines; errors recorded in record.callback_errors |
| A05 | TestPolicyValidation (9 tests) | timeout_s<=0, negative, non-num; heartbeat_s 0 and 1.0; cancel_grace_s -1; stall_timeout_s 0; unknown policy key — all rejected at submit; good policy accepted |
| A06 | TestStallWatchdog (2 tests) | stall op (output then silence) killed -> state "stalled" with explanation; watchdog OFF by default (silent gate job completes ok) |
| A07 | TestRiskyIsolation (3 tests) | isolate_risky=True refuses in-process OpenCV with explicit Phase-3 message; safe engine unaffected; default production registry has NO test operations (gate/crash/hang/ok/stall/stderr_flood all rejected) |
| A08 | TestDeterministicCancel.test_cancel_before_publish_still_wins_race + test_no_retroactive_cancel_after_success | cancel before publish -> cancelled/no publish; publish completed -> stays ok |
| A09 | TestNoClobberPublish.test_multi_output_rollback_on_collision | 2nd output collision -> 1st output link rolled back, nothing published |
| A12 | TestContracts (3 tests) | wrong input arity, wrong output arity, probe without input — all rejected |
| R1 regression | TestR1Regression (19 tests) | all 18 R1 scenarios + full transcode with monotonic progress still pass on v3 |

## Development-time bugs caught by these tests (honesty section)

1. `os.link` does not consume the staged file (unlike the R1 `os.replace`)
   — the first version left `.dkp-tmp` files behind after successful
   publication; caught by test_parallel_jobs_same_output_path; fixed by
   unlinking staged names after the links exist.
2. Test operations were initially absent from any schema, so gate/crash
   jobs were rejected — led to the registry-owned schema tables (A11 done
   properly instead of a global hack).
3. The R1-era assumption "staged file exists while the job runs" was
   wrong (the worker creates it only when writing the result) — the
   temp-uniqueness test now asserts on the recorded staged names.
4. Two tests passed `policy=` to submit() instead of JobSpec — strict
   signatures caught it immediately.

None of these remain: final state 72/72.

## Deterministic cancellation design (review §2)

The R1 failure (`test_ffmpeg_cancel_discards_partial` with time.sleep on
faster hardware) is eliminated structurally, not by tuning sleeps:
- the TEST worker's `gate` op emits a `DKP-EVENT gate` and blocks on a
  file; the test waits for that event (up to 15 s) BEFORE cancelling —
  cancel provably arrives mid-job regardless of hardware speed;
- the real-ffmpeg cancel test uses ffmpeg's first `progress` event as
  the sync point (encode provably started), then cancels;
- retro-cancel semantics are pinned by test: a completed job never
  becomes cancelled; a cancel that arrives before publish discards the
  staged output and reports cancelled.

## Environment limitations (explicit, per review §6)

- POSIX only in this sandbox: process-group kill, hard-link publication,
  symlink semantics are verified on Linux; the Windows code paths
  (proc.terminate/kill instead of killpg; os.link on NTFS with a
  documented fallback) are UNVERIFIED — Windows compatibility is NOT
  claimed. Run this suite on Windows before any production claim.
- The stderr-flood memory bound (< 60 MB growth) is a coarse RSS check,
  adequate for the 300k-line scenario, not a benchmark.
- `resource.getrusage` is POSIX-only; the test skips trivially would be
  needed on Windows (not exercised here).
- Crash isolation for in-process engines is enforced as REFUSAL
  (isolate_risky policy), not as a worker pool: a real worker pool for
  risky engines is Phase 3 scope (A07 as documented).
