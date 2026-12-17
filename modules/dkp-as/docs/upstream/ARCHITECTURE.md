# Architecture

## Topology

```
GUI (HTML viewer / future Qt)  +  CLI (dkp-as)
   -> Application Commands / transactions / undo / permissions
   -> Project model (domain/) + immutable graph compiler (engine/)
   -> Native audio engine: offline render graph (engine/render.py)
      device I/O: NullAudioBackend (AS-IO native port BLOCKED)
   -> Meter snapshots -> GUI/CLI
   -> background IO/cache/render/analyze tasks (storage/, mastering/, restoration/)
   -> plugin broker -> scanner + isolation policy (plugins/)
   -> optional ACE port -> authorized proposals (host/services.py AudioAssistantPort)
```

## Single source of truth

The canonical project state lives in `domain/model.py:Session` and is
serialized to `.dkpas/manifest.json`. The engine's `CompiledGraph` is an
immutable, compiled view built from the Session; it never holds canonical
state. UI never mutates the graph directly — it goes through commands that
mutate the Session, then re-compiles.

## Modules

| Module | Responsibility |
|---|---|
| `domain/` | Session, Track, Clip, Take, Asset, TempoMap, Automation, Route, Device, Preset, Scene, Marker, RenderSpec — pure, no Qt/JUCE. |
| `dsp/` | Oscillators, ADSR, filters, LFO; FX-01..11 effects. |
| `engine/` | CompiledGraph, Transport, RenderEngine (offline), NullAudioBackend, RTCounter, Telemetry. |
| `instruments/` | SubtractiveSynth, Sampler, DrumRack. |
| `mixer/` | RoutingGraph (cycle validation, pan law, solo/mute), ChannelStrip. |
| `midi/` | Own SMF parser/writer, MidiScheduler (sample-accurate). |
| `formats/` | Audio I/O (libsndfile), `.dkpas` bundle (atomic save/journal/traversal). |
| `storage/` | Recording (bounded ring, disk writer, partial-take recovery). |
| `restoration/` | STFT, de-hum/de-click/denoise/DC, spectral selection, non-destructive chain. |
| `mastering/` | BS.1770-4 LUFS, true-peak, dither, normalize. |
| `automation/` | Sample-accurate curves, precedence resolution. |
| `host/` | 17 standalone contracts + ACE port. |
| `plugins/` | Scanner, registry, isolation policy, native test plugins. |
| `cli/` | `dkp-as` entry point. |
| `security/` | Sandbox level detection, secret scanning. |

## Threading

The offline engine is single-threaded (deterministic). The recording path
uses one producer (capture) + one consumer (disk writer) thread with a
bounded SPSC ring (lock-free intent). A native RT port would move the audio
callback to its own RT thread with the constraints in AS-RT.

## RT-safety instrumentation

`RTCounter` counts allocations and lock acquisitions made by DKP-AS code in
the process callback. In strict mode it raises on the first allocation. The
Python interpreter itself allocates per bytecode op, so the counter measures
*our* discipline, not the interpreter's; the native port uses the same
counter via C++ hooks (AT-05 is BLOCKED for the Python path).

## Failure/restart

- Engine render never drops audio (offline: blocks take as long as needed;
  `xruns` counter stays 0).
- Save is atomic (temp + fsync + journal append + replace); torn writes
  recover from the latest valid backup.
- Plugin crash isolation: scanner crashes are quarantined; untrusted
  execution is refused without OS sandbox.
