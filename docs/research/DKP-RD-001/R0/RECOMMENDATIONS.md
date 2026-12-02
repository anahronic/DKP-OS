# DKP-RD-001 — Recommendations for the Chief Architect

**From: Z.ai (engineer-researcher) · 2026-11-30 · full evidence: DKP-RD-001_REPORT.md**

## 1. Top-level verdict

The unified professional environment is feasible: 41 of 64 researched
engines integrate at Level 4-5 (embedded library), and the adapter pattern
was proven working across three engines simultaneously (Prototype E, PASS).
The plan's phasing is sound. Two structural exceptions need architectural
decisions now: realtime audio (native host process, Python out of signal
path) and 2D animation (Blender Grease Pencil is the only healthy L4 path).

## 2. Five decisions requested

1. **License direction.** Research result: only AGPL-3.0 absorbs all
   researched components (incl. JUCE free tier, PyMuPDF). GPL-3.0 forces
   replacing PyMuPDF (PDFium/pypdf candidates) and dropping JUCE. LGPL/
   Apache/MIT fight the in-process architecture. Recommendation: AGPL-3.0,
   consistent with the manifesto's "derivatives stay open" — decision
   reserved to the founder.
2. **Audio architecture.** Approve the "native audio host + Python control
   plane" split before Phase 4 design starts. CLAP+VST3 (both MIT now) as
   the plugin ABI; PortAudio (MIT) I/O; PipeWire (MIT) on Linux.
3. **bpy worker-process model.** bpy 5.3 pins Python 3.13 vs DKP's 3.12 —
   approve a dedicated 3D worker subprocess (also isolates the EEVEE
   headless crash found in Prototype B).
4. **Adopt validated-command-template rule** in the Phase 1 command
   registry (Prototype C's ffmpeg trim+xfade failure shows "canonical"
   graphs are not reliable across versions).
5. **First research batch for Claude Code (Windows machine):** MLT/melt
   headless (scenario ready), GEGL-from-Python, OptiX/NVENC on RTX 2080S,
   GIMP 3.2 Script-Fu batch, named-shm spike.

## 3. Anti-recommendations (what NOT to adopt)

- **Natron** for compositing (dormant since 2022) — plan a Blender
  compositor bridge instead.
- **LibreCAD** in any automated role (no API, L0) — FreeCAD covers 2D CAD.
- **Kdenlive/Shotcut as embeddable engines** — they are L0/L1 apps; their
  engine (MLT) is the right integration point.
- **JUCE AGPL** if the founder rejects AGPL for the core — then build the
  audio host over PortAudio+CLAP from scratch (slower but unencumbered).
- **In-process PyMuPDF under any non-AGPL outcome** — start the PDFium
  migration study in parallel with Phase 1 (it also removes the current
  AGPL question for the existing DKPReadEditor code).

## 4. Phase mapping (fits the approved roadmap)

- **Phase 1 (now):** Engine Registry, Capability Registry, Adapter ABC,
  Supervisor skeleton, Event Bus, audit — pure Python, ffmpeg as first
  adapter (Prototype E code is a working seed, ~300 LOC).
- **Phase 2:** CLI adapters (ffmpeg full, LibreOffice headless, kicad-cli);
  freeze JSON-RPC schema; command-registry integration (one execution
  mechanism for GUI/AI/scripts, as the TZ already requires).
- **Phase 3:** process isolation + worker pool + error recovery + version
  negotiation; first shm transport (video preview).
- **Phase 4+:** GPU manager, realtime audio host, capability negotiation.

## 5. Key numbers

- 64 engines researched with sources; 41 at L4-5, 17 at L2-3, 6 at L0-1.
- 5/5 prototypes executed and PASSED (machine-readable reports included).
- 2 reproduction scenarios handed to Claude Code (MLT, GIMP/IM) — the only
  unexecuted verifications, blocked by sandbox root access.
- Per-studio counts in ENGINE_REGISTRY.xlsx "Summary" sheet.
