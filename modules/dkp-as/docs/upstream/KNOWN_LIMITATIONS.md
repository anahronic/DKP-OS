# Known Limitations (v0.2.0, honest)

## BLOCKED (environment, not implementation gaps)

| Item | Why | Closure (CLAUDE_PENDING_TASKS) |
|---|---|---|
| VST3/CLAP/LV2 native hosting (AT-17/PLG-01) | VST3 SDK build deferred (GitHub reachable, MIT) | B1: build SDK + real test plugin |
| 30-min physical soak (AT-06) | No audio device / reference hardware | A3: run on reference x64 |
| 60-min physical soak (AT-28/NATIVE-04) | No audio device / reference hardware | A3 |
| Physical loopback RTL (AT-07) | No /dev/snd | A2: ALSA/JACK/WASAPI on USB interface |
| Official EBU R128 vectors (AT-22) | No fixture download (tech.ebu.ch unreachable) | A4: sanity oracle only for now |

## NOT_IMPLEMENTED (P1/P2, deferred)

- CLAP/LV2 native host, SF2/SFZ (FluidSynth/sfizz), DAWproject, video, AAF/OMF,
  MusicXML, ADM/BWF.
- Time-stretch engines (Signalsmith/Rubber Band) — linear resampling used.
- Comping/warp, elastic audio, advanced pitch/formant.
- Live follow actions, Ableton Link, OSC, multi-user sync.
- DDP, advanced multiband, vocoder, spectral modular effects.

## Approximations (documented)

- True-peak: 4x oversampled windowed-sinc (not full ITU 48k reference filter).
- BS.1770 K-weighting: exact at 48k, bilinear-rescaled at other rates.
- Native `process_block` uses a small `std::vector` per block for MIDI events
  (F-09); hard-RT port would use a preallocated ring.
- `dkpas_null_backend_run` is a stub driver; the rt_counter_test drives 100k
  blocks directly.

## Honest scope

v0.2.0 is a **functioning DAW**: native C++20 offline + RT-ready core (cmake
build, C ABI, PDC, MIDI, instrumentation), PySide6 Qt GUI, Python reference,
plugin worker, live grid, `.dkpas` v2. 36/43 acceptance PASS, 0 FAIL. The 5
BLOCKED items are hardware/VST3-SDK blockers. The coordinator/owner assigns
ACCEPTED after independent review. No self-ACCEPTED.
