// devices/device_backend.cpp v0.5.0 — native audio device layer dispatcher (Gate B).
//
// Implements the dkpas/device.h C ABI. Two backends in one translation unit:
//   - null   : explicit synthetic driver (C++ monotonic-paced thread -> engine).
//              Telemetry-marked backend="null"; selected by DKPAS_DEV_NULL. This
//              is NOT a silent fallback — it uses the SAME DSP/transport path as
//              a real device and is only opened on explicit request.
//   - miniaudio: real native device (ALS A/PulseAudio/PipeWire on Linux, WASAPI
//              on Windows). Compiled when third_party/miniaudio.h is present
//              (__has_include). The data callback feeds interleaved f32 straight
//              into dkpas_engine_process — no Python thread, no per-block alloc,
//              no blocking I/O (PortAudio/miniaudio callback contract).
// Physical devices open ONLY on explicit user action; no device -> typed
// DKPAS_ERR_UNSUPPORTED, never a silent sink substitution.
#include "dkpas/device.h"
#include "dkpas/engine.h"
#include <algorithm>
#include <atomic>
#include <chrono>
// AS7-01: this TU uses std::sin and (historically) the non-standard std::numbers::pi macro
// without its own <cmath>, relying on a transitive include that is absent in a
// clean SDK-free build. The diagnostic build worked only with a forced
// -include cmath; a clean source archive must build with NO external flags.
#include <cmath>
#include <cstring>
#include <new>
// AS7-01: prefer the standard C++20 <numbers> constant over the non-standard
// std::numbers::pi macro (POSIX/GNU extension, undefined under strict conformance / MSVC
// without _USE_MATH_DEFINES). Other TUs already build with <cmath>+std::numbers::pi and are
// left unchanged ("do not rewrite working components").
#include <numbers>
#include <string>
#include <thread>
#include <vector>

#include "dkpas/audio_shm.h"
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <timeapi.h>
#endif

#if __has_include("miniaudio.h")
  #define DKPAS_HAVE_MINIAUDIO 1
  // miniaudio.h is a single-header lib; MINIAUDIO_IMPLEMENTATION must be defined
  // in exactly one TU. CMake sets DKPAS_MINIAUDIO_IMPL=1 on the engine targets,
  // which drives the impl compilation here.
  #ifdef DKPAS_MINIAUDIO_IMPL
    #define MINIAUDIO_IMPLEMENTATION
  #endif
  #include "miniaudio.h"
#endif

enum class DevKind { Null, Miniaudio, Shm };

struct dkpas_device_s {
    DevKind kind;
    std::atomic<dkpas_engine_t*> engine{nullptr};   // AS8R-01: cleared when the engine shuts down
    int mode;
    char backend[16];
    std::atomic<uint64_t> underruns{0};
    std::atomic<uint64_t> overruns{0};
    // null driver state
    uint32_t sr; uint16_t ch; uint16_t bs;
    std::atomic<bool> running{false};
    std::atomic<bool> stop_requested{false};   // D3: a stop we asked for (not a lost device)
    std::atomic<bool> lost{false};             // D3: backend stopped the device on its own
    std::thread* thread{nullptr};
    std::atomic<uint64_t> blocks{0};
    // AS6R-05/6B: fake device synthetic input (deterministic test stream).
    // 0=none (silence input), 1=fakeA (440 Hz), 2=fakeB (880 Hz). Lets a test
    // verify "really different streams" and exercise the capture path without
    // hardware. Only set for explicit fake device_ids.
    int fake_mode = 0;
    double synth_phase = 0.0;
    // AS6R-05/6B test hook: last output block (for verifying fake-device streams).
    float last_out[DKPAS_MAX_BLOCK * 8];
    std::atomic<uint64_t> last_out_frames{0};
    // R1-B: broker stream (DevKind::Shm): the mapped ring file of the DKP OS audio broker
    dkp_audio::Mapping* shm = nullptr;
    dkp_audio::Header* hdr = nullptr;
    std::atomic<uint64_t> in_short{0};        // blocks processed without enough captured input (never in duplex)
#ifdef DKPAS_HAVE_MINIAUDIO
    // miniaudio state
    ma_context ma_ctx;
    ma_device ma_dev;
    ma_device_id pb_id;     // D3: resolved device ids (must outlive ma_device_init)
    ma_device_id cap_id;
    bool ma_ctx_inited{false};
    bool ma_dev_inited{false};
#endif
};

// ---------------- null driver thread ----------------
// Drives dkpas_engine_process at the engine's negotiated cadence. For fake
// devices (fakeA/fakeB) it injects a deterministic sine into the INPUT buffer so
// a capture/duplex test observes a real, distinguishable stream (AS6R-05/6B 3.4).
static void null_driver_thread(dkpas_device_s* d) {
#ifdef _WIN32
    // like the broker pump: a 1 ms timer and the highest thread priority, so the test device keeps its cadence under
    // load (the 60-minute Live run 3 counted 222 late blocks against a budget of 67, all from this thread waking
    // late with the default 15.6 ms timer and normal priority)
    timeBeginPeriod(1);
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);
#endif
    std::vector<float> inbuf(d->ch * d->bs, 0.0f);
    std::vector<float> outbuf(d->ch * d->bs, 0.0f);
    const double per_block = (double)d->bs / d->sr;
    const double fake_freq = (d->fake_mode == 1) ? 440.0 : (d->fake_mode == 2) ? 880.0 : 0.0;
    auto next = std::chrono::steady_clock::now();
    while (d->running.load(std::memory_order_acquire)) {
        if (d->fake_mode != 0) {
            for (uint32_t i = 0; i < d->bs; ++i) {
                float v = 0.5f * (float)std::sin(d->synth_phase);
                d->synth_phase += 2.0 * std::numbers::pi_v<double> * fake_freq / d->sr;
                for (uint16_t c = 0; c < d->ch; ++c) inbuf[i * d->ch + c] = v;
            }
        }
        dkpas_engine_t* eng = d->engine.load(std::memory_order_acquire);
        if (!eng) break;                         // AS8R-01: engine detached (shut down)
        int rc = dkpas_engine_process(eng, inbuf.data(), outbuf.data(), d->bs, 0, nullptr);
        if (rc == DKPAS_OK) {
            d->blocks.fetch_add(1, std::memory_order_relaxed);
            // AS6R-05/6B: stash last output block for the fake-stream freq test.
            std::memcpy(d->last_out, outbuf.data(), (size_t)d->ch * d->bs * sizeof(float));
            d->last_out_frames.store(d->bs, std::memory_order_release);
        }
        else d->underruns.fetch_add(1, std::memory_order_relaxed);
        next += std::chrono::microseconds((int64_t)(per_block * 1e6));
        std::this_thread::sleep_until(next);
    }
#ifdef _WIN32
    timeEndPeriod(1);
#endif
}

// ---------------- R1-B: broker pump ----------------
// Keeps the broker's playback ring filled to two device periods and consumes captured frames in engine blocks.
// With capture the pump is driven by the input (every engine block gets exactly `bs` real frames: no inserted
// zeros in a recording); playback-only is driven by free space. The broker is lost when it reports LOST/FAILED
// or its device heartbeat stops for one second (crash, hang, revoked by DKP OS).
// Duplex through the broker is input-driven: each captured block produces one playback block, so the playback
// lead set at start stays constant (both directions run on the device clock). The pump therefore primes the
// playback ring with a cushion of silence that covers the scheduling jitter of this thread and of the broker
// callbacks; after an underrun the cushion grows by one block (bounded), so one glitch does not repeat.
static void shm_prime(dkp_audio::Header* h, float* pb, uint32_t ch, uint32_t bs, uint64_t frames,
                      std::vector<float>& zero) {
    const uint64_t cap = h->capacity;
    std::fill(zero.begin(), zero.end(), 0.0f);
    for (uint64_t done = 0; done < frames;) {
        const uint64_t pw = h->pb_write.load(std::memory_order_relaxed);
        const uint64_t pr = h->pb_read.load(std::memory_order_acquire);
        if (pw - pr > cap || cap - (pw - pr) < bs) break;
        dkp_audio::ring_put(pb, cap, ch, pw, zero.data(), bs);
        h->pb_write.store(pw + bs, std::memory_order_release);
        done += bs;
    }
}

static void shm_pump(dkpas_device_s* d) {
#ifdef _WIN32
    timeBeginPeriod(1);
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);   // in-process only, allowed in sandbox
#endif
    dkp_audio::Header* h = d->hdr;
    const uint32_t ch = h->channels, cap = h->capacity, bs = d->bs;
    const bool play = (h->flags & dkp_audio::FLAG_PLAYBACK) && d->mode != DKPAS_DEV_CAPTURE;
    const bool rec = (h->flags & dkp_audio::FLAG_CAPTURE) && d->mode != DKPAS_DEV_PLAYBACK;
    const uint64_t target = std::max<uint64_t>(2ull * h->period, 2ull * bs);
    // duplex cushion: 2 device periods (at least one engine block), at most 8 periods / 4 blocks / half the ring
    const uint64_t cushion0 = std::max<uint64_t>(2ull * h->period, bs);
    const uint64_t cushion_max = std::min<uint64_t>(std::max<uint64_t>(8ull * h->period, 4ull * bs), cap / 2);
    uint64_t cushion = 0, seen_underruns = 0;
    bool primed = false;
    float* pb = dkp_audio::playback_ring(h);
    float* cr = dkp_audio::capture_ring(h);
    std::vector<float> in((size_t)ch * bs, 0.0f), out((size_t)ch * bs, 0.0f);
    uint64_t last_cb = h->callbacks.load(std::memory_order_acquire);
    auto last_change = std::chrono::steady_clock::now();
    while (d->running.load(std::memory_order_acquire)) {
        dkpas_engine_t* eng = d->engine.load(std::memory_order_acquire);
        if (!eng) break;
        const uint32_t st = h->state.load(std::memory_order_acquire);
        const uint64_t cb = h->callbacks.load(std::memory_order_acquire);
        const auto now = std::chrono::steady_clock::now();
        if (cb != last_cb) { last_cb = cb; last_change = now; }
        if (st == dkp_audio::LOST || st == dkp_audio::FAILED || st == dkp_audio::STOPPED ||
            (st == dkp_audio::RUNNING && now - last_change > std::chrono::seconds(1))) {
            d->lost.store(true, std::memory_order_release);
            break;
        }
        if (play && rec && st == dkp_audio::RUNNING) {
            if (!primed) {
                cushion = cushion0;
                shm_prime(h, pb, ch, bs, cushion, out);
                seen_underruns = h->underruns.load(std::memory_order_acquire);
                primed = true;
            } else {
                const uint64_t u = h->underruns.load(std::memory_order_acquire);
                if (u != seen_underruns) {
                    seen_underruns = u;
                    if (cushion + bs <= cushion_max) {
                        cushion += bs;
                        shm_prime(h, pb, ch, bs, bs, out);
                    }
                }
            }
        }
        bool progressed = false;
        for (int k = 0; k < 64 && st == dkp_audio::RUNNING; ++k) {
            const uint64_t pw = h->pb_write.load(std::memory_order_relaxed);
            const uint64_t pr = h->pb_read.load(std::memory_order_acquire);
            const uint64_t queued = pw - pr;
            const uint64_t cw = h->cap_write.load(std::memory_order_acquire);
            const uint64_t crd = h->cap_read.load(std::memory_order_relaxed);
            const uint64_t avail = cw - crd;
            if (queued > cap || avail > cap) { d->lost.store(true); break; }        // corrupt counters
            if (rec) {
                if (avail < bs) break;                                          // input-driven
            } else if (!play || queued >= target) {
                break;
            }
            if (rec) {
                dkp_audio::ring_get(cr, cap, ch, crd, in.data(), bs);
                h->cap_read.store(crd + bs, std::memory_order_release);
            }
            int rc = dkpas_engine_process(eng, rec ? in.data() : nullptr, out.data(), bs, 0, nullptr);
            if (rc != DKPAS_OK) std::memset(out.data(), 0, out.size() * sizeof(float));
            if (play) {
                if (cap - queued >= bs) {
                    dkp_audio::ring_put(pb, cap, ch, pw, out.data(), bs);
                    h->pb_write.store(pw + bs, std::memory_order_release);
                } else {
                    d->overruns.fetch_add(1, std::memory_order_relaxed);         // device consumes slower
                }
            }
            d->blocks.fetch_add(1, std::memory_order_relaxed);
            progressed = true;
        }
        h->engine_beat.fetch_add(1, std::memory_order_release);
        if (!progressed) std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
#ifdef _WIN32
    timeEndPeriod(1);
#endif
}

#ifdef DKPAS_HAVE_MINIAUDIO
static void ma_data_callback(ma_device* pDevice, void* pOutput, const void* pInput, ma_uint32 frameCount) {
    dkpas_device_s* d = (dkpas_device_s*)pDevice->pUserData;
    dkpas_engine_t* eng = d ? d->engine.load(std::memory_order_acquire) : nullptr;
    if (!eng) {
        if (pOutput) std::memset(pOutput, 0, (size_t)frameCount * pDevice->playback.channels * sizeof(float));
        return;
    }
    int rc = dkpas_engine_process(eng, (const float*)pInput, (float*)pOutput, frameCount, 0, nullptr);
    if (rc != DKPAS_OK) {
        if (pOutput) std::memset(pOutput, 0, (size_t)frameCount * pDevice->playback.channels * sizeof(float));
        d->underruns.fetch_add(1, std::memory_order_relaxed);
    }
}
#endif

#ifdef DKPAS_HAVE_MINIAUDIO
// D3: only real audio backends. miniaudio's own "null" backend presents a synthetic "NULL Playback Device" as if
// it were hardware when the system has no audio stack (seen on WSL/CI) — that is a hidden substitute; the
// explicit test drivers (null/fakeA/fakeB, DevKind::Null) are the only synthetic devices and are always marked.
static ma_result init_real_context(ma_context* ctx) {
    static const ma_backend real[] = {
        ma_backend_wasapi, ma_backend_dsound, ma_backend_winmm, ma_backend_coreaudio, ma_backend_sndio,
        ma_backend_audio4, ma_backend_oss, ma_backend_pulseaudio, ma_backend_alsa, ma_backend_jack,
        ma_backend_aaudio, ma_backend_opensl, ma_backend_webaudio};
    return ma_context_init(real, (ma_uint32)(sizeof(real) / sizeof(real[0])), NULL, ctx);
}

// D3: the backend stopped the device without our request (unplugged device, failed reroute) -> "lost".
static void ma_notification(const ma_device_notification* n) {
    if (!n || !n->pDevice) return;
    auto* d = (dkpas_device_s*)n->pDevice->pUserData;
    if (!d) return;
    if (n->type == ma_device_notification_type_stopped && !d->stop_requested.load(std::memory_order_acquire))
        d->lost.store(true, std::memory_order_release);
}

// D3: stable ids "<kind>:<fnv64(backend|name) hex>:<ordinal among equal names>" — an index ("playback/N") moves
// when another device is plugged in, and the old code ignored it altogether (always the default device).
static uint64_t fnv1a(const char* s, uint64_t h = 1469598103934665603ULL) {
    for (; s && *s; ++s) { h ^= (unsigned char)*s; h *= 1099511628211ULL; }
    return h;
}
static std::string device_id_string(const char* kind, const char* backend, ma_device_info* infos, ma_uint32 i) {
    unsigned ordinal = 0;
    for (ma_uint32 j = 0; j < i; ++j)
        if (std::strcmp(infos[j].name, infos[i].name) == 0) ++ordinal;
    uint64_t h = fnv1a(infos[i].name, fnv1a("|", fnv1a(backend)));
    char buf[96];
    std::snprintf(buf, sizeof(buf), "%s:%016llx:%u", kind, (unsigned long long)h, ordinal);
    return buf;
}
// Resolve one id against the context's current device list. Legacy "playback/N" is an index (now honoured).
static bool resolve_device_id(ma_context* ctx, const std::string& want, bool playback, ma_device_id* out) {
    ma_device_info* pb = nullptr; ma_uint32 pb_n = 0;
    ma_device_info* cd = nullptr; ma_uint32 cd_n = 0;
    if (ma_context_get_devices(ctx, &pb, &pb_n, &cd, &cd_n) != MA_SUCCESS) return false;
    ma_device_info* infos = playback ? pb : cd;
    ma_uint32 n = playback ? pb_n : cd_n;
    const char* kind = playback ? "playback" : "capture";
    const std::string legacy = std::string(kind) + "/";
    if (want.compare(0, legacy.size(), legacy) == 0) {
        char* end = nullptr;
        unsigned long idx = std::strtoul(want.c_str() + legacy.size(), &end, 10);
        if (!end || *end != '\0' || end == want.c_str() + legacy.size() || idx >= n) return false;
        *out = infos[idx].id;
        return true;
    }
    const char* backend = ma_get_backend_name(ctx->backend);
    for (ma_uint32 i = 0; i < n; ++i) {
        if (device_id_string(kind, backend, infos, i) == want) { *out = infos[i].id; return true; }
    }
    return false;
}
#endif

// AS8R-01 (DKP OS): stop the device's callbacks (thread join / ma_device_stop waits for the callback)
static void stop_callbacks(dkpas_device_s* d) {
    d->stop_requested.store(true, std::memory_order_release);
    if (d->kind == DevKind::Null || d->kind == DevKind::Shm) {
        d->running.store(false);
        if (d->thread) { d->thread->join(); delete d->thread; d->thread = nullptr; }
    }
#ifdef DKPAS_HAVE_MINIAUDIO
    if (d->kind == DevKind::Miniaudio && d->ma_dev_inited) ma_device_stop(&d->ma_dev);
#endif
}

// Called by dkpas_engine_shutdown for every device still bound to the engine.
static void detach_device(void* p) {
    auto* d = (dkpas_device_s*)p;
    stop_callbacks(d);
    d->engine.store(nullptr, std::memory_order_release);
}

extern "C" void dkpas_engine_internal_attach_device(dkpas_engine_t* e, void* dev, void (*detach)(void*));
extern "C" void dkpas_engine_internal_detach_device(dkpas_engine_t* e, void* dev);

static dkpas_device_t* bind_device(dkpas_device_s* d, dkpas_engine_t* e) {
    dkpas_engine_internal_attach_device(e, d, &detach_device);
    return (dkpas_device_t*)d;
}

extern "C" {

DKPAS_API int dkpas_device_enumerate(dkpas_device_info_t* out, uint32_t cap, uint32_t* n_out) {
    if (!n_out) return DKPAS_ERR_INVALID;
    *n_out = 0;
#ifdef DKPAS_HAVE_MINIAUDIO
    ma_context ctx;
    if (init_real_context(&ctx) != MA_SUCCESS) return DKPAS_OK;   // no audio system: honestly zero devices
    ma_device_info* pb = nullptr; ma_uint32 pb_n = 0;
    ma_device_info* cd = nullptr; ma_uint32 cd_n = 0;
    if (ma_context_get_devices(&ctx, &pb, &pb_n, &cd, &cd_n) != MA_SUCCESS) {
        ma_context_uninit(&ctx); return DKPAS_ERR_UNSUPPORTED;
    }
    uint32_t count = 0;
    const char* backend = ma_get_backend_name(ctx.backend);
    if (!out) cap = 0;
    for (ma_uint32 i = 0; i < pb_n && count < cap; ++i) {
        dkpas_device_info_t& info = out[count++];
        std::memset(&info, 0, sizeof(info));
        std::snprintf(info.id, sizeof(info.id), "%s", device_id_string("playback", backend, pb, i).c_str());
        std::strncpy(info.name, pb[i].name, 255);
        std::strncpy(info.backend, backend ? backend : "", sizeof(info.backend) - 1);
        info.is_output = 1; info.is_input = 0; info.is_default = pb[i].isDefault ? 1 : 0;
        info.min_channels = 1; info.max_channels = 2;     // probed at open time
        info.min_sr = 8000; info.max_sr = 192000;
    }
    for (ma_uint32 i = 0; i < cd_n && count < cap; ++i) {
        dkpas_device_info_t& info = out[count++];
        std::memset(&info, 0, sizeof(info));
        std::snprintf(info.id, sizeof(info.id), "%s", device_id_string("capture", backend, cd, i).c_str());
        std::strncpy(info.name, cd[i].name, 255);
        std::strncpy(info.backend, backend ? backend : "", sizeof(info.backend) - 1);
        info.is_output = 0; info.is_input = 1; info.is_default = cd[i].isDefault ? 1 : 0;
        info.min_channels = 1; info.max_channels = 2;
        info.min_sr = 8000; info.max_sr = 192000;
    }
    ma_context_uninit(&ctx);
    *n_out = count;
    return DKPAS_OK;
#else
    (void)out; (void)cap;
    return DKPAS_ERR_UNSUPPORTED;  // no miniaudio -> enumerate unavailable
#endif
}

// AS6R-05: open negotiates the format FROM THE ENGINE (no fixed 48000/2/256).
// mode NULL -> null driver; playback/capture/duplex -> miniaudio (if built) at
// the engine's rate/channels. device_id "fakeA"/"fakeB" -> null driver with a
// deterministic synthetic input stream (explicit test driver, AS6R-05/6B 3.4).
// An unknown device_id (not null, not fake, not resolvable) is REJECTED (nullptr).
DKPAS_API dkpas_device_t* dkpas_device_open(dkpas_engine_t* e, const char* device_id, int mode) {
    if (!e) return nullptr;
    if (mode < DKPAS_DEV_NULL || mode > DKPAS_DEV_DUPLEX) return nullptr;
    auto* d = new (std::nothrow) dkpas_device_s();
    if (!d) return nullptr;
    d->engine.store(e); d->mode = mode;
    // Negotiate format from the engine (AS6R-05).
    uint32_t esr = 48000; uint16_t ech = 2, ebs = 256;
    if (dkpas_engine_get_format(e, &esr, &ech, &ebs) != DKPAS_OK) { delete d; return nullptr; }
    d->sr = esr; d->ch = ech; d->bs = ebs;
    // Fake device IDs -> explicit null driver with synthetic input.
    if (device_id && std::strcmp(device_id, "fakeA") == 0) {
        d->kind = DevKind::Null; d->fake_mode = 1;
        std::strncpy(d->backend, "fakeA", 15);
        return bind_device(d, e);
    }
    if (device_id && std::strcmp(device_id, "fakeB") == 0) {
        d->kind = DevKind::Null; d->fake_mode = 2;
        std::strncpy(d->backend, "fakeB", 15);
        return bind_device(d, e);
    }
    // R1-B: "shm:<ring file>" — a stream of the DKP OS audio broker. Every header field is validated before the
    // rings are used; the format must be the engine's (no conversion, no silent mismatch).
    if (device_id && std::strncmp(device_id, "shm:", 4) == 0) {
        if (mode == DKPAS_DEV_NULL) { delete d; return nullptr; }
        auto* m = new (std::nothrow) dkp_audio::Mapping();
        if (!m || !m->open(device_id + 4) || m->size() < sizeof(dkp_audio::Header)) { delete m; delete d; return nullptr; }
        auto* h = (dkp_audio::Header*)m->data();
        const bool ok = std::memcmp(h->magic, dkp_audio::MAGIC, 8) == 0 && h->version == dkp_audio::VERSION &&
                        h->header_size == sizeof(dkp_audio::Header) && h->sample_rate == d->sr && h->channels == d->ch &&
                        h->capacity >= 4u * d->bs && h->capacity <= dkp_audio::MAX_CAPACITY && h->period > 0 &&
                        m->size() == dkp_audio::file_size(h->capacity, h->channels) &&
                        (mode != DKPAS_DEV_PLAYBACK || (h->flags & dkp_audio::FLAG_PLAYBACK)) &&
                        (mode != DKPAS_DEV_CAPTURE || (h->flags & dkp_audio::FLAG_CAPTURE)) &&
                        (mode != DKPAS_DEV_DUPLEX || h->flags == (dkp_audio::FLAG_PLAYBACK | dkp_audio::FLAG_CAPTURE));
        if (!ok) { delete m; delete d; return nullptr; }
        d->kind = DevKind::Shm;
        d->shm = m;
        d->hdr = h;
        std::strncpy(d->backend, "broker", 15);
        return bind_device(d, e);
    }
    if (mode == DKPAS_DEV_NULL || (device_id == nullptr && mode == DKPAS_DEV_NULL)) {
        d->kind = DevKind::Null;
        std::strncpy(d->backend, "null", 15);
        return bind_device(d, e);
    }
#ifdef DKPAS_HAVE_MINIAUDIO
    d->kind = DevKind::Miniaudio;
    std::strncpy(d->backend, "miniaudio", 15);
    if (init_real_context(&d->ma_ctx) != MA_SUCCESS) { delete d; return nullptr; }   // no audio system
    d->ma_ctx_inited = true;
    // AS6R-05: correct device type per mode (CAPTURE was wrongly mapped to playback).
    ma_device_type dtype = ma_device_type_playback;
    if (mode == DKPAS_DEV_CAPTURE) dtype = ma_device_type_capture;
    else if (mode == DKPAS_DEV_DUPLEX) dtype = ma_device_type_duplex;
    ma_device_config cfg = ma_device_config_init(dtype);
    cfg.playback.format = ma_format_f32; cfg.playback.channels = d->ch;
    cfg.sampleRate = d->sr; cfg.periodSizeInFrames = d->bs;
    cfg.dataCallback = ma_data_callback; cfg.pUserData = d;
    cfg.notificationCallback = ma_notification;
    if (mode == DKPAS_DEV_DUPLEX || mode == DKPAS_DEV_CAPTURE) {
        cfg.capture.format = ma_format_f32; cfg.capture.channels = d->ch;
    }
    // D3 (DKP OS): the id really selects the device. NULL/"" -> the default device(s) of the mode;
    // "<playback id>+<capture id>" for duplex; an id that does not resolve now is rejected (no silent default).
    if (device_id && device_id[0] != '\0') {
        std::string want(device_id), pb_want, cap_want;
        size_t plus = want.find('+');
        if (mode == DKPAS_DEV_DUPLEX && plus != std::string::npos) {
            pb_want = want.substr(0, plus); cap_want = want.substr(plus + 1);
        } else if (mode == DKPAS_DEV_PLAYBACK || mode == DKPAS_DEV_DUPLEX) {
            if (want.rfind("playback", 0) == 0) pb_want = want; else cap_want = want;
        } else {
            cap_want = want;
        }
        bool ok = true;
        if (!pb_want.empty()) {
            ok = mode != DKPAS_DEV_CAPTURE && resolve_device_id(&d->ma_ctx, pb_want, true, &d->pb_id);
            if (ok) cfg.playback.pDeviceID = &d->pb_id;
        }
        if (ok && !cap_want.empty()) {
            ok = mode != DKPAS_DEV_PLAYBACK && resolve_device_id(&d->ma_ctx, cap_want, false, &d->cap_id);
            if (ok) cfg.capture.pDeviceID = &d->cap_id;
        }
        if (!ok) { ma_context_uninit(&d->ma_ctx); delete d; return nullptr; }
    }
    if (ma_device_init(&d->ma_ctx, &cfg, &d->ma_dev) != MA_SUCCESS) {
        ma_context_uninit(&d->ma_ctx); delete d; return nullptr;
    }
    d->ma_dev_inited = true;
    return bind_device(d, e);
#else
    // miniaudio not built: physical device unavailable (typed). Fake/null still work.
    delete d;
    return nullptr;
#endif
}

DKPAS_API int dkpas_device_start(dkpas_device_t* dev) {
    if (!dev) return DKPAS_ERR_INVALID;
    auto* d = (dkpas_device_s*)dev;
    if (!d->engine.load()) return DKPAS_ERR_STATE;      // AS8R-01: engine already shut down
    d->stop_requested.store(false, std::memory_order_release);
    d->lost.store(false, std::memory_order_release);
    if (d->kind == DevKind::Shm) {
        if (d->running.load()) return DKPAS_OK;
        if (d->hdr->state.load(std::memory_order_acquire) != dkp_audio::RUNNING) return DKPAS_ERR_DEVICE;
        d->running.store(true);
        d->thread = new (std::nothrow) std::thread(shm_pump, d);
        if (!d->thread) { d->running.store(false); return DKPAS_ERR_NOMEM; }
        return DKPAS_OK;
    }
    if (d->kind == DevKind::Null) {
        if (d->running.load()) return DKPAS_OK;
        d->running.store(true);
        d->thread = new (std::nothrow) std::thread(null_driver_thread, d);
        if (!d->thread) { d->running.store(false); return DKPAS_ERR_NOMEM; }
        return DKPAS_OK;
    }
#ifdef DKPAS_HAVE_MINIAUDIO
    if (ma_device_start(&d->ma_dev) != MA_SUCCESS) return DKPAS_ERR_DEVICE;
    return DKPAS_OK;
#else
    return DKPAS_ERR_UNSUPPORTED;
#endif
}

DKPAS_API int dkpas_device_stop(dkpas_device_t* dev) {
    if (!dev) return DKPAS_ERR_INVALID;
    auto* d = (dkpas_device_s*)dev;
    d->stop_requested.store(true, std::memory_order_release);
    if (d->kind == DevKind::Null || d->kind == DevKind::Shm) {
        d->running.store(false);
        if (d->thread) { d->thread->join(); delete d->thread; d->thread = nullptr; }
        return DKPAS_OK;
    }
#ifdef DKPAS_HAVE_MINIAUDIO
    ma_device_stop(&d->ma_dev);
    return DKPAS_OK;
#else
    return DKPAS_ERR_UNSUPPORTED;
#endif
}

DKPAS_API void dkpas_device_close(dkpas_device_t* dev) {
    if (!dev) return;
    auto* d = (dkpas_device_s*)dev;
    stop_callbacks(d);
    dkpas_engine_t* e = d->engine.exchange(nullptr);
    if (e) dkpas_engine_internal_detach_device(e, d);   // AS8R-01: unbind before freeing
    if (d->shm) { delete d->shm; d->shm = nullptr; d->hdr = nullptr; }
#ifdef DKPAS_HAVE_MINIAUDIO
    if (d->ma_dev_inited) { ma_device_uninit(&d->ma_dev); d->ma_dev_inited = false; }
    if (d->ma_ctx_inited) { ma_context_uninit(&d->ma_ctx); d->ma_ctx_inited = false; }
#endif
    delete d;
}

DKPAS_API int dkpas_device_get_info(dkpas_device_t* dev, dkpas_device_info_t* out) {
    if (!dev || !out) return DKPAS_ERR_INVALID;
    auto* d = (dkpas_device_s*)dev;
    std::memset(out, 0, sizeof(*out));
    std::strncpy(out->id, d->kind == DevKind::Null ? "null" : d->kind == DevKind::Shm ? "broker" : "miniaudio", 127);
    if (d->kind == DevKind::Shm && d->hdr) {
        char nm[257];
        std::memcpy(nm, d->hdr->device_name, 256);
        nm[256] = 0;                                    // never trust the broker's string to be terminated
        std::snprintf(out->name, sizeof(out->name), "%s", nm);
    } else {
        std::strncpy(out->name, d->kind == DevKind::Null ? "null driver" : "miniaudio device", 255);
    }
    out->is_output = (d->mode != DKPAS_DEV_CAPTURE);
    out->is_input = (d->mode == DKPAS_DEV_CAPTURE || d->mode == DKPAS_DEV_DUPLEX);
    out->max_channels = d->ch; out->max_sr = d->sr;
    return DKPAS_OK;
}

DKPAS_API uint32_t dkpas_device_info_size(void) { return (uint32_t)sizeof(dkpas_device_info_t); }

DKPAS_API int dkpas_device_get_state(dkpas_device_t* dev, int* running, int* lost) {
    if (!dev) return DKPAS_ERR_INVALID;
    auto* d = (dkpas_device_s*)dev;
    bool run = false;
    if (d->kind == DevKind::Null || d->kind == DevKind::Shm) run = d->running.load(std::memory_order_acquire);
#ifdef DKPAS_HAVE_MINIAUDIO
    else if (d->ma_dev_inited) run = ma_device_is_started(&d->ma_dev) != 0;
#endif
    if (running) *running = run ? 1 : 0;
    if (lost) *lost = d->lost.load(std::memory_order_acquire) ? 1 : 0;
    return DKPAS_OK;
}

DKPAS_API int dkpas_device_get_backend(dkpas_device_t* dev, char* out, uint32_t cap) {
    if (!dev || !out || cap == 0) return DKPAS_ERR_INVALID;
    std::strncpy(out, ((dkpas_device_s*)dev)->backend, cap - 1);
    out[cap - 1] = 0;
    return DKPAS_OK;
}

DKPAS_API int dkpas_device_get_xruns(dkpas_device_t* dev, uint64_t* underruns, uint64_t* overruns) {
    if (!dev) return DKPAS_ERR_INVALID;
    auto* d = (dkpas_device_s*)dev;
    uint64_t u = d->underruns.load(), o = d->overruns.load();
    if (d->kind == DevKind::Shm && d->hdr) { u += d->hdr->underruns.load(); o += d->hdr->overruns.load(); }
    if (underruns) *underruns = u;
    if (overruns) *overruns = o;
    return DKPAS_OK;
}

// AS6R-05/6B test hook: copy the last rendered output block (for verifying fake
// device streams produce a distinguishable signal). Returns frames copied.
DKPAS_API int dkpas_device_test_get_last_block(dkpas_device_t* dev, float* dst, uint32_t cap_frames) {
    if (!dev || !dst) return 0;
    auto* d = (dkpas_device_s*)dev;
    uint64_t n = d->last_out_frames.load(std::memory_order_acquire);
    if (n == 0) return 0;
    uint32_t copy = (uint32_t)std::min<uint64_t>(n, cap_frames);
    std::memcpy(dst, d->last_out, (size_t)d->ch * copy * sizeof(float));
    return (int)copy;
}

} // extern "C"
