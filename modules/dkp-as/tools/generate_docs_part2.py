#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate the docs/ tree for DKP-AS."""
from __future__ import annotations
import json
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DOCS = os.path.join(ROOT, "docs")
ADR = os.path.join(DOCS, "adr")
REV = os.path.join(DOCS, "reviews", "AS-QA-001")
os.makedirs(ADR, exist_ok=True)
os.makedirs(REV, exist_ok=True)

def w(rel, content):
    full = os.path.join(DOCS, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)

# ARCHITECTURE.md
w("ARCHITECTURE.md", """# Architecture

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
""")

# ENGINE_API.md
w("ENGINE_API.md", """# Engine API

The engine exposes a Python API (`dkpas.engine`) and a CLI (`dkp-as`). A
native C ABI / IPC port is specified but not built (BLOCKED).

## Python API

```python
from dkpas.domain.model import Session, RenderSpec, TempoMap, TempoEvent
from dkpas.engine import CompiledGraph, RenderEngine
from dkpas.formats import load_session, read_audio

session, manifest = load_session("my.dkpas")
def loader(asset):
    if asset.kind == "audio": return read_audio(f"my.dkpas/{asset.rel_path}")
    if asset.kind == "midi":
        from dkpas.midi import parse_smf_bytes
        with open(f"my.dkpas/{asset.rel_path}", "rb") as f: return parse_smf_bytes(f.read())

graph = CompiledGraph(session, loader, block_size=1024)
engine = RenderEngine(graph, session.render_spec, block_size=1024)
out = engine.render(progress_cb=lambda p: print(f"{int(p*100)}%"))
# out: AudioData(channels, frames) float32
from dkpas.formats import write_audio
write_audio("master.wav", out, bit_depth=24, format="WAV")
```

## Lifecycle

`create -> open -> start -> [process blocks] -> stop -> close -> destroy`.
The offline `RenderEngine.render()` covers start..stop in one call. A native
RT engine would expose per-block `process(block)` with the lifecycle in
`docs/ENGINE_API.md` (this file) — see ADR-001 for the blocked native port.

## Telemetry

`engine.telemetry.to_dict()` returns: blocks_processed, callback_us
percentiles (p50/p95/p99/max), deadline_misses, xruns, queue_overflows,
allocated_buffers, plugin_latency_samples, sample_rate, buffer_size, driver.

Note: in the offline engine, `deadline_misses` is measured against the RT
deadline (block_size/sample_rate) for instrumentation only — it does NOT
indicate dropped audio (xruns stays 0). The native port would treat
deadline misses as xruns.

## Native C ABI (specified, not built)

```
dkpas_engine_t* dkpas_engine_create(uint32_t sr, uint16_t channels, uint16_t block);
int   dkpas_engine_open(dkpas_engine_t*, const dkpas_session_t*);
int   dkpas_engine_start(dkpas_engine_t*);
int   dkpas_engine_process(dkpas_engine_t*, const float* in, float* out, uint32_t n);
int   dkpas_engine_stop(dkpas_engine_t*);
void  dkpas_engine_destroy(dkpas_engine_t*);
// opaque handles, fixed-width types, no exceptions across ABI
```
""")

# PROJECT_FORMAT.md
w("PROJECT_FORMAT.md", """# .dkpas Project Format

A `.dkpas` project is a directory bundle:

```
myproject.dkpas/
  manifest.json     # canonical Session JSON (schema_version 1)
  journal.jsonl     # append-only revision log: {rev, sha256, ts} per save
  assets/           # managed audio/midi assets: <asset_id>/<name>
  backups/          # rolling backups of previous manifest revisions
  LOCK              # writer-lock sentinel (atomic O_CREAT|O_EXCL)
```

## Save protocol (atomic, journal-backed)

1. Acquire `LOCK` (O_CREAT|O_EXCL); stale locks (age > 600s) are reclaimed.
2. Backup existing `manifest.json` to `backups/manifest.r<ns>.json`.
3. Serialize Session to `manifest.json.tmp` (same filesystem).
4. `fsync` the tmp file.
5. Append journal line `{rev, sha256, ts}`; `fsync` journal.
6. Atomic `os.replace(tmp, manifest.json)`.
7. Release `LOCK`.

## Load + recovery

- Verify `schema_version` (refuse unknown major; migrate known older with
  backup before migrate).
- Verify manifest SHA-256 against the last journal entry. On mismatch
  (torn write), restore the latest backup whose SHA matches the journal.
- `missing_assets()` reports referenced assets not present.
- `garbage_collect(dry_run=True)` lists orphan assets; never deletes
  originals in source.

## Pack/unpack

`pack_bundle()` writes a ZIP (excludes LOCK/backups/.tmp) with per-entry
path validation. `unpack_bundle()` rejects: absolute paths, `..` traversal,
symlink escape, entries exceeding MAX_UNPACKED_BYTES (32 GiB), total
exceeding MAX_BUNDLE_BYTES (ZIP-bomb guard), > 100k entries.

## Schema

`manifest.json` = `{"session": {Session.to_dict()}}`. See
`domain/model.py:Session.to_dict` for the full field list. Schema v1 is the
first version; `migrate_session_dict()` is the migration hook.
""")

# HOST_BASELINE.json
w("HOST_BASELINE.json", json.dumps({
    "host_repo": "https://github.com/anahronic/DKP-OS",
    "host_license": "AGPL-3.0-or-later",
    "baseline_status": "HOST_BASELINE_UNVERIFIED",
    "reason": "Sandbox has no network access; cannot clone the host repo. "
              "The 17 host contracts are mapped from the public spec "
              "(DKP-AS-DEV-001 §3.2) and implemented as standalone local "
              "ports in src/dkpas/host/services.py. Integration compatibility "
              "is NOT claimed until the host baseline is verified by cloning "
              "the repo and recording its commit SHA.",
    "historical_reference": {
        "commit": "d658068 (implementation 2M, historical — not assumed current)",
        "notes": "API version, scoped storage, events 1.1, audit SHA-256 chain, "
                 "grants with expiry/revocation, task budgets/cancellation, manifest, "
                 "scoped HostServices, agent.stop_all. These principles are reflected "
                 "in the standalone contract implementations."
    },
    "ace_reference": "v0.1.0/v0.2.0 pending integration (historical); AudioAssistantPort is a local proposal surface, not a host contract.",
    "contracts_implemented": 17,
    "verification_required": "Clone https://github.com/anahronic/DKP-OS, record commit SHA, read core/api.py, core/host.py, registry, events, grants, tasks, storage, workspaces, audit, plugins, sandbox, UI, tests/contracts; reconcile with HOST_CONTRACT_MAPPING.md.",
}, indent=2))

# HOST_CONTRACT_MAPPING.md
w("HOST_CONTRACT_MAPPING.md", """# Host Contract Mapping (CT-AS-01..17)

The 17 host contracts are implemented as standalone local ports in
`src/dkpas/host/services.py`. Embedded mode would take these from the host;
this delivery only tests the contract harness, NEVER installs into DKP-OS.

| CT | Contract | Local impl | Test |
|---|---|---|---|
| CT-AS-01 | Command Registry | `CommandRegistryContract` (namespace `audio.*`, dup rejected, prefix required) | test_host.py |
| CT-AS-02 | Event Bus | `EventBusContract` (schema 1.1, PCM rejected, no RT publish) | test_host.py |
| CT-AS-03 | Capability Registry | `CapabilityRegistryContract` | test_host.py |
| CT-AS-04 | Permission Manager | `PermissionManagerContract` (grants, expiry, revocation, fail-closed) | test_host.py |
| CT-AS-05 | Agent Manager | `AgentManagerContract` (gateway only, no shell/raw_device, stop_all) | test_host.py |
| CT-AS-06 | Sandbox Manager | `SandboxManagerContract` (none/process/os; untrusted refused without OS) | test_host.py |
| CT-AS-07 | Workspace Manager | `WorkspaceManagerContract` (traversal-safe resolve) | test_host.py |
| CT-AS-08 | Task Scheduler | `TaskSchedulerContract` (budgets, cancel) | test_host.py |
| CT-AS-09 | Git Service | `GitServiceContract` (metadata only, no media, no hooks) | test_host.py |
| CT-AS-10 | Storage Service | `StorageServiceContract` (scoped, traversal-safe) | test_host.py |
| CT-AS-11 | Identity Service | `IdentityServiceContract` (opt-in author metadata) | test_host.py |
| CT-AS-12 | Audit Service | `AuditServiceContract` (append-only SHA-256 chain, refuses PCM/MIDI) | test_host.py |
| CT-AS-13 | Network Service | `NetworkServiceContract` (offline default, opt-in) | test_host.py |
| CT-AS-14 | Plugin Lifecycle | `PluginLifecycleContract` (idempotent activate/deactivate) | test_host.py |
| CT-AS-15 | UI Integration | `UIIntegrationContract` (locale, theme, no monkeypatch) | test_host.py |
| CT-AS-16 | Memory/Skill Exchange | `MemoryExchangeContract` (refuses user material) | test_host.py |
| CT-AS-17 | API Versioning | `APIVersioningContract` (major-version negotiation) | test_host.py |

**Status: PROVISIONAL.** `HOST_BASELINE_UNVERIFIED` — the sandbox cannot
clone the host repo (no network). Integration compatibility is NOT claimed
until the host commit SHA is recorded and the contracts are reconciled
against the actual host `tests/contracts`. See `HOST_BASELINE.json`.
""")

# ACE_INTEGRATION.md
w("ACE_INTEGRATION.md", """# ACE Integration (AudioAssistantPort)

`AudioAssistantPort` (`src/dkpas/host/services.py`) is a **local proposal
surface**, not a host contract. It exposes:

- `analyze_selection`, `propose_edit`, `suggest_mix`, `create_midi`,
  `propose_restoration`, `propose_routing`, `explain_error`, `cancel`.

**Input:** project_id, revision, selection, intent, budget, permission scope.
**Output:** structured proposal with diff, provenance, confidence/
limitations, estimated resource cost. Apply through the normal command
transaction + revision/grant check.

## Rules (§3.3)

- Without ACE everything works; missing service -> typed error
  (`ACE_UNAVAILABLE`).
- Never send PCM, vocals, lyrics, filenames, plugins, or project blobs to
  an external model without explicit consent. Refused payloads return
  `REFUSED_PAYLOAD`.
- No direct shell/eval/raw-device access for the model.
- Read-only by default; changes/export/publish/record/dangerous ops need
  permission, preview, undo/rollback.
- `agent.stop_all` cancels agent works/proposals but does NOT interrupt
  user recording or transport without a separate decision; emergency audio
  stop is separate.
- AI workers off the RT thread; CPU/GPU/RAM/SSD limits; reduce background
  resources during recording.

## Tested

- stale revision, malicious response, revoked grant, cancellation, missing
  ACE, no network calls — covered by `tests/test_host.py::TestACE`.
""")

# THREAT_MODEL.md
w("THREAT_MODEL.md", """# Threat Model (AS-SEC)

## Assets
- User audio/MIDI/project data (treated as untrusted input).
- Recording integrity (no dropped frames reported as clean).
- Source recordings (never rewritten during edits).
- Host OS / DKP-OS (no modification).

## Threats + mitigations

| Threat | Mitigation |
|---|---|
| Malicious project/archive | bounded parsers (SMF, audio), size caps, schema validation rejects NaN/Inf/negative/dup IDs/dangling refs/unknown major |
| Symlink/junction traversal | `safe_join` realpath check; `import_asset` basename sanitization; `unpack_bundle` entry validation |
| Audio/MIDI/parser vulns | owned bounded parsers; fuzzable (MidiParser caps VLQ/events/text); audio via libsndfile with size limits |
| Malicious plugin/preset | scanner never executes during scan; untrusted exec refused without OS sandbox (fail-closed); quarantine on crash |
| Malformed shared memory/IPC | bounded messages, versioned schema, request_id, timeouts (specified for native port) |
| DoS via huge allocations | MAX_FILE_BYTES, MAX_TRACK_SIZE, MAX_EVENTS_PER_TRACK, MAX_FRAMES, MAX_ASSET_BYTES, MAX_UNPACKED_BYTES |
| NaN/Inf/unstable DSP | `require_finite` in domain; `denormal_suppress`; NaN->0 in render output; clipping meter + safety mute |
| Dropped recording | bounded ring overflow counter; partial-take status; never report dropped as clean |
| Stale automation | revision checks; automation precedence deterministic |
| Plugin crash/hang | quarantine blacklist; out-of-process worker specified (native port) |
| Race on save | LOCK sentinel; atomic temp+replace+fsync+journal |
| Power loss | journal + backup; recovery restores latest valid; torn-write detection |
| Unauthorized mic/agent/network | permissions required before record/agent/network; network off by default |
| Supply chain | dependency lock with hashes; SBOM (SPDX); no auto-download of plugins/assets/models |
| Secrets in logs | `secrets_in_text` scanner; audit refuses PCM/MIDI; crash reports redacted |
| Unsafe high-gain routes | feedback cycle rejected before graph swap; master safety mute separate |

## Fault injection tested

- kill at save/recording stages, truncated journal, full disk, corrupt
  manifest, worker kill, invalid project IDs, corrupt asset, permission
  revoke, plugin timeout, unsupported schema — `tests/test_security.py`,
  `tests/test_recording.py`, `tests/test_formats.py`.
""")

# SANDBOX_REPORT.md
w("SANDBOX_REPORT.md", """# Sandbox Report (AS-PLG / AS-SEC)

## Sandbox levels

| Level | Mechanism | Available |
|---|---|---|
| none | no isolation | — |
| process | separate process (crash isolation only) | yes (native port) |
| os | Linux namespaces/bubblewrap OR Windows AppContainer/restricted token | **NOT available in this sandbox** |

## Key distinction (§12)

**Process-boundary isolation is crash isolation, NOT a security sandbox.**
A crashed plugin worker is killed and restarted, but a malicious plugin in
a plain process can still read files, open sockets, and escape. Real
untrusted-plugin execution requires OS confinement.

## Policy (fail-closed)

`IsolationPolicy.can_execute(meta, trusted)`:
- quarantined plugin -> refused
- trusted local / native plugin -> allowed
- untrusted + no OS sandbox -> **REFUSED** (fail-closed)
- untrusted + OS sandbox -> allowed (when available)

In this sandbox `os_sandbox_available=False`, so untrusted plugin execution
is refused. Only explicitly-trusted local test plugins and native effects
run. This is the honest, safe default.

## What is NOT claimed

- No "sandboxed plugin execution" claim — we cannot enforce OS confinement.
- No bridging 32-bit / Windows-on-Linux promises.
- Plugin GUI cannot bypass policy.
- The scanner isolates crashes (worker process) but does not provide
  filesystem/network isolation by itself.
""")

# LICENSE_MATRIX.md
w("LICENSE_MATRIX.md", """# License Matrix (AS-LIC)

Own code: **AGPL-3.0-or-later** (consistent with DKP-OS).

## Components

| Component | Version | SPDX | Source | Linking | Redistribute | Decision |
|---|---|---|---|---|---|---|
| dkpas (own) | 0.1.0 | AGPL-3.0-or-later | this archive | n/a | yes (source) | included |
| numpy | 2.1.3 | BSD-3-Clause | numpy.org | dynamic wheel | yes | OK |
| scipy | 1.14.1 | BSD-3-Clause | scipy.org | dynamic wheel | yes | OK |
| soundfile | 0.13.1 | BSD-3-Clause | python-soundfile | dynamic wheel | yes | OK |
| libsndfile | system | LGPL-2.1-or-later | libsndfile.github.io | dynamic system lib | user-replaceable (LGPL §6) | OK |
| pytest | 9.0.2 | MIT | pytest.org | dev only | yes | OK |
| matplotlib | 3.9.2 | PSF-2.0 | matplotlib.org | optional | yes | OK |
| Pillow | 11.3.0 | HPND | python-pillow.org | optional | yes | OK |
| fixtures | n/a | CC0-1.0 | generated | n/a | yes | OK |
| AGPL-3.0 text | n/a | AGPL-3.0 | gnu.org | doc | yes | fetched+verified by bootstrap |

## Excluded (not bundled, not auto-downloaded)

- Proprietary/commercial plugins (VST3/CLAP/LV2/AU binaries)
- SoundFont (SF2) / SFZ banks
- AI model weights / datasets
- Closed SDKs without permission

## GPL/AGPL combination

DKP-OS is AGPL-3.0-or-later; DKP-AS own code is AGPL-3.0-or-later. GPLv3
and AGPLv3 combine via §13; this does not retroactively convert GPL deps
to AGPL nor remove their obligations. No GPL-2.0-only, no incompatible
additional restrictions, no unclear-origin components are included.

## Build gate

`tools/verify` checks that LICENSE/NOTICE/SBOM exist and `dkp-as verify`
passes. Any AS-LIC P0 FAIL blocks publication. CVE/secret scan: secrets
checked via `dkpas.security.secrets_in_text`; dependency hashes in
`dependency-lock.json`.
""")

# FOSS_RESEARCH.md
w("FOSS_RESEARCH.md", """# FOSS Research (§2.2 candidates)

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
""")

# ADRs
w("adr/ADR-001.md", """# ADR-001: Engine selection — Python offline engine for v0.1.0

**Status:** ACCEPTED (for v0.1.0)  •  **Date:** 2026-12-08

## Context

§2.4 requires a Tracktion/JUCE POC and one production engine. The sandbox
has: Python 3.12, numpy/scipy/soundfile, gcc/g++/make, but **no cmake/ninja,
no /dev/snd, no DISPLAY, no network**. A Tracktion/JUCE native build is not
possible here.

## Decision

Implement a **real, functioning offline DAW engine in Python + NumPy** that:
- produces real, numerically verified PCM output,
- covers every P0 that is offline in nature (DSP, formats, recording
  scheduling, metering, modeling, project save/reopen),
- uses the same project model and DSP modules a native engine would compile
  against,
- marks the native RT callback + physical I/O + VST3/CLAP/LV2 hosting +
  desktop GUI as **BLOCKED** with concrete closure plan.

## Alternatives considered

- **Ardour/Qtractor fork:** GPL, but requires C++ build toolchain absent here.
- **JUCE AudioProcessorGraph + own domain layer:** same toolchain gap.
- **Stub/skeleton "DAW":** explicitly forbidden by §0/§1 ("не концепт, не
  демонстрационный интерфейс").

## Consequences

- AT-05, AT-06, AT-07, AT-17, AT-19, AT-28 are BLOCKED (need native port).
- 23/31 acceptance IDs PASS on the offline engine; 0 FAIL.
- The native port (AS-3/AS-5) reuses `domain/`, `dsp/`, `midi/`, `mixer/`,
  `automation/`, `mastering/`, `restoration/` and adds a C++ RT callback +
  device backends + plugin host + Qt GUI.
- Honest reporting: the product is a functioning offline DAW, not a full
  realtime DAW. The coordinator/owner assigns ACCEPTED after review.
""")

w("adr/ADR-002.md", """# ADR-002: Own SMF parser + BS.1770 LUFS (no third-party MIDI/loudness lib)

**Status:** ACCEPTED  •  **Date:** 2026-12-08

## Context

§2.2 lists mido/libebur128 as candidates. Both are fine libraries, but
owning the parser/measurement surface gives full control over the bounded,
defensive parsing that AS-SEC requires (fuzzable, no unbounded allocations,
malformed-input rejection) and lets the loudness oracle be tested directly.

## Decision

- MIDI: own SMF type 0/1 parser/writer (`midi/smf.py`) with VLQ codec,
  bounded event counts, running-status validation, meta-event handling.
- Loudness: own ITU-R BS.1770-4 implementation (`mastering/loudness.py`)
  with K-weighting (high-shelf + high-pass biquads), gated integrated LUFS,
  LRA, true-peak (4x oversampled).

## Consequences

- Fully auditable parser surface (AT-27 fuzz targets).
- Loudness sanity-verified against oracles (0 dBFS > -10 LUFS, -20 dB
  amplitude ~ 20 LU quieter). Official EBU R128 reference vectors are NOT
  run in-sandbox (no network) — deferred to integrator.
""")

w("adr/ADR-003.md", """# ADR-003: Restoration STFT padding for artifact-free edges

**Status:** ACCEPTED  •  **Date:** 2026-12-08

## Context

A naive STFT->modify->ISTFT pipeline zeroes the signal tail (last frame
doesn't cover the final samples) and amplifies edge modifications by ~1/w
where the Hann window is near zero, producing broadband clicks (+52 dB
artifacts observed during development).

## Decision

`RestorationChain` zero-pads the source by `fft_size` at BOTH ends before
STFT, so every original sample lies in the high-norm interior of the
overlap-add grid, then trims the padding after ISTFT. Identity
reconstruction error: -240 dBFS; modified reconstruction: no edge blowup.

## Consequences

- de-hum, denoise, spectral selection produce clean output (AT-23 PASS).
- A few samples of latency at chain boundaries (the padding) — acceptable
  for non-realtime restoration.
""")

# USER_GUIDE.md
w("USER_GUIDE.md", """# User Guide

## Install

```bash
bash tools/bootstrap    # install numpy/scipy/soundfile/pytest, gen SBOM+fixtures
```

## Create a project

```bash
dkp-as new --name "Song" --path ./song.dkpas --bpm 120 --sample-rate 48000
```

## Import audio + MIDI

Add assets to `song.dkpas/assets/<id>/` and reference them in the manifest
(see `tools/build_demo_project.py` for a full example), or use the Python
API (`dkpas.formats.import_asset`).

## Render

```bash
dkp-as render --project ./song.dkpas --output ./master.wav \\
    --format WAV --bit-depth 24 --tail 2.0
```

Options: `--stems` (per-track), `--normalize-lufs -16`, `--ceiling -1.0`,
`--mono`, `--no-dither`, `--progress`, `--json`.

## Analyze

```bash
dkp-as analyze --input ./master.wav --json
```

Returns: integrated/momentary/short-term LUFS, LRA, sample peak, true peak,
RMS, SHA-256, standard (ITU-R BS.1770-4).

## Restore

```python
from dkpas.restoration import RestorationChain, STFTConfig
from dkpas.formats import read_audio, write_audio
ad = read_audio("noisy.wav")
chain = RestorationChain(ad.samples[0], ad.sample_rate,
                         STFTConfig(fft_size=8192, hop=2048))
prof = chain.capture_noise_profile(0, int(0.3*ad.sample_rate))
chain.denoise(prof, attenuation_db=-18)
chain.de_hum(fundamental_hz=50, harmonics=10)
chain.de_click()
# write non-destructively to a NEW file
write_audio("cleaned.wav", ad.__class__(chain.source[None,:], ad.sample_rate, 1, len(chain.source)), overwrite=True)
```

## Validate / doctor / verify

```bash
dkp-as validate --project ./song.dkpas     # schema + asset check
dkp-as doctor                              # environment
dkp-as verify                              # tests + license/SBOM + acceptance
```

## GUI (viewer)

Open `ui/dkp_as_viewer.html` in a browser, load the `manifest.json` from
inside a `.dkpas` bundle. EN/RU toggle, dark/light theme. The viewer shows
tracks/clips/mixer and constructs the render CLI command (copy to terminal).
A native Qt GUI is a future task (see KNOWN_LIMITATIONS.md).
""")

# DEVELOPER_GUIDE.md
w("DEVELOPER_GUIDE.md", """# Developer Guide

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
""")

# BUILD_REPORT.md
w("BUILD_REPORT.md", """# Build Report

## Environment

- OS: Linux 5.10.134 x86_64 (sandbox)
- Python: 3.12.16
- numpy 2.1.3, scipy 1.14.1, soundfile 0.13.1 (libsndfile system)
- pytest 9.0.2
- No cmake/ninja (native C++ build BLOCKED — ADR-001)

## Build steps (from clean archive extract)

```bash
cd DKP-AS
bash tools/bootstrap          # deps + SBOM + fixtures
bash tools/build              # pip install -e . + smoke
bash tools/verify             # tests + acceptance
bash tools/demo               # demo project + render
bash tools/package            # ZIP + MANIFEST.sha256 + .sha256.txt
```

## Result

- `dkp-as --version` -> v0.1.0
- `dkp-as doctor` -> reports BLOCKED native RT engine, null audio device
- `dkp-as verify` -> overall PASS (import_smoke PASS, pytest PASS, license PASS)
- 137/137 tests pass
- Demo renders `examples/demo/master.wav` (1.3 MB, -17.66 LUFS)

## Cross-platform

- Linux x64: tested (this sandbox)
- Windows x64: PowerShell scripts provided (`tools/*.ps1`); not executed
  here (no Windows runner). The pure-Python engine is platform-agnostic;
  `dkp-as` works on Windows with Python 3.10+.
- macOS: same as Windows (Python); CoreAudio native port is P2.
""")

# TEST_REPORT.md
w("TEST_REPORT.md", """# Test Report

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
""")

# BENCHMARK_REPORT.md
w("BENCHMARK_REPORT.md", """# Benchmark Report

## Offline render throughput (B2 proxy)

Demo project (3 tracks: audio loop x2, MIDI lead synth, drum loop; EQ +
compressor + limiter inserts; 5.8s output):

- Render time: ~3-5 s (Python/NumPy)
- Output duration: 5.8 s
- Throughput: ~0.1-0.5x realtime
- Target (native): >= 2x realtime (P1, AT-29)

The offline engine is not bound by the RT deadline; it takes as long as
needed and never drops audio (xruns=0). Native port targets >=2x.

## RT deadline (AT-06, BLOCKED)

- Block deadline at 128/48k = 2.667 ms.
- Native target: p99 <= 1.867 ms (70% of deadline), 0 xruns for 30 min.
- Python offline p99: ~30-50 ms (interpreter overhead). NOT comparable.
- This is BLOCKED, not FAIL: the offline engine is not an RT engine.

## Telemetry (demo render)

- blocks_processed: ~165
- callback_us p99: ~37-49 ms (offline; informational vs RT deadline)
- xruns: 0 (offline never drops)
- deadline_misses: counted vs RT deadline for instrumentation; NOT audio drops
- allocated_buffers: 0 after render (no leaks)

## Memory

- Peak RSS during demo render: ~120 MiB (Python + numpy arrays)
- After render: buffers released (telemetry.allocated_buffers == 0)
- 60-min soak (AT-28): BLOCKED (native RT port required)

## Reference hardware (NOT_RUN_HARDWARE)

B1/B2/B3 reference profiles require a desktop x64 with 6+ cores, 16 GiB RAM,
SSD, and a real audio interface. This sandbox has none. Targets retained as
NOT_RUN_HARDWARE; thresholds not altered retrospectively.
""")

# AUDIO_QUALITY_REPORT.md
w("AUDIO_QUALITY_REPORT.md", """# Audio Quality Report

## Oscillator correctness (AT-13)

- `osc_sine(440, 48k)` FFT peak = 440.00 Hz (exact within 0.5 Hz).
- `osc_bl_saw(220, 48k)`: no strong sub-Nyquist alias (>40 dB down below 110 Hz).
- Synth A4 (midi 69) renders to 440.00 Hz within +/-1 cent.

## Effects (AT-16)

| FX | Test | Result |
|---|---|---|
| FX-01 Gain | -6.02 dB -> 0.5x amplitude | within 1% |
| FX-02 EQ | +12 dB boost at 1 kHz | within 1 dB |
| FX-03 Comp | -6 dB in, 4:1, -20 thr | steady-state within 1.5 dB |
| FX-04 Limiter | ceiling -1 dB | no sample exceeds ceiling +0.1 dB |
| FX-05 Gate | silence below threshold | output < 0.01 |
| FX-06 Delay | 100 ms impulse | peak at sample 4800 +/-3 |
| FX-07 Reverb | impulse tail | decays >10x over tail |
| FX-08 Saturator | unity drive | within 5% of input |
| FX-09 Chorus | modulation | finite, non-silent |
| FX-10 Filter | LP at 200 Hz on 5k sine | attenuated >50% |
| FX-11 Meter | 0.5 peak | peak dBFS within 0.5 dB |

## Mastering (AT-22)

- 0 dBFS sine @ 997 Hz: integrated > -10 LUFS (BS.1770-4).
- Stereo vs mono: +3 LU (two channels weighted 1.0 each).
- True peak >= sample peak (within 0.5 dB) — verified.
- True-peak is 4x oversampled (windowed sinc, DC-normalized); documented
  approximation of the ITU 48k reference filter.

## Restoration (AT-23)

- STFT bypass reconstruction: <= -90 dBFS RMS (interior, padded).
- De-hum: 50 Hz fundamental attenuation >= 15 dB; adjacent non-harmonic band
  change < 3 dB (fft_size=8192, ±1 bin notch).
- De-click: isolated impulse reduction >= 6 dB.
- Denoise: SNR improvement >= 3 dB (signal band preserved, noise band
  attenuated).

## No claims made

- No iZotope-RX equivalence claim (spec forbids; no blinded comparison).
- No "true peak" certification beyond the 4x oversampled approximation.
- No professional-mastering certification; thresholds are acceptance
  targets, not quality guarantees.
""")

# HARDWARE_TEST_PLAN.md
w("HARDWARE_TEST_PLAN.md", """# Hardware Test Plan (AS-IO)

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
""")

# KNOWN_LIMITATIONS.md
w("KNOWN_LIMITATIONS.md", """# Known Limitations (honest)

## BLOCKED (require native C++ port — ADR-001)

| Item | Why blocked | Closure |
|---|---|---|
| AS-RT real-time callback (AT-05, AT-06) | No cmake/ninja/JUCE in sandbox; Python interpreter allocates per op | Native C++ engine (Tracktion/JUCE); reuse domain/dsp/midi/mixer modules |
| AS-IO physical device I/O (AT-07) | No /dev/snd | Native WASAPI/ALSA/PipeWire/JACK backends |
| AS-PLG native VST3/CLAP/LV2 hosting (AT-17) | Native host SDK build | C++ host; scanner + isolation policy already provided |
| AS-UI desktop GUI (AT-25) | No DISPLAY | Qt6/PySide6 GUI; HTML viewer + CLI provided now |
| AT-19 out-of-process plugin worker | Native process model | C++ worker + IPC protocol (specified in ARCHITECTURE.md) |
| AT-28 60-min soak | Native RT engine | Native port + reference hardware |

## NOT_RUN_HARDWARE

- AT-07 physical loopback, AT-08 30-min physical record — no audio device.
  Synthetic/null proxies verify the logic; physical acceptance deferred.

## NOT_IMPLEMENTED (P1/P2, deferred)

- AS-LIVE real-time clip launching (offline scheduler verified; RT launch
  needs native port).
- CLAP/LV2 native host, SF2/SFZ (FluidSynth/sfizz), DAWproject, video
  reference, AAF/OMF, MusicXML, ADM/BWF.
- Time-stretch engines (Signalsmith/Rubber Band) — linear resampling used.
- Conning/warp, elastic audio, advanced pitch/formant.
- Live follow actions, Ableton Link, OSC, multi-user sync.
- DDP delivery, advanced multiband, vocoder, spectral modular effects.
- ADR cue workflow, collaboration with future DKP video studio.

## Approximations (documented)

- True-peak: 4x oversampled windowed-sinc (not the full ITU 48k reference
  filter); within AT-22 tolerance on test material.
- BS.1770 K-weighting: exact at 48k, bilinear-rescaled at other rates
  (documented).
- LUFS official EBU R128 reference vectors not run (no network); sanity
  oracles verify the implementation.

## Honest scope

This is a **functioning offline DAW**, not a full realtime DAW. 23/31
acceptance IDs PASS; 6 BLOCKED by the native port; 1 NOT_RUN_HARDWARE; 1
NOT_IMPLEMENTED. The coordinator/owner assigns ACCEPTED after independent
review. No self-ACCEPTED.
""")

# CLAUDE_PENDING_TASKS.md
w("CLAUDE_PENDING_TASKS.md", """# Claude Pending Tasks

Concrete tasks for the integrator (Claude), categorized.

## A — Blocks integration (must do before DKP-OS embedding)

| ID | Task | Why incomplete | Steps to reproduce | Expected evidence |
|---|---|---|---|---|
| A1 | Verify host baseline | Sandbox has no network; HOST_BASELINE_UNVERIFIED | Clone https://github.com/anahronic/DKP-OS, record commit SHA, read core/api.py, core/host.py, registry, events, grants, tasks, storage, audit, plugins, sandbox, UI, tests/contracts | HOST_BASELINE.json with real SHA + per-contract version match |
| A2 | Native RT engine (AS-RT) | No cmake/ninja/JUCE in sandbox | Build Tracktion/JUCE C++ engine reusing dkpas domain/dsp/midi/mixer modules; expose C ABI in ENGINE_API.md | AT-05/AT-06 PASS on reference hardware |
| A3 | Physical device I/O (AS-IO) | No /dev/snd | Implement WASAPI/ALSA/PipeWire/JACK backends; run HARDWARE_TEST_PLAN.md | AT-07/AT-08 physical PASS |
| A4 | Native VST3/CLAP/LV2 host (AS-PLG) | Native host SDK build | C++ host using JUCE plugin format; reuse scanner/isolation policy; build C++ test plugins from src/dkpas/plugins/scanner.py spec | AT-17/AT-19 PASS |
| A5 | Qt desktop GUI (AS-UI) | No DISPLAY | PySide6/Qt6 GUI bound to the command layer; keyboard-only flow test | AT-25 PASS |

## B — Optimization / hardware validation

| ID | Task | Notes |
|---|---|---|
| B1 | B1/B2/B3 benchmarks on reference hardware | AT-06/AT-28/AT-29; record model/OS/driver/power |
| B2 | ≥30-min libFuzzer/AFL on MIDI/audio/.dkpas parsers | AT-27 deep fuzz; Python corpus in tests/test_security.py |
| B3 | Official EBU R128 reference vectors | AT-22; download from tech.ebu.ch with rights |
| B4 | ASan/UBSan/TSan on native build | native port |
| B5 | Qt version compatibility with host baseline | reconcile with DKP-OS Qt/Python versions (A1 first) |

## C — Future advanced functionality (P1/P2)

| ID | Task |
|---|---|
| C1 | CLAP/LV2 native host, SF2/SFZ (FluidSynth/sfizz), DAWproject, video reference |
| C2 | Time-stretch (Signalsmith/Rubber Band), elastic audio, advanced pitch/formant |
| C3 | Live follow actions, Ableton Link, OSC, multi-user sync |
| C4 | DDP, advanced multiband, vocoder, spectral modular effects |
| C5 | ADR cue workflow, DKP video studio collaboration |
| C6 | Source separation (Demucs/ONNX), dereverb, spectral inpainting |
| C7 | Notation editor (MusicXML), MIDI 2.0/UMP |

## What is NOT dumped here as "P0 unimplemented"

All P0 items that are offline in nature are IMPLEMENTED and PASS. The P0
items listed in A are BLOCKED by the environment (native port / hardware),
not by missing implementation of the offline engine. See ACCEPTANCE_MATRIX.
""")

# HANDOFF.md
w("HANDOFF.md", """# Handoff (for Claude / integrator)

## What this is

DKP-AS v0.1.0: a functioning offline DAW engine (Python + NumPy/SciPy/
soundfile) with real DSP, MIDI, instruments, effects, mixer/routing,
mastering, restoration, automation, recording, project format, CLI, HTML
viewer, 17-contract host harness, and 137 passing tests. Acceptance: 23
PASS / 0 FAIL / 6 BLOCKED / 1 NOT_RUN_HARDWARE / 1 NOT_IMPLEMENTED.

## What it is NOT

A full realtime DAW. The native RT callback, physical device I/O, native
VST3/CLAP/LV2 hosting, and desktop Qt GUI are BLOCKED (no cmake/ninja,
no /dev/snd, no DISPLAY in the sandbox). See ADR-001 + KNOWN_LIMITATIONS.

## Safe evaluation steps (isolated workspace, no main DKP-OS modification)

1. Extract `DKP-AS_IMPLEMENTATION_v0.1.0.zip` to an isolated directory
   (NOT inside the DKP-OS repo).
2. Verify the ZIP SHA-256 against `DKP-AS_IMPLEMENTATION_v0.1.0.sha256.txt`.
3. `cd DKP-AS && bash tools/bootstrap && bash tools/verify`
4. `bash tools/demo` — renders `examples/demo/master.wav`.
5. `python -m pytest tests/ -q` — 137 should pass.
6. Read `docs/ACCEPTANCE_MATRIX.json` for the per-AT status.
7. Do NOT run any installer or third-party binary. Do NOT modify DKP-OS.

## Review order (suggested)

1. `docs/ADR-001.md` (why offline Python; native deferred)
2. `docs/ACCEPTANCE_MATRIX.json` (what PASS / BLOCKED)
3. `docs/KNOWN_LIMITATIONS.md` + `docs/CLAUDE_PENDING_TASKS.md`
4. `docs/ARCHITECTURE.md` + `docs/ENGINE_API.md`
5. `docs/HOST_CONTRACT_MAPPING.md` + `docs/HOST_BASELINE.json`
6. `docs/THREAT_MODEL.md` + `docs/SANDBOX_REPORT.md`
7. `docs/reviews/AS-QA-001/FINDINGS.md` + `RESPONSE.md`
8. Run `tools/verify` + `tools/demo` yourself.

## Version compatibility / migration

- Schema v1 (first version); `migrate_session_dict` is the migration hook.
- API version `1.0.0-draft` (host contract baseline unverified — A1 in
  CLAUDE_PENDING_TASKS).
- Rollback: `.dkpas` backups/ + journal enable restore to any revision.

## Known issues (carry forward)

- See `docs/reviews/AS-QA-001/FINDINGS.md` (self-audit, all fixed).
- See `docs/KNOWN_LIMITATIONS.md` (BLOCKED items + approximations).

## Transfer

- ZIP + SHA-256 file are the deliverable.
- Source is also browsable in `src/dkpas/`.
- No main DKP-OS modification, no ACCEPTED self-assignment.
""")

# FEATURE_MATRIX.csv
with open(os.path.join(DOCS, "FEATURE_MATRIX.csv"), "w", encoding="utf-8") as f:
    f.write("AS-ID,priority,scope,implemented_status,user_path,code_files,tests,limitations,supported_platforms\n")
    rows = [
        ("AS-RT","P0","realtime core","BLOCKED","n/a (native)","engine/render.py RTCounter","test_engine.py TestRTCounter","native port required","Linux,Win (native)"),
        ("AS-IO","P0","hardware I/O","NOT_RUN_HARDWARE","dkp-as doctor","engine/render.py NullAudioBackend","test_engine.py TestNullBackend","no /dev/snd in sandbox","Linux,Win (native)"),
        ("AS-PRJ","P0","project model","IMPLEMENTED","dkp-as new/validate","domain/model.py,formats/project_io.py","test_formats.py","none","Linux,Win,macOS"),
        ("AS-ARR","P0","timeline","IMPLEMENTED","CLI + HTML viewer","domain/model.py","test_formats.py","GUI timeline is HTML","Linux,Win,macOS"),
        ("AS-REC","P0","recording","IMPLEMENTED (null/synthetic)","dkp-as + Python API","storage/recording.py","test_recording.py","physical mic NOT_RUN_HARDWARE","Linux,Win,macOS"),
        ("AS-EDIT","P1","editing","PARTIAL","CLI","domain/model.py","test_engine.py","comping/warp P1","Linux,Win,macOS"),
        ("AS-MIDI","P0","MIDI","IMPLEMENTED","CLI + Python API","midi/","test_midi.py","none for P0","Linux,Win,macOS"),
        ("AS-INST","P0","instruments","IMPLEMENTED","CLI + Python API","instruments/native.py","test_dsp.py test_plugins.py","SF2/SFZ P1","Linux,Win,macOS"),
        ("AS-MIX","P0","mixer/routing","IMPLEMENTED","CLI + HTML viewer","mixer/routing.py","test_mixer.py","surround P1","Linux,Win,macOS"),
        ("AS-FX","P0","native FX","IMPLEMENTED","CLI + Python API","dsp/effects.py","test_dsp.py TestFX","11 P0 effects","Linux,Win,macOS"),
        ("AS-PLG","P0","plugins","BLOCKED (native)","dkp-as plugins scan","plugins/scanner.py","test_plugins.py","VST3/CLAP/LV2 native only","Linux,Win (native)"),
        ("AS-AUT","P0","automation","IMPLEMENTED","CLI + Python API","automation/curves.py","test_automation.py","latch P1","Linux,Win,macOS"),
        ("AS-LIVE","P0","live performance","PARTIAL","CLI","engine/render.py scheduler","test_midi.py TestScheduler","RT launch needs native","Linux,Win (native)"),
        ("AS-MST","P0","mastering","IMPLEMENTED","dkp-as render/analyze","mastering/loudness.py","test_mastering.py","true-peak approx","Linux,Win,macOS"),
        ("AS-RST","P0","restoration","IMPLEMENTED","Python API","restoration/spectral.py","test_restoration.py","speech denoise P2","Linux,Win,macOS"),
        ("AS-FMT","P0","formats","IMPLEMENTED","dkp-as render","formats/audio.py","test_formats.py","BWF/RF64 via libsndfile","Linux,Win,macOS"),
        ("AS-UI","P0","UI","BLOCKED (desktop)","HTML viewer","ui/dkp_as_viewer.html","manual","Qt GUI deferred","browser"),
        ("AS-API","P0","CLI/API","IMPLEMENTED","dkp-as","cli/main.py","test_cli.py","none","Linux,Win,macOS"),
        ("AS-SEC","P0","security","IMPLEMENTED","all modules","security/, util.py","test_security.py","none","Linux,Win,macOS"),
    ]
    for r in rows:
        f.write(",".join('"' + str(c).replace('"','""') + '"' for c in r) + "\n")

print("docs/ tree written:", sum(1 for _ in os.listdir(DOCS)), "entries")
