# Audio Quality Report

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
