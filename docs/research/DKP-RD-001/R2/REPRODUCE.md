# Reproduction Instructions — DKP-RD-001-R2

## Prototype E v3 test suite

Requirements: Python 3.11+, pytest, ffmpeg + ffprobe on PATH, Pillow,
OpenCV (opencv-python-headless is fine). Everything runs in tmp dirs;
nothing outside pytest's tmp_path is written.

```bash
cd ENGINE_PROTOTYPES
python3 -m pip install pytest pillow opencv-python-headless   # if missing
python3 -m pytest test_prototype_e_v3.py -v          # full suite (~24 s)
python3 -m pytest test_prototype_e_v3.py -q          # quiet
python3 -m pytest test_prototype_e_v3.py -k "NoClobber" -v   # one group
```

Expected: **72 passed, 0 failed, 0 skipped** on Linux.
On Windows: expect failures/skips in TestKillTree (POSIX process groups)
and possibly the RSS check; that is the documented UNVERIFIED platform —
report output rather than assuming.

Reference environment of our runs: Debian 13, Python 3.12.16,
ffmpeg 7.1.5, Pillow 11.3.0, OpenCV 4.13.0, pytest 9.2, x86_64.

## Individual bug reproductions (coordinator's scenarios)

```bash
python3 repro_rd_r1_001.py   # RD-R1-001: overwrite race (progress-callback file creation)
python3 repro_rd_r1_002.py   # RD-R1-002: deep-immutability mutations
python3 repro_rd_r1_003.py   # RD-R1-003: OpenCV .dkp-tmp save failure on v2 vs fix on v3
python3 repro_rd_r1_004.py   # RD-R1-004: resize schema rejection on v2 vs fix on v3
```

Each repro script prints the v2 (buggy) behavior and the v3 (fixed)
behavior side by side with PASS/FAIL verdicts and exits non-zero if the
v3 behavior is wrong.

## Registry regeneration (optional)

```bash
# requires the R1 archive's ENGINE_INTEGRATION_MATRIX.csv in ../DKP-RD-001-R1/
python3 make_registry_r2.py   # writes ENGINE_REGISTRY.xlsx + CSV
```

## Archive layout

```
DKP-RD-001-R2.zip
├── DKP-RD-001_REPORT.md          main report (R2 revision)
├── CHANGE_REPORT.md              per-issue fix table (R1->R2)
├── TEST_RESULTS.md               72/72 evidence + limitations
├── REPRODUCE.md                  this file
├── HANDOFF.md                    handoff / open questions
├── ENGINE_ADAPTER_PROPOSAL.md    architecture (R2 revision)
├── LICENSE_COMPATIBILITY.md      license matrix (AGPL-3.0-or-later decided)
├── ENGINE_REGISTRY.xlsx          64 engines x 20 columns (R2 verdicts)
├── ENGINE_INTEGRATION_MATRIX.csv machine-readable registry
├── ENGINE_PROTOTYPES/
│   ├── prototype_e_v3.py         corrected adapter (R2)
│   ├── test_prototype_e_v3.py    72 automated tests (R2)
│   ├── repro_rd_r1_001.py … 004  per-bug reproduction scripts
│   └── (R0/R1 artifacts preserved: A_ffmpeg, B_blender, C_video,
│        D_raster, E_adapter_v0, E_adapter_v2 + its tests)
└── license_data/                 58 license texts + VERIFICATION_LOG.md (R1)
```
