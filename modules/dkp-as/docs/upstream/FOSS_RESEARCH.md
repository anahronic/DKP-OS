# FOSS Research (§2.2 candidates)

Per §2.2, the coordinator pre-checked official license pages on 2026-12-08.
The executor re-verifies versions and transitives at build time.

## Selected for v0.1.0 (offline Python engine)

| Candidate | Selected? | Why |
|---|---|---|
| Tracktion Engine | NOT selected (BLOCKED) | Requires C++/cmake/JUCE build; sandbox lacks toolchain. ADR-001 records the deferral; the offline engine mirrors the same project/DSP model. |
| JUCE | NOT selected (BLOCKED) | Same as above. |
| libsndfile (via soundfile) | YES | LGPL-2.1, dynamic, user-replaceable; covers WAV/AIFF/FLAC/OGG/MP3/RF64. |
| numpy / scipy | YES | BSD-3-Clause; DSP primitives. |
| Own SMF parser | YES (instead of mido) | Fully owned, bounded, fuzzable surface (AS-SEC). |
| Own BS.1770 LUFS | YES (instead of libebur128) | Fully owned, testable against oracles. |
| Signalsmith Stretch / Rubber Band | NOT selected | P1 time-stretch; offline engine uses linear resampling for now. |
| FluidSynth / sfizz | NOT selected | P1 SF2/SFZ; deferred to native port. |
| RNNoise / DeepFilterNet | NOT selected | Speech denoise P2; own spectral denoise covers P0. |
| VST3 SDK / CLAP / LV2 | NOT selected (host = native) | Host SDKs require C++ build; scanner framework + isolation policy provided. |

## Reasoning

The sandbox cannot build C++ (no cmake/ninja) or access audio devices. The
honest choice is a Python offline engine that delivers real, verified audio
for every P0 that is offline in nature, with the native RT path deferred.
This maximizes working product without faking native capabilities.
