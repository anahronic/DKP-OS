# User Guide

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
dkp-as render --project ./song.dkpas --output ./master.wav \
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
