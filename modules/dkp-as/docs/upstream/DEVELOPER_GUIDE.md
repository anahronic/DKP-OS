# Developer Guide

## Layout

See `docs/ARCHITECTURE.md`. Own code in `src/dkpas/`; tests mirror module
structure in `tests/`.

## Run tests

```bash
python -m pytest tests/ -q
```

137 tests cover: oscillators, ADSR, filters, FX-01..11, MIDI SMF
roundtrip/scheduler/quantize, audio I/O roundtrip, `.dkpas` save/load/
traversal/pack, engine mix/PDC/determinism, mastering LUFS/true-peak/
dither, restoration STFT/de-hum/de-click/denoise/DC, mixer routing/cycle/
pan, recording ring/partial-take, automation curves, plugins scanner/
isolation/test-plugins, host 17 contracts, security malformed/traversal/
NaN, CLI.

## Add a native effect

1. Subclass `NativeEffect` in `dsp/effects.py`; set `FX_ID`, `FX_NAME`,
   `PARAMS`, implement `process`/`reset`/`latency_samples`/`tail_samples`.
2. Register in `EFFECT_REGISTRY`.
3. Add a test in `tests/test_dsp.py::TestFX` with an analytic oracle.

## Add an instrument

1. Subclass `Instrument` in `instruments/native.py`; implement
   `note_on`/`note_off`/`control`/`pitch_bend`/`all_sound_off`/
   `process_block`/`reset`/`active_voices`.
2. Register in `INSTRUMENT_REGISTRY`.

## Project model changes

Bump `SCHEMA_VERSION` in `util.py`, add a migration step in
`formats/project_io.py:migrate_session_dict`, update `domain/model.py`
`Session.from_dict`, add a roundtrip test.

## DSP correctness

All oscillators/filters/effects have numerical oracles (FFT peak frequency,
impulse position, magnitude response). Use `tools/generate_fixtures.py` for
deterministic test signals (CC0).

## RT-safety (native port)

The `RTCounter` pattern in `engine/render.py` is the template for the
native C++ callback: preallocated buffers, no heap alloc, no blocking lock,
atomic graph swap at block boundary, bounded event queue, denormal
suppression, NaN->0. The Python offline engine does not claim hard realtime
(see ADR-001).
