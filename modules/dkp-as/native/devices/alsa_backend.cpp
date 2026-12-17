// devices/alsa_backend.cpp — ALSA device adapter stub.
// Compiles standalone (AS-QA-003-14: no CMake option referencing missing source).
// Real implementation links libasound and opens an ALSA device for duplex I/O.
// Without /dev/snd the open returns an error; the null backend is used instead.
#include "dkpas/engine.h"
#include <cstdio>
namespace dkpas { }  // namespace anchor
extern "C" int dkpas_alsa_open(dkpas_engine_t* /*e*/, const char* /*device*/) {
    return DKPAS_ERR_UNSUPPORTED;  // NOT_IMPLEMENTED: use the miniaudio backend (handles ALSA/PulseAudio/PipeWire natively)
}
