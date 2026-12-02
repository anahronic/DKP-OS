# License Compatibility Map — DKP-RD-001-R2 (post-decision revision)

**Project license DECIDED by the founder: AGPL-3.0-or-later (R2 review §1).**
**Status: research input. Not legal advice. Per-dependency and
per-distribution verification remains a separate obligation — the project
license does NOT automatically clear every dependency or every build.**

R1's three-layer model (component license / combined work / mere
aggregation), the GPL qualifier matrix, the verbatim AGPL-3.0 §13 and
GPL-3.0 §14 quotes and the archived license texts (license_data/, 58
files + VERIFICATION_LOG.md) remain valid and are carried over
unchanged. This revision re-frames everything around the DECIDED license
and records the R2-specific rules.

## 1. What AGPL-3.0-or-later as the DKP OS license means now

- "or-later" lets future relicensing to AGPL-4.0+ if the FSF publishes
  one, without re-clearing every contributor.
- Combined works (Layer B): the core may absorb GPL-3.0 works (AGPL §13
  para 2, verified verbatim in R1), GPL-2.0-or-later works (via their
  "or later" grant), LGPL libraries (LGPL conditions), and
  Apache/MIT/BSD/MPL parts.
- It may NOT absorb GPL-2.0-only code — currently the single risk item
  is **CalculiX** (source headers say "version 2" without an or-later
  grant; treat as GPL-2.0-only until upstream clarifies).
- Per the coordinator's R2 decision: **no direct integration of the
  potentially GPL-2.0-only code into the AGPL core**. A separate process
  is an ARCHITECTURE option, not an automatic licensing solution: merely
  running a GPL-2.0-only program as a subprocess keeps the programs
  independent (mere aggregation, Layer C), but that conclusion must be
  confirmed for the actual integration shape (no shared state beyond
  CLI/files, no linking, no combined presentation as one product) before
  shipping. Registry verdict: RESTRICTED.
- Network deployments (§13 para 1): users interacting remotely with the
  modified AGPL work must be offered the Corresponding Source. Desktop
  use does not trigger this; a hosted DKP service would. Since DKP OS is
  a desktop OS-type product today, the practical near-term obligation is
  source availability for the AGPL parts on distribution.

## 2. Per-dependency verification obligations (decided ≠ auto-cleared)

| Dependency shape | Obligation at each distribution | Registry verdicts affected |
|---|---|---|
| FFmpeg build | license follows BUILD FLAGS: default LGPL-2.1+; --enable-gpl → GPL-2.0+; --enable-nonfree (e.g. libfdk-aac) → NOT redistributable. Pin and record the build config per platform | FFmpeg: OK-link (LGPL build); per-build check REQUIRED |
| libmpv build | default GPL-2.0+ build makes a linked host GPL-2.0+ (acceptable for AGPL core via or-later→GPL-3.0→§13 para 2 chain, but messy); prefer the LGPL build | libmpv: OK-link with LGPL build |
| GEGL | core LGPL-3.0 (linkable) vs plugin set GPL-3.0+ (separate unit — do not assume the whole tarball is LGPL) | GEGL: OK-link core |
| LibRaw, Cairo, Potrace (dual-licensed) | choose and document ONE side of the dual license per distribution | OK-link (chosen side) |
| ImageMagick | keep notices, license text, no-endorsement-marks clause | OK (conditions) |
| OpenUSD / OpenSubdiv | modified Apache-2.0: keep NOTICE files | OK-link |
| VST3 SDK / Little CMS / Cairo texts | raw license texts UNVERIFIED from this sandbox (R1 §7 list) — re-verify before legal reliance | OK-pending-verify |
| JUCE free tier, PyMuPDF | ARE AGPL-3.0 — compatible with the decided license at Layer B, BUT they then remain AGPL components with §13 duties of their own; commercial tiers exist (analysis allowed, purchase NOT authorized) | OK only under AGPL combined work |
| Blender source vs bpy wheel | different artifacts (GPL-2.0+ vs GPL-3.0); both absorbable; worker-process model makes the distinction moot for the host | OK |

Machine-readable per-engine verdicts: ENGINE_REGISTRY.xlsx column
"License vs AGPL-3.0-or-later core (R2 verdict)" — 63 OK, 1 RESTRICTED
(CalculiX), 9 entries carrying explicit re-verify/UNVERIFIED mentions.

## 3. AGPL-3.0-only vs AGPL-3.0-or-later in dependencies

Dependencies that are AGPL-3.0-**only** (no or-later) can still be
combined into the DKP OS core (both are AGPL-3.0), but they cap that
part at exactly AGPL-3.0: the project could not later relicense the
whole to AGPL-4.0+ without replacing those parts. Currently identified:
JUCE free tier (AGPL-3.0), PyMuPDF (AGPL-3.0). Recorded so the founder's
future relicensing options are visible.

## 4. Upstream AI-patch policies (unchanged from R1, still valid)

KDE projects: disclose AI tools in merge requests; no tool as copyright
holder ("Copyright can only be held by humans"); the submitter owns the
change. FFmpeg/Godot/KiCad/Inkscape: no AI-specific clauses found.
Blender/GIMP/Ardour: UNVERIFIED (pages unreachable). DKP process rule:
human review + authorship sign-off on every upstream-bound patch;
disclose where required.

## 5. Commercial licenses — analysis allowed, purchases not authorized

Per the R2 decision, the following ANALYSIS-ONLY table is maintained
(no purchases, no mandatory paid dependencies; all have usable
GPL/AGPL/other free sides):

| Component | Free side | Commercial side | Analysis notes |
|---|---|---|---|
| JUCE | AGPL-3.0 | tiered (Industria/Enterprise) | tier features, pricing model, upgrade terms |
| Tracktion Engine | GPL-3.0-or-later | tiered | same |
| Rubber Band | GPL-2.0-or-later | commercial + "commercial-lite" boundary | same |
| Potrace | GPL-2.0-or-later | commercial | same |

No analysis has been performed yet (out of R2 scope); this table records
that the activity is authorized and what its subjects are.

## 6. Corrections and carry-over

- Carried over unchanged from R1 (see R1 CHANGE_REPORT §1): the
  three-layer model; MLT=LGPL-2.1 and GEGL core=LGPL-3.0 corrections;
  Inkscape=GPL-2.0-or-later correction; Blender source vs bpy wheel
  split; GPL-2.0-only vs or-later matrix; AGPL §13 / GPL §14 verbatim
  quotes; 58 archived license texts.
- Changed in R2: framing around the DECIDED license; CalculiX rule
  (RESTRICTED, subprocess ≠ licensing solution); Natron research
  deferred to Phase 5; commercial-analysis-authorized table; explicit
  per-build verification obligations (FFmpeg flags, libmpv build, GEGL
  units, dual-license choices).
- Still UNVERIFIED (re-verify on the Windows machine / before legal
  filing): VST3 SDK MIT raw text, Little CMS MIT text, Cairo dual
  license text, OpenSubdiv license text, SageMath text, Ardour/Natron/
  LibreCAD per-file or-later status, CalculiX "version 2" or-later
  status, Blender/GIMP/Ardour AI policies.
