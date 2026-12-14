# Hardware Test Plan (AS-IO)

**Status: NOT_RUN_HARDWARE** — the sandbox has no `/dev/snd`, no USB audio
interface, no MIDI controller. This plan is for the integrator/Claude to run
on real hardware.

## Required hardware

- Built-in sound card (for sanity)
- USB 2-in/2-out interface (e.g., Focusrite Scarlett 2i2)
- 8+ channel interface if available (e.g., MOTU UltraLite)
- MIDI keyboard/controller (USB class-compliant)
- Reference: desktop x64, 6+ cores, 16 GiB RAM, SSD

## Scenarios (native port required)

1. **WASAPI shared/exclusive (Windows), ALSA + PipeWire/JACK (Linux):**
   enumerate devices, supported rates/buffers, input/output routing,
   reconfigure only via stop/restart, persist preferences, graceful device
   loss, permission denied, no device -> null backend.
2. **Loopback RTL (AT-07):** 48k/128, target <= 15 ms roundtrip, report
   measured samples/ms + actual buffers.
3. **30-min record (AT-08):** 2 channels, 86,400,000 frames/channel, no
   missing/duplicated frames, clock drift explained.
4. **Hot unplug/replug, sleep/wake, sample-rate switch, buffer switch,
   device busy, missing drivers.**
5. **MIDI:** USB class-compliant, DIN via interface, virtual ports,
   hot-plug, MIDI learn, MIDI clock send/receive.
6. **B1/B2/B3 benchmarks** on reference hardware (AT-06, AT-28, AT-29).

## What the offline engine provides now

- NullAudioBackend (silence in, discard out) for headless tests.
- SyntheticClockSource (deterministic sine) for AT-08 null/synthetic proxy.
- Telemetry counters (callback duration, xruns, deadline misses) ready to
  feed from the native callback.
- The same project model/DSP a native engine uses.
