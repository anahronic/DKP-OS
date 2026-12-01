# DKP-RD-001 — Integration Feasibility of Professional Open-Source Engines into DKP OS

**Research report · Z.ai (engineer-researcher) · 2026-11-30**
**Deliverables: this report + ENGINE_REGISTRY.xlsx + ENGINE_INTEGRATION_MATRIX.csv + ENGINE_ADAPTER_PROPOSAL.md + LICENSE_COMPATIBILITY.md + ENGINE_PROTOTYPES/ + RECOMMENDATIONS.md + HANDOFF.md**

## 1. Executive summary

**Main question: can DKP OS deliver professional-application functionality
through its own interface without rewriting computational engines?**

**Answer: yes for the majority of studios, with two structural exceptions.**
64 engines were researched with verified sources; 41 of them are embeddable
at Level 4-5 (in-process or library). Five isolated prototypes were executed
in this sandbox and all passed: FFmpeg control with progress and graceful
cancellation (A), Blender driven as an in-process Python module with
headless render and GLTF export (B), a timeline-model→engine-command video
composition compiler (C), one identical raster OpSpec executed by three
different engines (D), and a Unified Engine Adapter routing jobs by
capability across engines with failure isolation and audit trail (E).

The two structural exceptions: **realtime audio** (Python must stay out of
the signal path — a native audio host process is mandatory; JUCE/Tracktion
licensing complicates the free-only strategy) and **interactive vector
animation** (no healthy open engine beyond Blender's Grease Pencil; Natron
is dormant since 2022, Synfig's stable branch dates to 2024, OpenToonz has
no documented batch API).

## 2. Method and evidence base

- Versions/licenses verified via official sites, GitHub releases and PyPI
  on 2026-11-30 (three parallel research passes; every registry row carries
  its source URL; unverified fields are explicitly marked).
- Prototypes A–E executed in a Debian 13 sandbox: ffmpeg 7.1.5, Python
  3.12.16 (+ a Python 3.11 venv with bpy 5.0.1), Pillow 11.3, OpenCV 4.13,
  CPU-only. Machine-readable check reports ship in ENGINE_PROTOTYPES/*/results/.
- MLT, GIMP, ImageMagick were NOT installable in the sandbox (no root);
  reproduction scenarios for Claude Code are included instead
  (C_video/mlt_scenario.md, D_raster/reproduce_scenario.md) and are
  explicitly marked not-executed.

## 3. Findings per studio (the 10 questions of §10 of the task)

### 3.1 Audio Studio
- **MVP from ready components:** GStreamer or a JUCE/Tracktion-based native
  host is required for realtime; FluidSynth (LGPL, CLI+C API, headless) and
  SoundTouch (LGPL) give synth and time-stretch immediately; Rubber Band
  (GPL/commercial) is the quality reference for pitch/time.
- **Immediate:** file-based ops (convert, analyze, MIDI→audio render), plugin
  hosting via CLAP/VST3 — **both MIT now** (VST3 SDK relicensed to MIT in
  2025/26 — a major unblocking event for free plugin hosting).
- **Own UI needed:** DAW timeline, mixer, routing UI on top of engine APIs.
- **Own engine needed:** none if a native host is built on JUCE (AGPL) or
  Tracktion (GPL/commercial); the free-only constraint pushes toward AGPL
  acceptance or a from-scratch Qt host over PortAudio+CLAP (costly).
- **Practically unreachable near-term:** Pro Tools-grade low-latency
  tracking with heavy plugin chains at 32-64 sample buffers.
- **Long-term dependency risk:** JUCE (AGPL/commercial dual) — architectural
  lock-in if chosen; mitigate via CLAP-first plugin ABI and an audio-host
  abstraction layer.
- **Performance risks:** Python in signal path (forbidden by design),
  Windows audio stack latency (WASAPI vs ASIO).
- **Windows-first picks:** FluidSynth, SoundTouch, VST3/CLAP SDKs, PortAudio.
- **Future Linux picks:** PipeWire (MIT) as the audio graph backbone.
- **Research first:** VST3-MIT hosting reference ( Steinberg hosting samples)
  + CLAP hosts as architecture reference.

### 3.2 Video Studio
- **MVP:** MLT (LGPL, melt CLI + C++ + SWIG) for NLE composition +
  OpenTimelineIO (Apache) as the timeline interchange + ffmpeg for codecs;
  OCIO (BSD) for color; libmpv for preview embed.
- **Immediate:** headless render of timeline XML→file (Kdenlive project
  format IS MLT XML — instant compatibility with an existing ecosystem).
- **Own UI:** the entire NLE UI; timeline model is our own (Prototype C
  proved the model→command compilation).
- **Own engine:** none for editing; compositing beyond filter chains
  (masks/rotoscoping) would need Natron-class tech (dormant) — long-term
  Blender-compositor bridge is the realistic path.
- **Unreachable near-term:** Resolve-grade GPU color pipeline, multicam
  proxy workflows at scale.
- **Dependency risk:** MLT's relatively small maintainer team; mitigate by
  GStreamer as second backend (both wrap the same ffmpeg codecs).
- **Perf risks:** preview latency (shm frame transport), HW encode
  availability (NVENC present on founder's RTX 2080S).
- **Windows-first:** MLT via Shotcut bundle (verify melt.exe standalone),
  libmpv, ffmpeg.
- **Linux-first:** GStreamer (system default), PipeWire preview path.
- **Research first:** melt headless capabilities (scenario C-2 handed to
  Claude Code).

### 3.3 Image Studio
- **MVP:** GEGL (LGPL, C lib+CLI, GIMP's engine — non-destructive graph
  model) + OpenImageIO (Apache, PyPI) + LibRaw (LGPL/CDDL-dual) + Little CMS
  (MIT) + darktable (GPL, CLI) for RAW develop presets.
- **Immediate:** batch ops, format conversion, ICC-managed pipeline,
  RAW→TIFF/JPEG (all headless).
- **Own UI:** layer/stack editor on GEGL ops; brush engine (Krita's is
  GPL app-embedded — not reusable as lib).
- **Own engine:** brush dynamics + GPU compositing tiles if GEGL's OpenCL
  path proves insufficient.
- **Unreachable near-term:** Photoshop-grade content-aware tooling breadth.
- **Dependency risk:** GEGL is GIMP-coupled (release cadence).
- **Windows-first:** OpenImageIO, LibRaw, ImageMagick (notices!), GEGL.
- **Perf risks:** tile-cache sizing for 16-bit 50MP images.
- **Research first:** GEGL-from-Python via GObject introspection (fast
  spike, high value).

### 3.4 Vector Studio
- **MVP:** Cairo (LGPL/MPL) + Skia via skia-python (BSD) as renderers;
  Inkscape (GPL) as CLI converter for AI/EPS/PDF import reality-check;
  potrace (GPL/commercial) for raster tracing — replaceable by
  autotrace/open alternatives if licensing bites.
- **Immediate:** SVG round-trip, export to PNG/PDF (headless).
- **Own UI:** the whole vector editor; geometry kernel via lib2geom
  (vendored from Inkscape GitLab, LGPL, no releases — must vendor).
- **Own engine:** boolean ops/curve math already exist in lib2geom; text
  layout needs HarfBuzz (MIT) — not researched this pass, flag for next.
- **Unreachable near-term:** Illustrator-grade typography+print
  preflight suite.
- **Dependency risk:** Skia rolling milestones (no version numbers);
  mitigation: skia-python wheels pin builds.

### 3.5 Animation Studio
- **MVP:** Blender Grease Pencil via bpy (L4, proven in Prototype B) for 2D
  vector animation + Synfig CLI for its format; Glaxnimate (KDE, Python API)
  for Lottie/motion graphics.
- **Immediate:** programmatic keyframe animation, render to video (bpy
  headless, Cycles CPU confirmed; EEVEE needs GPU/EGL context — finding).
- **Own UI:** timeline/dope sheet/graph editor (shared timeline component
  with Video Studio).
- **Own engine:** nothing mandatory; skeletal 2D rigging UI logic is ours.
- **Unreachable near-term:** After Effects plugin ecosystem, Toon Boom-grade
  raster ink&paint pipeline.
- **Dependency risk:** bpy pins Python 3.13 (5.3) — worker-process model
  required; Blender API churn (EEVEE rename, use_nodes deprecation — both
  hit during Prototype B development).
- **Perf risks:** headless raster preview without GPU.

### 3.6 3D Studio
- **MVP:** bpy in-process (L4) for modeling/UV/materials/render +
  OpenUSD (Apache-mod) for interchange + Assimp (BSD) for import breadth +
  MaterialX (Apache) + OpenVDB (MPL-2.0) volumes.
- **Immediate:** scene creation, parametric ops, render, export GLTF/USD/STL
  (all executed in Prototype B).
- **Own UI:** viewport = Qt + libmpv-style embedding of Blender's
  draw-on-demand is NOT available headless; realistic path: our own
  viewport via USD Hydra render delegates (research next) or run Blender's
  GUI embedded (L0/L3 via its own window).
- **Unreachable near-term:** ZBrush-class sculpting performance, Unreal-class
  realtime rendering (Godot LibGodot L4 since 4.6, MIT — the candidate
  runtime for interactive scenes).
- **Dependency risk:** Blender API churn; mitigate with adapter-version
  negotiation (proposal §2.2).
- **Perf:** RTX 2080S supports OptiX Cycles (untested here, no GPU in
  sandbox; flag for Claude Code verification on Windows).

### 3.7 Engineering Studio
- **MVP:** FreeCAD 1.1 (LGPL, Python-first, FreeCADCmd headless, pip
  installable) over OCCT 8.0.1 + Gmsh 4.15 (GPL+exception, official PyPI,
  CAD+mesh in one) + KiCad 10 via kicad-cli (GPL, mature CI pipeline) +
  OpenSCAD (GPL, scripted CSG, headless) + CalculiX 2.24 (GPL, solver CLI).
- **Immediate:** parametric part creation, STEP/IGES I/O, meshing, PCB
  export/DRC in CI, FEA solve — all CLI/file-driven, zero UI needed.
- **Own UI:** workbench UI over FreeCAD's API (FreeCAD is itself scriptable
  enough that DKP Engineering Studio can be a thin shell initially).
- **Own engine:** none required for the covered domains; CAM toolpaths
  (bCNC/PyCAM class) would need work.
- **Unreachable near-term:** Altium-class high-speed SI simulation,
  SolidWorks-class assembly performance.
- **Dependency risk:** FreeCAD 26.3 calendar-version transition (verify
  API stability on upgrade); LibreCAD is L0-only (no API) — exclude from
  automation, keep as external tool.

### 3.8 Science & Data Studio
- **MVP:** NumPy/SciPy/SymPy/pandas/Polars/DuckDB/Arrow — all L5 in-process,
  zero IPC. Jupyter-server (L3-4, REST+WS) gives notebook UI; GNU Octave via
  oct2py (L3); SageMath as heavyweight optional (L4, pip installable).
- **Immediate:** everything a data/science user needs day one, including
  embedded SQL (DuckDB) and fast columnar (Polars/Arrow).
- **Own UI:** notebook frontend (or embed JupyterLab), dataframe grid,
  plot integration (charts stack not researched this pass — next task).
- **Own engine:** none.
- **Unreachable near-term:** Mathematica-grade symbolic performance,
  MATLAB Simulink-class model-based design.
- **Perf risks:** pandas 3.x major API era — pin versions; SageMath's
  dependency tree (lazy-load it).

### 3.9 Documents (adjacent finding)
LibreOffice 26.8.3 (LGPL-3+/MPL-2.0) is the headless document engine:
UNO API (L3) + LibreOfficeKit (L4 embedding) + `soffice --headless`.
Relevant beyond Document Studio: it is the conversion backbone for
Office-format import/export anywhere in DKP OS.

### 3.10 Cross-cutting answer: which components to research first
1. **MLT headless on Windows** (unblocks Video Studio) — scenario ready.
2. **GEGL from Python** (unblocks non-destructive raster core).
3. **VST3/CLAP hosting skeleton** (unblocks Audio plugin story; MIT).
4. **FreeCAD embedded as Python module** (unblocks Engineering quickly).
5. **USD Hydra viewport story for 3D** (the one genuinely open 3D-UI
   question).

## 4. Architecture proposal summary

Universal Engine Adapter: Engine Registry + Capability Registry + Adapter
ABC + Supervisor + Event Bus now; process isolation, IPC/shm transports,
scheduler, recovery in later phases. Python never in the audio signal path.
Validated command templates per engine+version (Prototype C's trim+xfade
failure is the canonical example). Full text: ENGINE_ADAPTER_PROPOSAL.md.

## 5. Licensing summary

Per the manifesto, **AGPL-3.0 is the only single license that absorbs every
researched component** (including AGPL-only JUCE free tier and PyMuPDF) —
at the cost of foreclosing future proprietary editions (which the manifesto
explicitly accepts). GPL-3.0 works only if AGPL components are dropped or
replaced (PyMuPDF→PDFium/pypdf). LGPL/Apache/MIT as project license fight
the architecture (in-process bpy, embedded MLT become unusable). Process
isolation does NOT erase co-distribution obligations. Details, engine-by-
engine conflict table and unverified-items list: LICENSE_COMPATIBILITY.md.

## 6. Limitations of this study

- No GPU in sandbox: OptiX/NVENC/hw-decode claims are untested; hand to
  Claude Code on the RTX 2080S machine.
- MLT/GIMP/ImageMagick scenarios not executed (no root) — scenarios handed
  off with acceptance criteria.
- ~10 engine licenses marked unverified (source pages timed out); re-verify
  before legal reliance.
- Windows-specific behaviors (named shared memory, ASIO, file locking)
  need spikes on the Windows machine.
- No arbitrary percentage scores given, per task §10; all verdicts are
  checkable criteria (levels, executed checks, sources).
