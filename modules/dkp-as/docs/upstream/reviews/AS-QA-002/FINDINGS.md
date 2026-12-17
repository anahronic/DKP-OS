# AS-QA-002 Red-Team Findings (v0.2.0)

**Reviewer:** Z.ai (self-audit, adversarial)  •  **Candidate:** v0.2.0
**Date:** 2026-12-08  •  **Prior:** AS-QA-001 (v0.1.0) — all fixed and carried forward.

Z.ai self-audit is NOT independent coordinator acceptance (§24).

## Findings

| ID | Severity | Component | Finding | Evidence | Status |
|---|---|---|---|---|---|
| F-01 | HIGH | native/engine | C ABI output was planar but contract/tests expected interleaved → 2× amplitude + sign flips. | NATIVE-02 max_err 1.4 before fix. | FIXED (FIX-13); 5.94e-08 after. |
| F-02 | HIGH | native/graph | Oscillator rendered only `min(n,1024)` samples (stack limit) → silence after 1024. | measure_osc showed out=0 at i=3616. | FIXED (FIX-14). |
| F-03 | HIGH | native/engine | `clip_audio` raw pointer dangled when `clip_buffers` reallocated → segfault in PDC test. | test_pdc SEGFAULT. | FIXED (FIX-15); GraphNode owns clip_buf. |
| F-04 | MEDIUM | native/cmake | ctest built with NDEBUG (Release) → asserts disabled, tests "passed" without checking. | ctest PASS but make tests FAIL on real assertion. | FIXED (FIX-16); make tests (no NDEBUG) added as gate. |
| F-05 | MEDIUM | engine/render | Pan law only applied when `pan != 0`, so center pan = unity (not -3 dB). | FIX-08 test: center gave 0.5 not 0.3536. | FIXED; pan always applied (constant-power). |
| F-06 | MEDIUM | engine/render | `_build_edges` only added edges from `track.sends`, not direct `session.routes` → routing cycles in routes not detected. | test_cycle_rejected DID NOT RAISE. | FIXED; direct route edges added. |
| F-07 | LOW | engine/render | Master mute not honored (master bus summed regardless). | test_master_mute failed. | FIXED; master mute zeros output. |
| F-08 | LOW | acceptance | AT-08 capture loop pushed faster than realtime → ring overflow → false FAIL. | overflow_count > 0. | FIXED; realtime-paced capture. |
| F-09 | INFO | native/graph | `process_block` uses a `std::vector<ScheduledMidi> ev_out` per block (small heap alloc). | code review. | Documented; hard-RT port would use a preallocated ring. Not a v0.2.0 blocker (offline + native test path). |
| F-10 | INFO | native/devices | `null_backend.cpp` `dkpas_null_backend_run` is a stub that drives process() but doesn't read engine internals for sample_rate/block_size. | code review. | Documented; the native rt_counter_test drives 100k blocks directly. |

## Attacks attempted

- **Native PDC fuzz:** impulses at delays 1/127/128/129/1024 with branching — all align ±1 sample (test_pdc).
- **Native RT injection:** deliberate `dkpas_rt_alloc` in strict mode → `violation_detected=true` (test_rt_counter).
- **Plugin worker crash:** kill worker mid-play → bypass (silence) + restart < 5s (test_stage_e).
- **Live grid double-playback:** launch scene 1 while scene 0 plays → only one clip per track (test_stage_e).
- **Malformed MIDI/traversal/NaN:** all rejected (test_security, carried from v0.1.0).
- **Schema migration:** v1 project → v2 migration adds timebase/scenes correctly (test_stage_e).

No crashes or escapes in tested inputs.

## Residual risks (documented, not suppressed)

- R-01: VST3/CLAP/LV2 hosting BLOCKED (SDK not built). Native test plugins + worker protocol exercise the lifecycle. PLG-01 = BLOCKED.
- R-02: 30-min/60-min physical soak BLOCKED (no audio device / reference hardware). AT-06/AT-28/NATIVE-04 = BLOCKED.
- R-03: Official EBU R128 reference vectors NOT run (no network to tech.ebu.ch). AT-22 = sanity oracle only.
- R-04: Host baseline HOST_BASELINE_UNVERIFIED (no host repo clone).
- R-05: native/graph `ev_out` per-block alloc (F-09) — acceptable for offline/test; hard-RT port needs preallocated ring.

## Summary

10 findings (3 HIGH, 3 MEDIUM, 2 LOW, 2 INFO). All HIGH/MEDIUM/LOW fixed with
regression tests. Suite: 208 Python + 6 native ctest + 6 make tests = green.
Acceptance: 36 PASS / 0 FAIL. See RESPONSE.md.
