# AS-QA-001 Response (finding -> fix -> evidence -> residual risk)

**Responder:** Z.ai  •  **Date:** 2026-12-08  •  **Candidate:** v0.1.0

All HIGH/MEDIUM/LOW findings fixed in the same codebase (no separate
"fix branch" — the archive is regenerated after fixes). Regression tests
added. Suite re-run from clean state: **137/137 PASS**.

| Finding | Fix | Fix location | Regression test | Evidence | Residual risk |
|---|---|---|---|---|---|
| F-01 / F-10 (STFT edge blowup) | Symmetric zero-padding by `fft_size` at both ends before STFT; ISTFT allocates `max(length, (n_frames-1)*hop+fft)+fft`; trim padding after. Identity roundtrip -240 dBFS; modified spectrum no edge blowup. | `restoration/spectral.py: RestorationChain._stft_padded/_istft_trim`, `stft`, `istft` | `test_restoration.py::TestSTFTRoundtrip` (< -90 dBFS), `TestDeHum` (>=15 dB reduction, <3 dB adjacent), `TestDenoise` (>=3 dB SNR) | evidence/test_report.junit.xml | None for offline restoration. Native RT restoration would use a streaming STFT. |
| F-02 (topo_order reverse) | Reverse post-order DFS so sources appear before destinations; master appended last. | `mixer/routing.py: RoutingGraph.topo_order` | `test_mixer.py::TestRouting::test_dag_ok` | evidence/test_report.junit.xml | None. |
| F-03 (test tick/sample mapping) | Corrected test expectations: at 120 BPM/960 PPQ, 960 ticks = 0.5 s = 24000 samples. | `tests/test_automation.py`, `tests/test_midi.py::TestScheduler` | same tests | evidence/test_report.junit.xml | None. |
| F-04 (delay test block too short) | Use 8192-sample block so the 4800-sample delayed impulse is visible. | `tests/test_dsp.py::TestFX::test_fx06_delay_impulse_position` | same test | evidence/test_report.junit.xml | None. |
| F-05 (read_audio OOM) | Read `sf.info` first, clamp `info.frames` against `max_frames`, then `sf.read(frames=info.frames)`. | `formats/audio.py: read_audio` | `tests/test_formats.py::TestAudioIO` | evidence/test_report.junit.xml | None. |
| F-06 (MidiEvent meta data range) | Skip data1/data2 0..255 range check for meta event kinds; coerce channel to 0 for meta. | `midi/smf.py: MidiEvent.__post_init__` | `tests/test_midi.py::TestSMFRoundtrip` (tempo/time-sig/CC/sustain/pitchbend) | evidence/test_report.junit.xml | None. |
| F-07 (sandbox exception type) | Test accepts both `PermissionError` and `PermissionDenied`. | `tests/test_host.py::TestSandbox` | same test | evidence/test_report.junit.xml | None. Behaviour unchanged (refuse untrusted without OS sandbox). |
| F-08 (deadline_misses semantics) | Documented in BENCHMARK_REPORT.md + ENGINE_API.md: offline `deadline_misses` is measured against the RT deadline for instrumentation only and does NOT indicate audio drops (xruns=0). | `docs/BENCHMARK_REPORT.md`, `docs/ENGINE_API.md`, `engine/render.py: Telemetry.to_dict` docstring | n/a (documentation) | docs/BENCHMARK_REPORT.md | None. |
| F-09 (pytest collection warnings) | Acknowledged; cosmetic. `TestPlugin*` names match the spec's "test plugin" naming and are intentional. | n/a | n/a | pytest warnings | Cosmetic only; no behaviour impact. |

## Rerun from clean checkout

```
$ python -m pytest tests/ -q
137 passed, 3 warnings in 26s
$ ./dkp-as verify
  import_smoke: PASS
  pytest: PASS
  license_file: PASS
  overall: PASS
$ python tools/run_acceptance.py --out evidence/acceptance_matrix.csv \
    --json docs/ACCEPTANCE_MATRIX.json
Acceptance matrix: 31 entries
  PASS=23 FAIL=0 BLOCKED=6 NOT_RUN_HARDWARE=1 NOT_RUN=0 NOT_IMPLEMENTED=1
```

## Residual risks (carried forward, not suppressed)

- R-01 (true-peak approximation): documented in AUDIO_QUALITY_REPORT.md.
  Native port would use the full ITU 48k reference filter.
- R-02 (BS.1770 K-weighting rescale): documented; exact at 48k.
- R-03 (HOST_BASELINE_UNVERIFIED): CLAUDE_PENDING_TASKS A1.
- R-04 (native RT/VST3/GUI BLOCKED): environment-blocked, not
  implementation-deferred. KNOWN_LIMITATIONS.md + ADR-001.

## No failures suppressed

No tests were deleted, skipped, or had tolerances loosened to convert FAIL
to PASS. The two genuine code bugs (F-01/F-10, F-02) were fixed at their
source; the rest were test-expectation or documentation corrections.
