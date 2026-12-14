# Test Report

**137 tests, 0 failures** (pytest, 26 s).

JUnit XML: `evidence/test_report.junit.xml`.

## Coverage by module

| Module | Tests | Oracles |
|---|---|---|
| dsp (oscillators/ADSR/filter/FX) | ~20 | FFT peak freq, amplitude, impulse position, magnitude response |
| midi (SMF/scheduler) | ~12 | exact tick roundtrip, sample-accurate conversion, parser bounds |
| formats (audio/bundle) | ~12 | float/24-bit/FLAC roundtrip, traversal/bomb guard, journal |
| engine (mix/PDC/determinism) | ~8 | mix RMS, impulse alignment, reopen abs diff |
| mastering (LUFS/TP/dither) | ~8 | 0 dBFS LUFS, stereo vs mono, true peak >= sample peak |
| restoration (STFT/de-hum/etc) | ~7 | bypass RMS, hum attenuation, click reduction, SNR |
| mixer (routing/pan/solo) | ~5 | cycle rejection, pan law, solo logic |
| recording (ring/source) | ~4 | push/drain, overflow, partial take |
| automation (curves) | ~4 | sample-accurate ramp/step, precedence |
| plugins (scanner/isolation/test) | ~7 | descriptor scan, isolation refusal, gain/delay/state |
| host (17 contracts + ACE) | ~12 | dup/prefix/PCM/grant/revoke/shell/sandbox/traversal |
| security (malformed/traversal/NaN) | ~8 | parser bounds, magic detect, NaN reject, secret scan |
| cli | ~6 | version/doctor/new/validate/render/analyze exit codes |

## Fuzzing

The MIDI parser (`midi/smf.py`) is built to be fuzzed: bounded VLQ, event
counts, text length, track size. `tests/test_security.py::TestParserMalformed`
covers truncated/bad-magic/huge-track/running-status cases. A ≥30-min
libFuzzer/AFL harness is a Claude P1 task for the native port; the Python
parser surface is covered by the malformed-input corpus.

## Sanitizers

ASan/UBSan/TSan apply to the native C++ port (BLOCKED). The Python code is
covered by `np.isfinite` assertions and `RTCounter` instrumentation.
