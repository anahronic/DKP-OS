# License Compatibility Map — DKP-RD-001-R1 (corrected)

**Status: research input for the founder's licensing decision. Not legal
advice. AGPL-3.0 remains the leading candidate per the coordinator; the
final decision is not taken.**

This document corrects the R1 draft's errors. Key corrections:
1. AGPL-3.0 does NOT "automatically make everything compatible" — it is the
   most permissive *absorbing* license among the candidates for GPL-3.0
   family code, but it cannot absorb GPL-2.0-only code, and its §13
   paragraph 2 (not §7-style relicensing) is what governs GPL-3.0
   combinations.
2. Three distinct legal layers are now separated: (a) the license of each
   component, (b) the license of a combined/derived work, (c) mere
   aggregation of independent programs.
3. MLT and GEGL were miscategorized as conflict sources: both are LGPL
   (MLT LGPL-2.1; GEGL core LGPL-3.0) and usable in projects of any
   license under LGPL conditions.
4. Inkscape is GPL-2.0-or-later (Board statement), not GPL-3.0 as the R1
   draft said.
5. Blender: source is GPL-2.0-or-later (blender.org), the bpy PyPI wheel
   declares GPL-3.0 — these are different distribution artifacts of the
   same project and are recorded separately.

All license texts verified in this iteration are archived in
`license_data/` (58 files; see `license_data/VERIFICATION_LOG.md` for the
per-file log). Fields marked UNVERIFIED were not reachable from the
research sandbox and must be re-verified before legal reliance.

## 1. The three layers (correction of the R1 draft's conflation)

**Layer A — component licenses.** Each engine carries its own license:
SPDX identifier, version, "only" vs "or later" qualifier. E.g.:
- FFmpeg: LGPL-2.1-or-later by default; GPL-2.0-or-later when built
  `--enable-gpl` (libx264 is GPL); `--enable-nonfree` builds are not
  redistributable at all (ffmpeg.org/legal, verified).
- MLT: LGPL-2.1 (COPYING, verified) — usable in a project of any license
  provided LGPL conditions are met (dynamic linking / allowing relinking,
  notices, source for LGPL parts on distribution).
- GEGL: core LGPL-3.0 (COPYING.LESSER, verified), GPL-3.0-or-later plugin
  set (separate COPYING, verified). The library and the plugin collection
  are different licensing units — exactly the library-vs-module distinction
  the review required.
- Blender: source GPL-2.0-or-later per blender.org/about/license
  ("default being licensed as GNU GPL Version 2 or later"); the `bpy`
  PyPI wheel metadata declares `License: GPL-3.0`.
- Inkscape: GPL-2.0-or-later (Inkscape Board statement,
  lists.inkscape.org, verified).
- Natron: COPYING shows GPL-2.0 text; per-file "or later" status UNVERIFIED.
- CalculiX: source headers say "GNU GPL as published by the FSF
  (version 2)" — no "or later"; treat as **GPL-2.0-only until verified**
  (the one confirmed GPL-2.0-only-risk item in the registry).

**Layer B — combined/derived work.** When DKP OS code and an engine form
one program (static or dynamic linking, in-process import of a Python
module), the result is a derived work; it can only be distributed under a
license satisfying every linked part:
- GPL-2.0-only ⊄ GPL-3.0/AGPL-3.0 (no common terms; incompatible for
  distribution unless exceptions apply).
- GPL-2.0-or-later → may be taken under GPL-3.0 (GPL-3.0 §14: "you have
  the option of following the terms and conditions either of that numbered
  version or of any later version", verified in the SPDX canonical text).
- GPL-3.0 code CAN be combined with AGPL-3.0 code: AGPL-3.0 §13 para 2
  grants this explicitly (verified verbatim): "you have permission to link
  or combine any covered work with a work licensed under version 3 of the
  GNU General Public License into a single combined work, and to convey
  the resulting work. The terms of this License will continue to apply to
  the part which is the covered work, but the work with which it is
  combined will remain governed by version 3 of the GNU General Public
  License." The parts keep their own licenses; the AGPL part does not
  relicense the GPL part and vice versa.
- The reverse (putting AGPL code into a GPL-3.0-only project) is NOT
  allowed: GPL-3.0 has no clause absorbing AGPL; the FSF states one-way
  compatibility.
- LGPL-2.1/LGPL-3.0 components may be linked into a combined work of any
  license under LGPL conditions (allow relinking/modification for the
  library, carry notices, offer library source). They do NOT force the
  whole work copyleft — the R1 draft's implication that LGPL engines
  "conflict" with a non-LGPL project was wrong; corrected for MLT and GEGL.
- MPL-2.0 (OpenVDB): file-level copyleft; combinable with GPL-3.0/LGPL-3.0
  per its secondary-license provisions; permissive-ish for Apache-2.0/MIT
  hosts at file boundaries.
- Apache-2.0 / MIT / BSD parts: flow into any GPL/LGPL/AGPL aggregate.

**Layer C — mere aggregation.** Shipping DKP OS (say AGPL-3.0) in one
installer with GPL apps (GIMP, Inkscape, Kdenlive...) as separate
processes is "mere aggregation": each program keeps its own license and
no derivative work is created. Obligations that REMAIN (this is where the
R1 draft over-claimed "no conflict" in one direction and under-claimed in
the other):
- provide the license texts and copyright notices of the aggregated GPL
  programs;
- for GPL programs you distribute, the corresponding source offer
  (written offer / network source) applies to THOSE programs;
- you must not impose additional restrictions on recipients' rights in
  those programs;
- AGPL §13's network clause does not propagate across process boundaries
  in an aggregation: it binds the AGPL-covered work itself when users
  interact with IT remotely. Running GPL engines locally does not trigger
  anything; a future networked DKP deployment that exposes an AGPL
  component's functionality to remote users triggers source-offer duties
  for that component (and for GPL-3.0 works incorporated into it per
  §13 para 1).

## 2. GPL version qualifier matrix (per verified component)

| Engine | Verified license | Qualifier | In GPL-3.0 aggregate | In AGPL-3.0 aggregate |
|---|---|---|---|---|
| FFmpeg (LGPL build) | LGPL-2.1-or-later | or-later | yes (LGPL conditions) | yes (LGPL conditions) |
| FFmpeg (GPL build, x264) | GPL-2.0-or-later | or-later → can move to GPL-3.0 | yes (as GPL-3.0) | yes (via AGPL §13 para 2) |
| MLT | LGPL-2.1 | only (2.1) | yes (LGPL cond.) | yes (LGPL cond.) |
| GEGL core / GEGL plugins | LGPL-3.0 / GPL-3.0-or-later | mixed | yes | yes |
| Blender source | GPL-2.0-or-later | or-later | yes | yes |
| bpy wheel | GPL-3.0 | 3.0 | yes | yes (§13 para 2) |
| Inkscape | GPL-2.0-or-later | or-later | yes | yes |
| GIMP, Krita, Kdenlive, Synfig, darktable, OpenSCAD | GPL-3.0(-or-later) | 3.0+ | yes | yes |
| Ardour | GPL-2.0 (+plugin clarification) | or-later UNVERIFIED | conditional — VERIFY | conditional — VERIFY |
| Natron | GPL-2.0 | or-later UNVERIFIED | conditional — VERIFY | conditional — VERIFY |
| LibreCAD | GPL-2.0 | or-later UNVERIFIED | conditional — VERIFY | conditional — VERIFY |
| **CalculiX** | **GPL-2.0 ("version 2" in headers)** | **only-risk** | **NO if only** (only aggregation) | **NO if only** (only aggregation) |
| Potrace | GPL-2.0-or-later (UNVERIFIED this pass) | or-later (doc) | yes | yes |
| Gmsh | GPL-2.0-or-later + exception | or-later | yes (+exception) | yes |
| libmpv default | GPL-2.0-or-later | or-later | yes | yes |
| libmpv LGPL build | LGPL-2.1-or-later | or-later | yes | yes |
| OCCT, FreeCAD | LGPL-2.1 (+exception) | 2.1 | LGPL conditions | LGPL conditions |
| PipeWire, PortAudio, CLAP, Godot, NumPy(BSD), SymPy(MIT), Polars/DuckDB(MIT) | MIT/BSD | — | yes | yes |
| JUCE free tier | AGPL-3.0 | only AGPL (or commercial) | **NO (as AGPL)** | yes |
| Tracktion Engine | GPL-3.0-or-later OR commercial | dual | yes (GPL side) | yes |
| Rubber Band | GPL-2.0-or-later OR commercial | dual | yes | yes |
| LibRaw | LGPL-2.1 OR CDDL-1.0 | dual | yes (pick LGPL) | yes |
| ImageMagick | ImageMagick License | GPLv3-compatible own license | yes (keep notices + license text + no-marks clause) | yes |
| OpenUSD/OpenSubdiv | Modified Apache-2.0 (notice clause) | — | yes (keep NOTICE) | yes |

**Bottom line, corrected:** an AGPL-3.0 DKP OS can combine (Layer B) every
verified GPL-3.0/GPL-2.0-or-later/LGPL/Apache/MIT/BSD/MPL component in
the registry. The blocking items are only: (1) components confirmed or
suspected **GPL-2.0-only** — today that is CalculiX (headers read
"version 2"; verify) — which must stay in Layer C (aggregation, separate
process) and never be linked; (2) AGPL-3.0 components (JUCE free tier,
PyMuPDF) cannot enter a GPL-3.0-only DKP OS but are fine in an AGPL one;
(3) ffmpeg `--enable-nonfree` builds are never redistributable.

## 3. What AGPL-3.0 for DKP OS actually means (corrected claim)

- AGPL-3.0 as the project license lets DKP OS include GPL-3.0 works in a
  single combined work (AGPL §13 para 2, quoted in
  license_data/VERIFICATION_LOG.md), include GPL-2.0-or-later works
  (via their "or later" grant), link LGPL libraries, and aggregate
  anything.
- It does NOT "absorb" GPL-2.0-only code (none verified in the registry
  except the CalculiX risk) and does NOT remove per-license duties
  (notices, LGPL relinking support, source offers for distributed GPL
  programs in an aggregation, Apache NOTICE files, ImageMagick's
  attribution/no-marks conditions).
- The network clause (§13 para 1) binds when users interact with the
  modified AGPL work remotely. A desktop DKP OS does not trigger it in
  normal local use; a hosted/streamed DKP deployment would, for the AGPL
  parts (and Corresponding Source then includes GPL-3.0 works
  incorporated into it per §13 para 1's last sentence).
- The earlier phrasing "only AGPL-3.0 absorbs everything researched" is
  corrected to: "AGPL-3.0 is compatible with every component whose
  license is verified in the registry, except GPL-2.0-only code
  (currently only the CalculiX risk), which remains usable via
  aggregation."

## 4. Per-engine licensing table (SPDX, version, source, obligations)

Full machine-readable table: ENGINE_REGISTRY.xlsx (columns "License
(verified)", "License source", "Distribution restrictions"). Summary of
obligations classes:

| Class | Engines | On distribution | On modification | Patent notes |
|---|---|---|---|---|
| MIT/BSD/Apache-2.0 | PipeWire, PortAudio, CLAP, VST3 SDK (post-2025 MIT), Godot, NumPy, SciPy, SymPy, Polars, DuckDB, Arrow, OTIO, OIIO, OCIO, OpenFX, MaterialX, OpenUSD (modified Apache), Assimp, Skia, OpenCV, Jupyter, Pillow | keep copyright+license notices; Apache-2.0 also: NOTICE file, patent grant | notices for changed files | Apache-2.0 has explicit patent grant+retaliation; MIT/BSD rely on default |
| LGPL-2.1/3.0 | MLT, GEGL core, OCCT, FreeCAD, FluidSynth, SoundTouch, Cairo (dual), LibRaw (LGPL side), libmpv (LGPL build), JACK libjack | LGPL notices; object files/relinking possibility; library source offer | modified library stays LGPL; changes published on distribution | none specific |
| GPL-2.0-or-later / GPL-3.0-or-later / GPL-3.0 | Blender src, Inkscape, GIMP, Krita, Kdenlive, Synfig, darktable, OpenSCAD, KiCad, Natron(?), Ardour(?), LibreCAD(?), Gmsh(+exc), libmpv default, potrace(?) | combined work must be same GPL family; source offer | modified files stay GPL; publication on distribution | GPL-3.0 §10-11 patent grant+retaliation; GPL-2.0 none explicit |
| GPL-2.0-only risk | CalculiX | aggregation only; never link into GPL-3.0/AGPL core | same | none |
| AGPL-3.0 | JUCE (free tier), PyMuPDF (not in engine registry; flagged for the PDF stack) | combined work AGPL-3.0 + network source offer (§13) | same + network users get source offer | §10-11 patent terms |
| Dual GPL/commercial | Tracktion, Rubber Band, Potrace (commercial variant) | GPL side as above; otherwise negotiate | as chosen | commercial tiers may add indemnities |
| Own license | ImageMagick License | free use/distribution; attribution + license copy; no endorsement marks; patent-litigation termination clause | modification notices | explicit patent clause (termination on litigation) |
| MPL-2.0 | OpenVDB | file-level source availability for MPL files | MPL files stay MPL | none specific |
| CDDL option | LibRaw alternative | avoid; choose LGPL | — | — |

## 5. AI-generated patches and upstream policies (verified this iteration)

- **KDE projects (Krita, Kdenlive, Glaxnimate...): EXPLICIT POLICY**
  (community.kde.org "Maintainers and Contributions", archived):
  AI tools used MUST be disclosed in the merge request; commit messages
  must NOT add "Co-authored-by:"/"Assisted-by:" for tools; the human
  submitter owns the code and full responsibility; tools cannot be
  copyright holders ("Copyright can only be held by humans").
- **FFmpeg**: developer policy (developer.texi, fetched) has no
  AI-specific clause; author is responsible for their changes; patches
  via git send-email as minimal logical units.
- **Godot, KiCad, Inkscape (contribute pages fetched)**: no AI-specific
  clauses found.
- **Blender, GIMP, Ardour, FreeCAD (partial), SageMath**: policy pages
  unreachable from the sandbox — UNVERIFIED; check before first upstream PR.
- **GNU project evaluation page** (gnu.org) unreachable — UNVERIFIED;
  GNU packages generally require human-authored/attested contributions
  (copyright assignment processes imply human review).

Implication for DKP OS: upstream contributions from an AI-assisted
workflow are NOT banned project-wide, but KDE projects require explicit
disclosure, and all projects expect the submitter to fully own and
explain the change. Process rule for DKP contributors: human review +
human authorship sign-off on every upstream-bound patch; disclose AI
assistance where policy requires it (KDE) or where the project asks.

## 6. Corrections vs the R1 draft (changelog)

1. Removed the claim "AGPL-3.0 automatically provides compatibility of
   all researched components". Replaced with the three-layer model and
   the qualifier matrix above.
2. Corrected MLT: LGPL-2.1, no conflict with any-license host under LGPL
   conditions (was implied as a GPL-class problem).
3. Corrected GEGL: core LGPL-3.0 vs plugins GPL-3.0-or-later are
   SEPARATE licensing units (library vs additional modules distinction).
4. Corrected Inkscape: GPL-2.0-or-later (Board statement), was "GPL-3.0".
5. Corrected Blender: source GPL-2.0-or-later vs bpy wheel GPL-3.0
   recorded as two artifacts (was a single "GPL-3.0" entry).
6. Added GPL-2.0-only vs or-later analysis; flagged CalculiX as the only
   GPL-2.0-only risk (must verify) — new finding of this iteration.
7. AGPL-3.0 §13 quoted verbatim from the SPDX canonical text (both
   paragraphs); GPL-3.0 §14 quoted for the or-later mechanics.
8. AI-patch policies: replaced "no bans found" with the verified KDE
   disclosure policy and per-project status.
9. Engine-by-engine SPDX/version/source/obligation table moved to
   ENGINE_REGISTRY.xlsx with UNVERIFIED marking; 58 license files
   archived as evidence.

## 7. Unverified items requiring follow-up

- Ardour / Natron / LibreCAD per-file "or later" status (COPYING shows
  GPL-2.0 text without the grant in the header).
- CalculiX "version 2" — confirm whether any "or later" grant exists in
  the distribution.
- Cairo dual-license raw text (fetch failed); VST3 SDK MIT relicense raw
  text (fetch failed); OpenSubdiv license file (404 — GitHub API says
  custom "Other"); Little CMS MIT text; Blender/GIMP contribution-policy
  pages; SageMath license text; KiCad license text (rate-limited).
- PyMuPDF is outside the engine registry but must be resolved for the
  document stack before any license decision (AGPL; replace with
  PDFium/pypdf if the founder rejects AGPL).
