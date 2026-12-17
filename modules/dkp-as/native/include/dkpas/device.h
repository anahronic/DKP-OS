// dkpas/device.h v0.5.0 — native audio device layer C ABI (Gate B).
//
// A real device backend (miniaudio) opens a physical/virtual device and drives
// dkpas_engine_process from the native callback (not a Python thread). The null
// device (mode 0) is an explicit, telemetry-marked synthetic driver using the
// SAME DSP/transport path — used when no hardware is present or for tests.
// Physical devices are opened ONLY on explicit user action; absence of a device
// is a typed DKPAS_ERR_UNSUPPORTED, never a silent fallback to a sink.
#pragma once
#include "engine.h"
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct dkpas_device_s dkpas_device_t;

// mode: 0 = null (explicit synthetic), 1 = playback, 2 = capture, 3 = duplex
enum { DKPAS_DEV_NULL = 0, DKPAS_DEV_PLAYBACK = 1, DKPAS_DEV_CAPTURE = 2, DKPAS_DEV_DUPLEX = 3 };

typedef struct {
    char id[128];
    char name[256];
    int is_input;
    int is_output;
    uint32_t min_channels;
    uint32_t max_channels;
    uint32_t min_sr;
    uint32_t max_sr;
    // DKP OS (D3, ABI 0.7.0+dkp1): appended fields
    int is_default;        // the system default device of its direction
    char backend[32];      // "wasapi", "alsa", "pulseaudio", "jack", "coreaudio", ...
} dkpas_device_info_t;

// Size of dkpas_device_info_t — bindings check it before using the struct (ABI guard).
DKPAS_API uint32_t dkpas_device_info_size(void);

// enumerate available physical devices (returns count; cap bounds the out array). Device ids are stable while
// the device stays connected: "playback:<16 hex>:<n>" / "capture:<16 hex>:<n>" (hash of the backend name and
// device name, n — ordinal among devices with the same name). DKP OS (D3): the id really selects the device.
DKPAS_API int dkpas_device_enumerate(dkpas_device_info_t* out, uint32_t cap, uint32_t* n_out);
// open a device bound to an engine. device_id NULL/"" = the default device(s) of the mode. mode selects
// null/playback/capture/duplex. Duplex with explicit devices: "<playback id>+<capture id>". An id that does not
// resolve to a connected device is rejected (NULL) — never a silent switch to the default device.
DKPAS_API dkpas_device_t* dkpas_device_open(dkpas_engine_t* e, const char* device_id, int mode);
// D3: running = callbacks are being delivered; lost = the backend stopped the device without a stop request
// (unplugged, reroute failure). A lost device does not restart by itself.
DKPAS_API int dkpas_device_get_state(dkpas_device_t* d, int* running, int* lost);
DKPAS_API int dkpas_device_start(dkpas_device_t* d);
DKPAS_API int dkpas_device_stop(dkpas_device_t* d);
DKPAS_API void dkpas_device_close(dkpas_device_t* d);
DKPAS_API int dkpas_device_get_info(dkpas_device_t* d, dkpas_device_info_t* out);
// telemetry: which backend is active ("miniaudio", "null") + underrun/overrun counts
DKPAS_API int dkpas_device_get_backend(dkpas_device_t* d, char* out, uint32_t cap);
DKPAS_API int dkpas_device_get_xruns(dkpas_device_t* d, uint64_t* underruns, uint64_t* overruns);
DKPAS_API int dkpas_device_test_get_last_block(dkpas_device_t* d, float* dst, uint32_t cap_frames);

#ifdef __cplusplus
}
#endif
