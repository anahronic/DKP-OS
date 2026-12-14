# License Matrix (AS-LIC)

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
