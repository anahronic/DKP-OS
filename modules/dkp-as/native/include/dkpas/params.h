/* dkpas/params.h — stable parameter ids of the native processors (DKP-DEV-011-R1).
 * Mirrored by dkpas/native_params.py; a test checks both lists. Values are physical units unless noted. */
#pragma once

/* "gain" / "strip" / "send": track strip, send and legacy gain node */
enum {
    DKPAS_P_GAIN = 0,        /* linear amplitude 0..16 (sample-accurate automation) */
    DKPAS_P_PAN = 1,         /* -1..+1 (sample-accurate) */
    DKPAS_P_PAN_LAW = 2,     /* 1 = constant power also at centre (track law, -3 dB), 0 = unity at centre */
    DKPAS_P_MUTE = 3,        /* 0/1 (step, sample-accurate, de-clicked) */
    DKPAS_P_POLARITY = 4,    /* 0/1 */
    DKPAS_P_TRIM = 5,        /* linear 0..16, input trim */
    DKPAS_P_MONO = 6,        /* 0/1, sum to mono before pan */
    DKPAS_P_WIDTH = 7        /* 0..2 stereo width (1 = unchanged) */
};

/* "input": engine input routing */
enum { DKPAS_P_INPUT_FIRST = 0, DKPAS_P_INPUT_COUNT = 1 /* 1 = mono (copied to both sides), 2 = stereo */ };

/* "osc" (legacy) */
enum { DKPAS_P_OSC_FREQ = 0, DKPAS_P_OSC_WAVE = 1, DKPAS_P_OSC_LEVEL = 2 };

/* "metronome" */
enum { DKPAS_P_MET_LEVEL = 0, DKPAS_P_MET_ENABLED = 1 };

/* FX-02 "fx.eq": 4 bands + HP + LP. Band k (0..3) uses ids 10+k*4 .. 13+k*4. */
enum {
    DKPAS_P_EQ_HP_ON = 0, DKPAS_P_EQ_HP_FREQ = 1, DKPAS_P_EQ_LP_ON = 2, DKPAS_P_EQ_LP_FREQ = 3,
    DKPAS_P_EQ_OUT = 4,      /* output gain dB */
    DKPAS_P_EQ_HP_Q = 5, DKPAS_P_EQ_LP_Q = 6,
    DKPAS_P_EQ_BAND0 = 10    /* +0 type (0 bell, 1 low shelf, 2 high shelf, 3 off), +1 freq Hz, +2 gain dB, +3 Q */
};

/* FX-03 "fx.comp" and FX-05 "fx.gate" */
enum {
    DKPAS_P_DYN_THRESHOLD = 0,   /* dBFS */
    DKPAS_P_DYN_RATIO = 1,       /* >= 1 (compressor), expander ratio (gate) */
    DKPAS_P_DYN_ATTACK = 2,      /* ms */
    DKPAS_P_DYN_RELEASE = 3,     /* ms */
    DKPAS_P_DYN_MAKEUP = 4,      /* dB (compressor) */
    DKPAS_P_DYN_KNEE = 5,        /* dB (compressor) */
    DKPAS_P_DYN_SIDECHAIN = 6,   /* 0/1: detect on the sidechain bus */
    DKPAS_P_DYN_HOLD = 7,        /* ms (gate) */
    DKPAS_P_DYN_RANGE = 8,       /* dB attenuation when closed (gate), e.g. -80 */
    DKPAS_P_DYN_HYST = 9,        /* dB hysteresis (gate) */
    DKPAS_P_DYN_MIX = 10         /* 0..1 wet (parallel compression) */
};

/* FX-04 "fx.limiter" */
enum {
    DKPAS_P_LIM_CEILING = 0,     /* dBFS (sample peak) or dBTP when true peak is on */
    DKPAS_P_LIM_RELEASE = 1,     /* ms */
    DKPAS_P_LIM_LOOKAHEAD = 2,   /* ms (reported as latency) */
    DKPAS_P_LIM_TRUE_PEAK = 3,   /* 0/1: 4x oversampled detection (ITU-R BS.1770-4 Annex 2) */
    DKPAS_P_LIM_INPUT = 4        /* input gain dB */
};

/* FX-06 "fx.delay" */
enum {
    DKPAS_P_DLY_TIME_MS = 0, DKPAS_P_DLY_FEEDBACK = 1 /* 0..0.98 */, DKPAS_P_DLY_MIX = 2, DKPAS_P_DLY_SYNC = 3,
    DKPAS_P_DLY_BEATS = 4 /* delay in beats when synced */, DKPAS_P_DLY_PINGPONG = 5, DKPAS_P_DLY_DAMP_HZ = 6
};

/* FX-07 "fx.reverb" */
enum {
    DKPAS_P_REV_DECAY = 0 /* RT60 s */, DKPAS_P_REV_PREDELAY = 1 /* ms */, DKPAS_P_REV_DAMP = 2 /* 0..1 */,
    DKPAS_P_REV_MIX = 3, DKPAS_P_REV_SIZE = 4 /* 0.3..1.5 */, DKPAS_P_REV_WIDTH = 5 /* 0..1 */
};

/* FX-08 "fx.saturator" */
enum {
    DKPAS_P_SAT_DRIVE = 0 /* dB */, DKPAS_P_SAT_OUT = 1 /* dB */, DKPAS_P_SAT_MIX = 2, DKPAS_P_SAT_MODE = 3 /* 0 tanh, 1 hard, 2 asym, 3 soft x/(1+|x|), 4 fold */,
    DKPAS_P_SAT_OVERSAMPLE = 4 /* 1 or 4 */
};

/* FX-09 "fx.chorus" */
enum {
    DKPAS_P_CHO_RATE = 0 /* Hz */, DKPAS_P_CHO_DEPTH = 1 /* ms */, DKPAS_P_CHO_DELAY = 2 /* ms */,
    DKPAS_P_CHO_FEEDBACK = 3, DKPAS_P_CHO_MIX = 4, DKPAS_P_CHO_SPREAD = 5 /* stereo phase 0..1 */
};

/* FX-10 "fx.filter" */
enum { DKPAS_P_FLT_MODE = 0 /* 0 LP, 1 HP, 2 BP, 3 notch */, DKPAS_P_FLT_CUTOFF = 1, DKPAS_P_FLT_RES = 2 /* Q */,
       DKPAS_P_FLT_LFO_RATE = 3, DKPAS_P_FLT_LFO_DEPTH = 4 /* octaves */, DKPAS_P_FLT_MIX = 5,
       DKPAS_P_FLT_DRIVE = 6 /* dB, tanh before the filter */ };

/* "fx.latency": a fixed, reported latency (test plugin TST-DELAY, hardware insert compensation) */
enum { DKPAS_P_LAT_SAMPLES = 0 };

/* FX-01 "fx.utility" uses the strip ids (GAIN, PAN, POLARITY, MONO, WIDTH). FX-11 "fx.meter" has no params. */

/* instruments: "synth" — mirrors the project model INST-SUB. Waves: 0 sine, 1 triangle, 2 saw, 3 pulse, 4 noise */
enum {
    DKPAS_P_SYN_OSC1_WAVE = 0, DKPAS_P_SYN_OSC1_OCT = 1, DKPAS_P_SYN_OSC1_DETUNE = 2 /* cents */, DKPAS_P_SYN_OSC1_MIX = 3,
    DKPAS_P_SYN_OSC2_WAVE = 4, DKPAS_P_SYN_OSC2_OCT = 5, DKPAS_P_SYN_OSC2_DETUNE = 6, DKPAS_P_SYN_OSC2_MIX = 7,
    DKPAS_P_SYN_NOISE = 8, DKPAS_P_SYN_CUTOFF = 9 /* Hz */, DKPAS_P_SYN_RES = 10 /* Q */,
    DKPAS_P_SYN_FENV = 11 /* envelope to cutoff, octaves */, DKPAS_P_SYN_A = 12, DKPAS_P_SYN_D = 13, DKPAS_P_SYN_S = 14,
    DKPAS_P_SYN_R = 15 /* seconds */, DKPAS_P_SYN_GLIDE = 16 /* s */, DKPAS_P_SYN_LFO_RATE = 17 /* Hz */,
    DKPAS_P_SYN_LFO_PITCH = 18 /* semitones */, DKPAS_P_SYN_LFO_CUTOFF = 19 /* octaves */, DKPAS_P_SYN_VEL = 20,
    DKPAS_P_SYN_LEVEL_DB = 21, DKPAS_P_SYN_PAN = 22, DKPAS_P_SYN_PW = 23, DKPAS_P_SYN_FMODE = 24 /* 0 LP 1 HP 2 BP */,
    DKPAS_P_SYN_TUNE = 25 /* A4 Hz */, DKPAS_P_SYN_POLY = 26, DKPAS_P_SYN_SPREAD = 27
};

/* "sampler" */
enum {
    DKPAS_P_SMP_ROOT = 0, DKPAS_P_SMP_START = 1 /* frames */, DKPAS_P_SMP_END = 2 /* frames, 0 = end */,
    DKPAS_P_SMP_LOOP = 3 /* 0/1 */, DKPAS_P_SMP_LOOP_START = 4, DKPAS_P_SMP_LOOP_END = 5, DKPAS_P_SMP_REVERSE = 6,
    DKPAS_P_SMP_A = 7, DKPAS_P_SMP_D = 8, DKPAS_P_SMP_S = 9, DKPAS_P_SMP_R = 10, DKPAS_P_SMP_CUTOFF = 11,
    DKPAS_P_SMP_RES = 12, DKPAS_P_SMP_TUNE = 13 /* semitones */, DKPAS_P_SMP_VEL = 14, DKPAS_P_SMP_LEVEL_DB = 15,
    DKPAS_P_SMP_POLY = 16, DKPAS_P_SMP_INTERP = 17 /* 0 nearest, 1 linear, 2 cubic */
};

/* "drumrack": pad p (0..15) uses ids p*4 .. p*4+3; 64.. global */
enum {
    DKPAS_P_PAD_LEVEL = 0 /* linear */, DKPAS_P_PAD_PAN = 1, DKPAS_P_PAD_PITCH = 2 /* semitones */,
    DKPAS_P_PAD_CHOKE = 3 /* 0 = none, 1..8 */, DKPAS_P_DRUM_BASE_NOTE = 64 /* MIDI note of pad 0 (default 36) */,
    DKPAS_P_PAD_OUT0 = 65 /* 65+p: output of pad p, 0 = main, k = aux output k-1 */,
    DKPAS_P_DRUM_LEVEL_DB = 81
};
