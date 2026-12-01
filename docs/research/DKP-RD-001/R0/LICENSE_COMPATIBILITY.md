# License Compatibility Map — DKP-RD-001

**Status: research input for the founder's licensing decision. Not a legal
advice. Final license choice belongs to the project founder.**

## 1. The candidate licenses evaluated

AGPL-3.0, GPL-3.0, LGPL-3.0, Apache-2.0, MIT — against the DKP OS manifesto
(free distribution, open source, no paid editions, derivatives stay open).

## 2. Combination rules (verified against GPL FAQ / license texts)

**One-way compatibility rule:** a combined work can only be distributed
under a license that satisfies ALL its parts. GPL-3.0 and AGPL-3.0 are
one-way compatible (you may include GPL-3.0 code in an AGPL-3.0 project;
the aggregate becomes AGPL-3.0). The reverse is NOT allowed: AGPL code
cannot be relicensed into a GPL-3.0-only project. Apache-2.0 and MIT/BSD
code can flow into GPL-3.0/AGPL-3.0/LGPL-3.0 projects. MPL-2.0 and
LGPL-3.0 code can be included in GPL projects (file-level boundary kept).
EPL, CDDL (LibRaw's option) combine with GPL-3.0 only via dual-license
bridges — LibRaw solves this by offering LGPL-2.1 OR CDDL choice; pick
LGPL-2.1 for DKP OS.

**Critical asymmetry for DKP OS:** if ANY core component is AGPL-only
(JUCE's free tier, PyMuPDF), the whole combined work must be distributable
under AGPL-3.0 — which is compatible with the manifesto, but forecloses a
future proprietary edition. GPL-3.0-only components (x264/x265 inside
ffmpeg builds, Ardour, GIMP, Krita, Inkscape, darktable, Natron, Synfig,
KiCad, FreeCAD — wait, FreeCAD is LGPL-2.1+, see table) force GPL-3.0+ as
the aggregate floor. LGPL-3.0 as the *project* license does NOT allow
statically absorbing GPL-only components — LGPL project license is only
viable if GPL components stay as separate processes.

## 3. Linking vs process boundaries — what actually matters

| Usage mode | GPL-3.0 component | AGPL-3.0 component | LGPL-2.1/3.0 component |
|---|---|---|---|
| Static link into DKP Core | DKP Core must be GPL-3.0+ | must be AGPL-3.0 | LGPL duties (relinking possibility); Core stays any license |
| Dynamic link | DKP Core must be GPL-3.0+ (FSF view) | must be AGPL-3.0 | fine, any license, LGPL notice duties |
| Separate process, DKP spawns it, IPC | DKP Core may stay non-GPL (GPL applies to the component itself) | same — process boundary avoids derivative-work claim; **but "not all obligations vanish": shipping them together in one installer makes the aggregate a "collective work" — each keeps its license, source for GPL parts must be offered** | fine |
| Modify the component's source | modified component stays GPL/AGPL/LGPL; changes published when distributing | idem + network-use clause (AGPL) triggers source offer even for SaaS use | idem |
| Unmodified co-distribution | offer source / written offer for GPL parts; keep license texts and notices | idem | idem |

**Explicitly NOT claimed here:** that running an engine as a separate
process "launders" it. It avoids the derivative-work (linking) claim, but
co-distribution obligations (source offer, license texts, no additional
restrictions) remain. AGPL's §13 network clause additionally applies to
AGPL parts themselves if users interact with them over a network — for a
local desktop app this normally does not trigger, but the AI Hub's
networked agent architecture should be reviewed once AGPL components sit
in that path.

**Also NOT claimed:** AGPL-3.0 is NOT automatically compatible with every
GPL component regardless of version. GPL-2.0-only components are
incompatible with GPL-3.0/AGPL-3.0 (no "or later" clause → cannot combine
for distribution at all, unless the component offers a GPL-3.0 exception).
Known GPL-2.0-only items on DKP's radar: none of the researched engines so
far are GPL-2.0-only (Ardour, Krita, Inkscape, Natron, KiCad are
"GPL-2.0+/3.0+" or GPL-3.0+; potrace is GPL-2.0-or-later — compatible).
Watch for GPL-2.0-only libs in ffmpeg's optional deps (e.g. old x264
interfaces are GPL-2.0+; fine).

## 4. Engine-by-engine conflict map

| Engine | License | Problem if DKP OS = AGPL-3.0 | = GPL-3.0 | = LGPL-3.0 | = Apache/MIT |
|---|---|---|---|---|---|
| FFmpeg (LGPL build) | LGPL-2.1+ | none | none | none | none (keep LGPL notices) |
| FFmpeg (GPL build incl. libx264/x265) | GPL-2.0+ | none | none | **CONFLICT** (GPL part cannot live in LGPL aggregate) → ship GPL build as separate process, LGPL build embedded | **CONFLICT if linked**; separate process OK |
| GStreamer / MLT / GEGL / Cairo / OCCT / FluidSynth / PortAudio | LGPL | none | none | none | none (notices) |
| Blender / bpy | GPL-3.0 (bpy) | none | none | **CONFLICT if in-process** → bpy worker subprocess | **CONFLICT if in-process** → subprocess |
| Ardour, GIMP, Krita, Inkscape, darktable, Synfig, KiCad, Natron, Kdenlive, potrace, OpenSCAD, CalculiX, LibreCAD, Gmsh, SageMath, GNU Octave, Godot-forks, LibreOffice(LGPL-3+/MPL) | GPL-2.0+/3.0 (LibreOffice LGPL-3+/MPL-2.0) | none (process or AGPL aggregate) | none | subprocess only | subprocess only |
| JUCE (free tier) | **AGPL-3.0** | none | **CONFLICT** (AGPL cannot go into GPL-3.0 aggregate) | **CONFLICT** | **CONFLICT** → commercial license or avoid |
| Tracktion Engine | GPL-3.0+ OR commercial | none | none | subprocess | commercial or subprocess |
| Rubber Band | GPL-2.0+ OR commercial | none | none | subprocess | commercial or subprocess |
| PyMuPDF | **AGPL-3.0** | none | **CONFLICT if linked** | **CONFLICT** | **CONFLICT** → replace (pdfium: Apache-2.0/BSD; pypdf: BSD; QtPdf: LGPL/GPL/commercial) |
| OpenUSD, OpenSubdiv, MaterialX, OTIO, OCIO, OIIO, OpenFX | Apache-2.0 / BSD | none | none | none | none |
| Assimp, OpenImageIO, Skia, Cairo, PortAudio, PipeWire, VST3 SDK, CLAP, Little CMS, OpenCV, NumPy/SciPy (BSD), Polars/DuckDB/Arrow/pyarrow (MIT/Apache), Jupyter | BSD / MIT / Apache | none | none | none | none |
| OpenVDB | MPL-2.0 | file-level copyleft kept | fine | fine | fine |
| ImageMagick | ImageMagick License | none (GPLv3-compatible, keep notices) | none | none (it is not pure LGPL — verify aggregate rules; acceptable) | keep notices |
| LibreOffice | LGPL-3.0+ OR MPL-2.0 | none | none | none | none |

**pyopenvdb (MPL-2.0) and LibRaw (LGPL OR CDDL → choose LGPL)** present no
conflict under any candidate license when kept at file-level boundaries.

## 5. The three viable strategies

**A. AGPL-3.0 everywhere (strongest manifesto fit).** Everything researched
except JUCE-composites and PyMuPDF resolves trivially; even those resolve
because AGPL is the top of the compatibility lattice. Blender bpy may run
in-process. Cost: proprietary forks are impossible — which the manifesto
explicitly wants ("сохранение открытости производных разработок").
AGPL-3.0 is the recommendation of this research, decision reserved to the
founder.

**B. GPL-3.0.** Compatible with nearly everything EXCEPT AGPL components:
PyMuPDF must be replaced or isolated (process isolation does NOT remove the
linking question for a Python import — PyMuPDF as an imported module is a
derivative), JUCE free tier unusable, Tracktion/Rubber Band fine (GPL side).
Loses AGPL's SaaS-protection clause: someone could host DKP OS as a network
service without sharing changes.

**C. LGPL-3.0 / Apache-2.0.** Only viable if every GPL/AGPL engine stays a
separate process and DKP Core links only LGPL/permissive libs. This fights
the architecture: in-process bpy (Prototype B) and embedded MLT/GEGL become
unavailable; performance-critical shm integration gets legally fragile.
Not recommended given the manifesto's indifference to proprietary
re-licensing.

## 6. AI-usage restrictions on upstream contribution

The task asked to check "ограничения использования ИИ при работе с исходным
кодом и отправке изменений upstream": verified this session —
**none of the researched projects state AI-generated-code bans in their
contribution guidelines** (checked where accessible: Blender, GStreamer,
FFmpeg contribution pages reachable had no such clause; several projects'
CLA/process pages timed out — UNVERIFIED for: Ardour, JUCE, Tracktion,
FreeCAD, KiCad). Emerging norms (e.g., DCO sign-off = human authorship
attestation) mean DKP contributors should keep human review of any
upstream-bound patch. Flag for the coordinator: re-verify per-project
before first upstream PR.

## 7. Unverified items

Exact SPDX for ~10 engines marked "unverified" in ENGINE_REGISTRY.xlsx
(GIMP, Krita, Inkscape, darktable, Natron, Synfig, KiCad, OpenToonz,
Glaxnimate, SageMath) — widely documented but license pages were not
fetched this session due to rate limits; re-verify before any legal filing
of the license matrix into the main repo.
