# Universal Engine Adapter — Architecture Proposal

**DKP-RD-001 / Research deliverable / Status: proposal for review, not an approved decision**

## 1. Problem

DKP OS must orchestrate dozens of heterogeneous engines: in-process Python
libraries (Pillow, NumPy), embeddable native libs (bpy, GStreamer, GEGL),
external CLI tools (ffmpeg, melt, kicad-cli, darktable-cli), and interactive
applications (GIMP, Inkscape, Ardour). Prototype E demonstrated the core
mechanism working for three engines simultaneously. This document generalizes
it.

## 2. Core design

```
DKP Core (Python/Qt)
   │  registered commands (single execution mechanism for GUI/hotkeys/scripts/AI)
   ▼
Engine Supervisor
   │  job queue, policies, permissions, cancellation, audit
   ▼
Engine Adapter (one per engine)          Engine Registry
   │  normalize: spec → engine calls      │  capabilities, versions, health
   ▼                                      ▼
Engine Process Pool / in-process libs   Capability Registry
```

### 2.1 Contracts

**JobSpec** (immutable, JSON-serializable):
```json
{
  "job_id": "uuid",
  "operation": "transcode",          // from Capability Registry
  "engine": "ffmpeg | auto",         // or preference order
  "params": {"vcodec": "libx264", "crf": 26},
  "inputs":  [{"uri": "file:///...", "mime": "video/mp4"}],
  "outputs": [{"uri": "file:///..."}],
  "policy": {"cancel": true, "isolation": "process|inproc", "timeout_s": 3600}
}
```

**JobRecord** (audit trail): state (ok/error/cancelled), progress events,
wall-clock, error tail, engine version. Serialized to the project history —
this is what AI agents' "просмотр изменений перед применением" reviews.

**Adapter interface** (Python ABC, mirrored by JSON-RPC for out-of-process):
`probe_capabilities()`, `execute(JobSpec, progress_cb, cancel_event)`,
`health_check()`, `version_info()`.

### 2.2 The 15 requested components — verdicts

| Component | Verdict | Notes |
|---|---|---|
| Engine Registry | **Required now** | static manifest + runtime health; Prototype E basis |
| Capability Registry | **Required now** | operations keyed by schema; drives AI tool exposure |
| Engine Adapter | **Required now** | one per engine; validated command templates (see §4) |
| Engine Supervisor | **Required now** | job queue, concurrency limits, audit |
| Process Isolation | **Required Phase 3+** | crash containment (bpy core-dump in Prototype B proves need) |
| IPC Transport (JSON-RPC) | **Phase 4** | for control-plane messages only |
| Shared Memory Transport | **Phase 4, per-case** | audio buffers/frames via memfd/shm; not JSON |
| Job Scheduler | **Phase 3** | priority queues, GPU-aware |
| Resource Manager | **Phase 4** | RAM/VRAM budgets, OOM prevention |
| GPU Manager | **Phase 5+** | abstract vendor (Vulkan/CUDA/ROCm backends) |
| Event Bus | **Required now** | progress/cancel/log events; feeds UI + AI panels |
| Cancellation | **Required now** | per-engine semantics map (§3) |
| Error Recovery | **Phase 3** | restart crashed worker, job re-queue |
| Version Negotiation | **Phase 3** | engine API churn is real (Blender renames) |
| Capability Negotiation | **Phase 4** | adaptive quality (HW encode if present) |

### 2.3 Data transport matrix (what goes where)

| Data class | Transport | Rationale |
|---|---|---|
| Commands, params, status, progress | **JSON-RPC** (stdio socket or localhost TCP) | small, structured, debuggable |
| File paths, project refs | **URI in JSON** + filesystem | engines already read files |
| Audio buffers (realtime) | **Shared memory ring buffer** (JACK/PipeWire graph or shm) | Python must never sit in the signal path — pass descriptors, not samples |
| Video frames (preview) | **shm/memfd pool** or GPU texture handle | avoid 4K frame copies through JSON |
| Video frames (batch render) | **Files / pipe via engine-native path** | ffmpeg/melt read/write directly |
| 3D scenes | **USD/GLTF files** (OpenUSD as interchange) | engines' native currency |
| Raster images (batch) | **Files** (PNG/TIFF/EXR) | simple, cacheable |
| Raster (interactive editing) | **shm tiles** (GEGL-style) | GEGL's own tile model is the reference |
| Tabular data | **Apache Arrow IPC / DuckDB files** | zero-copy, language-neutral |
| Thumbnails/previews | **Files in cache dir** | disposable |

## 3. Per-engine cancellation semantics (measured in prototypes)

| Engine | Cancel mechanism | Result after cancel | Evidence |
|---|---|---|---|
| ffmpeg (transcode) | SIGTERM | **playable truncated MP4** (moov finalized) | Prototype A: cancelled at 40%, 8.53s valid output |
| melt (render) | terminate (hypothesis) | likely unplayable partial (moov missing) — VERIFY | C-2 scenario for Claude Code |
| bpy (in-process) | cooperative check between ops | partial state in memory; renderer itself is not interruptible mid-frame | Prototype B design |
| Pillow/OpenCV | cooperative check per op | deterministic partial | Prototypes D/E |

**Design rule:** the adapter must declare `cancel_semantics:
graceful_finalizes | kill_discards | cooperative` and the Supervisor
surfaces this to the UI ("отмена безопасна / результат будет потерян").

## 4. Validated command templates

Prototype C found that the "canonical" ffmpeg `trim`+`xfade` graph fails on
7.1.5 (rc 234, "Error reinitializing filters") while input-level `-ss/-t`
produces the same result. Lesson institutionalized: **adapters ship a set of
validated command templates with engine-version ranges**, and the Supervisor
refuses to run unvalidated graph shapes. Template registry is testable
(Phase 1 smoke tests per engine+version).

## 5. Python and the realtime audio path

Confirmed principle: DKP Core (Python) issues *control* (start/stop/route/
param); the signal path runs entirely in native engines (JUCE/Tracktion app,
PipeWire graph, FluidSynth). Python appears only at graph-construction time.
The adapter for Audio Studio is therefore Level 3 (IPC to a native audio host
process), never Level 4 in the Python process.

## 6. Failure isolation model

- **In-process libs** (bpy, numpy, opencv): a crash kills the host → run
  risky engines in a **worker subprocess** (bpy worker dedicated to 3D ops),
  supervised with heartbeat; restart on crash, job re-queued. Prototype B's
  EEVEE core-dump is the case study.
- **External processes**: already isolated; Supervisor tracks PIDs, kills
  orphans on shutdown, detects hung processes via progress-timeout.
- **Recovery**: JobRecord + idempotent JobSpec → safe re-run after crash
  (engines must make outputs atomic: write to temp, rename on success —
  ffmpeg does this natively on SIGTERM).

## 7. Phasing

- **Phase 1 (now, matches Claude's plan):** Engine Registry + Capability
  Registry + Adapter ABC + Supervisor skeleton + Event Bus + audit — pure
  Python, no engines beyond ffmpeg (already proven in Prototype E).
- **Phase 2:** adapters for CLI engines (ffmpeg full, kicad-cli, LibreOffice
  headless); JSON-RPC transport spec frozen.
- **Phase 3:** process isolation, worker pool, error recovery, version
  negotiation; first shm transport (video preview).
- **Phase 4+:** GPU manager, capability negotiation, realtime audio host.

## 8. Open questions for the coordinator

1. Is a single Python interpreter acceptable for DKP Core given that bpy
   5.3 pins Python 3.13 (worker-process model resolves this — confirm)?
2. Should the JSON-RPC transport be standardized now or after Phase 1
   experience? (Recommendation: freeze schema in Phase 2.)
3. Preferred shm strategy on Windows (named shared memory) vs Linux
   (memfd)? Needs a Windows spike by Claude Code.
