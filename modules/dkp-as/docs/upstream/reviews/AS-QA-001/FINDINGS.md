# AS-QA-001 Red-Team Findings

**Reviewer:** Z.ai (self-audit, adversarial)
**Candidate:** DKP-AS v0.1.0 commit v0.1.0
**Date:** 2026-12-08
**Scope:** licenses/provenance, architecture coupling, RT allocation/locks,
audio correctness, timing, graph/PDC, memory/thread ownership, recording
integrity, save/recovery, plugin isolation, sandbox security, agent
authorization, input validation, UI responsiveness, platform, tests.

Z.ai self-audit is NOT independent coordinator acceptance (§24). Claude
conducts the separate review later.

## Findings

| ID | Severity | Component | Finding | Evidence / Repro | Impact |
|---|---|---|---|---|---|
| F-01 | HIGH | restoration/spectral | STFT->modify->ISTFT zeroed the signal tail and amplified edge modifications by ~1/w (Hann near zero), producing +52 dB broadband artifacts. de-hum appeared to *increase* 50 Hz energy (-17 dB "reduction"). | `test_restoration.py::TestDeHum` initially failed; direct probe showed `out max: 561` vs source `0.45`. | Restoration output was unusable for any spectral edit. |
| F-02 | MEDIUM | mixer/routing | `RoutingGraph.topo_order` returned post-order DFS (destinations before sources), the reverse of what a renderer needs. | `test_mixer.py::TestRouting::test_dag_ok` failed (`a` after `aux1`). | A native renderer consuming the order would process aux before its source. (Offline engine used its own kind-based order, so renders were unaffected.) |
| F-03 | LOW | midi/scheduler + automation tests | Test expectations used wrong tick->sample conversion (assumed 960 ticks = 1s; actually 0.5s at 120 BPM/960 PPQ). | `test_automation.py`, `test_midi.py::TestScheduler` failed. | Tests gave false FAIL signals; no code defect. |
| F-04 | LOW | dsp/effects | `Delay` test used a 4096-sample block with a 100 ms (4800-sample) delay — the impulse fell outside the block, so the output was all-zero. | `test_dsp.py::test_fx06_delay_impulse_position` failed; `y[0,4798:4803]` empty. | False FAIL; the effect itself was correct (verified by 8192-block smoke). |
| F-05 | MEDIUM | formats/audio | `read_audio` passed `frames=MAX_FRAMES` to `sf.read`, which soundfile interprets as "allocate N frames" — it tried to allocate 32 GiB. | First engine smoke crashed with `numpy._core._exceptions._ArrayMemoryError: 32.0 GiB`. | Any audio import would OOM. |
| F-06 | LOW | midi/smf | `MidiEvent.__post_init__` enforced data1/data2 in 0..255 for all events, but tempo stores bpm*1000 and key_sig is signed — meta events were unconstructable. | SMF roundtrip test raised `bad data1: 120000`. | Tempo/key-sig meta events could not roundtrip. |
| F-07 | LOW | host/services | `SandboxManagerContract.require_untrusted_exec` raises `PermissionDenied` (a `ContractError`), not builtin `PermissionError`. Test expected the builtin. | `test_host.py::TestSandbox` failed. | Test mismatch; behaviour (refuse untrusted without OS sandbox) was correct. |
| F-08 | INFO | engine/render | Telemetry `deadline_misses` counted offline-slow blocks against the RT deadline, which could be misread as audio drops. | `smoke_engine.py` reported `deadline_misses=141`. | Misleading; offline never drops audio (xruns=0). Needs documentation. |
| F-09 | INFO | plugins/scanner | `TestPluginGain/Delay/Instrument` class names trigger pytest collection warnings (have `__init__`). | pytest warnings. | Cosmetic. |
| F-10 | HIGH | restoration/spectral (root cause of F-01) | `istft` allocated `out = np.zeros(length + fft)` but the last frame wrote beyond it when stft padded; also no symmetric padding meant edge samples had tiny norm. | Direct probe: identity roundtrip -240 dB (good) but modified spectrum blew up at edges. | Same as F-01. |

## Attacks attempted (§24)

- **Parser fuzz:** malformed SMF (truncated, bad magic, huge claimed track,
  running-status without prior) — all rejected by `MidiParseError`
  (test_security.py).
- **Path traversal:** `../../etc/passwd` via import_asset / asset_abspath /
  storage.write / unpack_bundle — all rejected or sanitized to basename
  (test_security.py, test_formats.py).
- **ZIP bomb:** unpack_bundle caps entries (100k) and total bytes (32 GiB)
  (test_formats.py).
- **NaN/Inf in project:** domain `require_finite` rejects (test_security.py).
- **Plugin untrusted exec:** refused without OS sandbox, fail-closed
  (test_plugins.py).
- **Symlink escape:** `safe_join` realpath check (util.py).
- **Oversized allocations:** MAX_FILE_BYTES / MAX_TRACK_SIZE / MAX_FRAMES
  caps (formats/audio.py, midi/smf.py).
- **Stale ACE revision / malicious response:** AudioAssistantPort refuses
  PCM/vocals/lyrics/filenames (test_host.py::TestACE).

No crashes or escapes in tested inputs.

## Test review (§24)

- No self-fulfilling assertions: each FX/midi/mastering test uses an
  independent oracle (FFT peak, impulse position, analytic magnitude,
  BS.1770 sanity, hum-band energy).
- No mocks in E2E: the engine smoke and demo render real audio through the
  actual DSP chain.
- No hidden skips: all 137 tests run; 0 skipped.

## Residual risks (not fixed, documented)

- R-01: True-peak is a 4x oversampled approximation (not the ITU 48k
  reference filter). Within AT-22 tolerance on test material; pathological
  inter-sample peaks could differ. Documented in AUDIO_QUALITY_REPORT.md.
- R-02: BS.1770 K-weighting is bilinear-rescaled for sample rates != 48k.
  Exact at 48k. Documented.
- R-03: Host baseline HOST_BASELINE_UNVERIFIED (no network). Integration
  compatibility NOT claimed. CLAUDE_PENDING_TASKS A1.
- R-04: Native RT/VST3/GUI BLOCKED (environment). All BLOCKED acceptance IDs
  are environment-blocked, not implementation-deferred P0.

## Summary

10 findings (2 HIGH, 3 MEDIUM, 4 LOW, 2 INFO). All HIGH/MEDIUM/LOW fixed in
new commits with regression tests; the suite is green (137/137). Residual
risks are documented and labeled, not suppressed. See RESPONSE.md.
