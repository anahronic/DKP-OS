// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// dkp_audio_broker — trusted DKP OS audio device broker (DKP-DEV-011-R1, stage B).
//
// Runs outside the module sandbox, started by DKP OS HostServices (audio.open) after the user's permission
// (audio.playback / audio.record). It owns exactly one device stream and moves PCM between the device and the
// sandboxed engine through a memory-mapped ring file (dkp_audio_shm.h). It loads no plugins and no module
// code, has no network, and parses nothing but its own command line and the words "stop"/"status" on stdin.
//
//   dkp_audio_broker --list
//   dkp_audio_broker --ring FILE --sr 48000 --ch 2 --period 256 --capacity 16384
//                    [--play DEVICE_ID] [--rec DEVICE_ID] [--test-null]   (with --test-null the ids are "null")
//   --rec loopback:<playback id> captures what a render endpoint plays (WASAPI loopback; the device's clock).
//
// Device ids are the stable ids of the Audio Studio engine: "<playback|capture>:<fnv64(backend|name)>:<n>".
// --test-null is a paced software clock (explicitly a test driver, never a fallback for a real device).
// Exit: 0 stopped on request / stdin closed, 2 bad arguments, 3 device not available, 4 ring file failed.
// The broker stops when stdin closes, so it never outlives DKP OS.
#define DKP_AUDIO_SHM_IMPLEMENTATION
#include "dkp_audio_shm.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#if __has_include("miniaudio.h")
#define MINIAUDIO_IMPLEMENTATION
#define MA_NO_ENCODING
#define MA_NO_DECODING
#define MA_NO_GENERATION
#define MA_NO_RESOURCE_MANAGER
#define MA_NO_NODE_GRAPH
#define MA_NO_ENGINE
#include "miniaudio.h"
#define DKP_HAVE_MINIAUDIO 1
#endif

using dkp_audio::Header;

namespace {

Header* g_hdr = nullptr;
float* g_pb = nullptr;
float* g_cap = nullptr;
std::atomic<bool> g_stop{false};
// The ring geometry, fixed by the broker's own validated arguments. The ring file is writable by the sandboxed
// engine (it must be: it writes the playback ring and the counters), so the broker NEVER re-reads geometry from it:
// channels and capacity come from these constants, every counter difference is bounded by g_capacity, every index is
// taken modulo g_capacity (audit DKP-DEV-011-R1, finding 1: a module rewriting the header could otherwise make this
// unsandboxed process write outside its buffers).
std::uint32_t g_ch = 0;
std::uint32_t g_capacity = 0;

// Playback: take `n` frames from the ring; a short ring is an underrun (counted), the rest is silence. Before the
// engine's first block the stream has not started: that silence is not an underrun.
void pull_playback(float* out, std::uint32_t n) {
    Header* h = g_hdr;
    const std::uint32_t ch = g_ch;
    const std::uint64_t w = h->pb_write.load(std::memory_order_acquire);
    const std::uint64_t r = h->pb_read.load(std::memory_order_relaxed);
    std::uint64_t avail = w - r;
    if (avail > g_capacity) avail = 0;                        // corrupt counters: never read outside the ring
    const std::uint32_t take = (std::uint32_t)(avail < n ? avail : n);
    dkp_audio::ring_get(g_pb, g_capacity, ch, r, out, take);
    if (take < n) {
        std::memset(out + (std::size_t)take * ch, 0, (std::size_t)(n - take) * ch * sizeof(float));
        if (w > 0) h->underruns.fetch_add(1, std::memory_order_relaxed);
    }
    h->pb_read.store(r + take, std::memory_order_release);
}

// Capture: push a whole block or drop it whole (never a partial frame, never a shifted channel).
void push_capture(const float* in, std::uint32_t n) {
    Header* h = g_hdr;
    const std::uint64_t w = h->cap_write.load(std::memory_order_relaxed);
    const std::uint64_t r = h->cap_read.load(std::memory_order_acquire);
    const std::uint64_t used = w - r;
    if (used > g_capacity || g_capacity - used < n) {
        h->overruns.fetch_add(1, std::memory_order_relaxed);
        h->dropped_frames.fetch_add(n, std::memory_order_relaxed);
        return;
    }
    dkp_audio::ring_put(g_cap, g_capacity, g_ch, w, in, n);
    h->cap_write.store(w + n, std::memory_order_release);
}

#ifdef DKP_HAVE_MINIAUDIO
void data_callback(ma_device* dev, void* out, const void* in, ma_uint32 n) {
    if (out) pull_playback((float*)out, n);
    if (in) push_capture((const float*)in, n);
    g_hdr->callbacks.fetch_add(1, std::memory_order_release);
    (void)dev;
}

// loopback capture runs as a second device: it only feeds the capture ring (the playback device keeps the beat)
void loopback_callback(ma_device* dev, void* out, const void* in, ma_uint32 n) {
    if (in) push_capture((const float*)in, n);
    (void)dev; (void)out;
}

void notification(const ma_device_notification* n) {
    if (n && n->type == ma_device_notification_type_stopped && !g_stop.load())
        g_hdr->state.store(dkp_audio::LOST, std::memory_order_release);
}

// The device threads of the broker run at real-time priority (WASAPI threads additionally in the MMCSS "Pro Audio"
// class, see open): a 60-minute loopback run under build load showed render glitches with the default priority.
ma_result init_context(ma_context* ctx) {
    static const ma_backend real[] = {
        ma_backend_wasapi, ma_backend_dsound, ma_backend_winmm, ma_backend_coreaudio, ma_backend_sndio,
        ma_backend_audio4, ma_backend_oss, ma_backend_pulseaudio, ma_backend_alsa, ma_backend_jack};
    ma_context_config cc = ma_context_config_init();
    cc.threadPriority = ma_thread_priority_realtime;
    return ma_context_init(real, (ma_uint32)(sizeof(real) / sizeof(real[0])), &cc, ctx);
}

std::uint64_t fnv1a(const char* s, std::uint64_t h = 1469598103934665603ULL) {
    for (; s && *s; ++s) { h ^= (unsigned char)*s; h *= 1099511628211ULL; }
    return h;
}

std::string device_id(const char* kind, const char* backend, ma_device_info* infos, ma_uint32 i) {
    unsigned ordinal = 0;
    for (ma_uint32 j = 0; j < i; ++j)
        if (std::strcmp(infos[j].name, infos[i].name) == 0) ++ordinal;
    char buf[96];
    std::snprintf(buf, sizeof(buf), "%s:%016llx:%u", kind,
                  (unsigned long long)fnv1a(infos[i].name, fnv1a("|", fnv1a(backend))), ordinal);
    return buf;
}

void json_str(std::string& o, const char* s) {
    o += '"';
    for (; *s; ++s) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == 92) { o += (char)92; o += (char)c; }
        else if (c < 0x20) { char b[8]; std::snprintf(b, sizeof(b), "%cu%04x", 92, c); o += b; }
        else o += (char)c;
    }
    o += '"';
}

int list_devices() {
    ma_context ctx;
    if (init_context(&ctx) != MA_SUCCESS) return 0;            // no audio system: honestly no devices
    ma_device_info *pb = nullptr, *cd = nullptr;
    ma_uint32 pb_n = 0, cd_n = 0;
    if (ma_context_get_devices(&ctx, &pb, &pb_n, &cd, &cd_n) != MA_SUCCESS) { ma_context_uninit(&ctx); return 3; }
    const char* backend = ma_get_backend_name(ctx.backend);
    for (int dir = 0; dir < 2; ++dir) {
        ma_device_info* infos = dir == 0 ? pb : cd;
        ma_uint32 n = dir == 0 ? pb_n : cd_n;
        for (ma_uint32 i = 0; i < n; ++i) {
            std::string o = "{\"id\":";
            json_str(o, device_id(dir == 0 ? "playback" : "capture", backend, infos, i).c_str());
            o += ",\"name\":";
            json_str(o, infos[i].name);
            o += dir == 0 ? ",\"output\":true,\"input\":false" : ",\"output\":false,\"input\":true";
            o += infos[i].isDefault ? ",\"default\":true,\"backend\":" : ",\"default\":false,\"backend\":";
            json_str(o, backend ? backend : "");
            o += "}";
            std::printf("%s\n", o.c_str());
        }
    }
    std::fflush(stdout);
    ma_context_uninit(&ctx);
    return 0;
}

bool resolve(ma_context* ctx, const std::string& want, bool playback, ma_device_id* out, std::string* name) {
    ma_device_info *pb = nullptr, *cd = nullptr;
    ma_uint32 pb_n = 0, cd_n = 0;
    if (ma_context_get_devices(ctx, &pb, &pb_n, &cd, &cd_n) != MA_SUCCESS) return false;
    ma_device_info* infos = playback ? pb : cd;
    const ma_uint32 n = playback ? pb_n : cd_n;
    const char* backend = ma_get_backend_name(ctx->backend);
    for (ma_uint32 i = 0; i < n; ++i)
        if (device_id(playback ? "playback" : "capture", backend, infos, i) == want) {
            *out = infos[i].id;
            if (name && name->empty()) *name = infos[i].name;
            return true;
        }
    return false;
}
#endif

void test_null_clock(std::uint32_t sr, std::uint32_t period, bool play, bool rec) {
    const std::uint32_t ch = g_ch;
    std::vector<float> buf((std::size_t)period * ch);
    std::uint64_t k = 0;
    auto next = std::chrono::steady_clock::now();
    const auto step = std::chrono::nanoseconds((std::int64_t)(1e9 * period / sr));
    while (!g_stop.load() && !g_hdr->stop.load(std::memory_order_acquire)) {
        if (play) pull_playback(buf.data(), period);
        if (rec) {                                           // deterministic test signal: a frame counter ramp
            for (std::uint32_t i = 0; i < period; ++i)
                for (std::uint32_t c = 0; c < ch; ++c)
                    buf[(std::size_t)i * ch + c] = (float)(((k + i) % 48000) / 48000.0) * (c ? -1.f : 1.f);
            push_capture(buf.data(), period);
        }
        k += period;
        g_hdr->callbacks.fetch_add(1, std::memory_order_release);
        next += step;
        std::this_thread::sleep_until(next);
    }
}

}  // namespace

int main(int argc, char** argv) {
    std::string ring, play, rec;
    std::uint32_t sr = 48000, ch = 2, period = 256, capacity = 16384;
    bool test_null = false, list = false;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&](void) -> const char* { return i + 1 < argc ? argv[++i] : nullptr; };
        const char* v = nullptr;
        if (a == "--list") list = true;
        else if (a == "--test-null") test_null = true;
        else if ((a == "--ring" || a == "--play" || a == "--rec" || a == "--sr" || a == "--ch" || a == "--period" ||
                  a == "--capacity") && (v = next()) != nullptr) {
            if (a == "--ring") ring = v;
            else if (a == "--play") play = v;
            else if (a == "--rec") rec = v;
            else {
                char* end = nullptr;
                unsigned long x = std::strtoul(v, &end, 10);
                if (!end || *end) return 2;
                if (a == "--sr") sr = (std::uint32_t)x;
                else if (a == "--ch") ch = (std::uint32_t)x;
                else if (a == "--period") period = (std::uint32_t)x;
                else capacity = (std::uint32_t)x;
            }
        } else {
            std::fprintf(stderr, "bad argument: %s\n", a.c_str());
            return 2;
        }
    }
#ifdef DKP_HAVE_MINIAUDIO
    if (list) return list_devices();
#else
    if (list) return 0;
#endif
    if (ring.empty() || (play.empty() && rec.empty()) || sr < 8000 || sr > 384000 || ch == 0 ||
        ch > dkp_audio::MAX_CHANNELS || period < 16 || period > 8192 || capacity < 4 * period ||
        capacity > dkp_audio::MAX_CAPACITY)
        return 2;
    dkp_audio::Mapping map;
    if (!map.create(ring.c_str(), dkp_audio::file_size(capacity, ch))) return 4;
    Header* h = new (map.data()) Header();
    std::memcpy(h->magic, dkp_audio::MAGIC, 8);
    h->version = dkp_audio::VERSION;
    h->header_size = (std::uint32_t)sizeof(Header);
    h->sample_rate = sr; h->channels = ch; h->period = period; h->capacity = capacity;
    h->flags = (!play.empty() ? dkp_audio::FLAG_PLAYBACK : 0) | (!rec.empty() ? dkp_audio::FLAG_CAPTURE : 0);
    h->state.store(dkp_audio::STARTING);
    g_hdr = h;
    g_ch = ch;
    g_capacity = capacity;
    g_pb = reinterpret_cast<float*>(static_cast<char*>(map.data()) + sizeof(Header));
    g_cap = reinterpret_cast<float*>(static_cast<char*>(map.data()) + sizeof(Header) + dkp_audio::ring_bytes(capacity, ch));

    std::thread worker;
#ifdef DKP_HAVE_MINIAUDIO
    ma_context ctx;
    ma_device dev, lb;
    bool dev_ok = false, lb_ok = false;
#endif
    if (test_null) {
        std::snprintf(h->device_name, sizeof(h->device_name), "DKP test clock (not a sound card)");
        const bool p = (h->flags & dkp_audio::FLAG_PLAYBACK) != 0, r = (h->flags & dkp_audio::FLAG_CAPTURE) != 0;
        worker = std::thread(test_null_clock, sr, period, p, r);
        h->state.store(dkp_audio::RUNNING, std::memory_order_release);
    } else {
#ifdef DKP_HAVE_MINIAUDIO
        if (init_context(&ctx) != MA_SUCCESS) return 3;
        const bool loopback = rec.rfind("loopback:", 0) == 0;
        std::string loop_src = loopback ? rec.substr(9) : std::string();
        if (loopback) rec.clear();                            // the main device is playback (or loopback alone)
        ma_device_type type = !play.empty() && !rec.empty() ? ma_device_type_duplex
                              : !play.empty() ? ma_device_type_playback : ma_device_type_capture;
        ma_device_config cfg = ma_device_config_init(type);
        ma_device_id pid, cid;
        std::string name;
        if (!play.empty()) {
            if (!resolve(&ctx, play, true, &pid, &name)) { ma_context_uninit(&ctx); return 3; }
            cfg.playback.pDeviceID = &pid; cfg.playback.format = ma_format_f32; cfg.playback.channels = ch;
        }
        if (!rec.empty()) {
            if (!resolve(&ctx, rec, false, &cid, &name)) { ma_context_uninit(&ctx); return 3; }
            cfg.capture.pDeviceID = &cid; cfg.capture.format = ma_format_f32; cfg.capture.channels = ch;
        }
        cfg.sampleRate = sr;
        cfg.periodSizeInFrames = period;
        cfg.wasapi.usage = ma_wasapi_usage_pro_audio;
        cfg.dataCallback = data_callback;
        cfg.notificationCallback = notification;
        ma_device_id lid;
        if (loopback) {
            if (!resolve(&ctx, loop_src, true, &lid, &name)) { ma_context_uninit(&ctx); return 3; }
            h->flags |= dkp_audio::FLAG_CAPTURE;
            ma_device_config lc = ma_device_config_init(ma_device_type_loopback);
            lc.capture.pDeviceID = &lid; lc.capture.format = ma_format_f32; lc.capture.channels = ch;
            lc.sampleRate = sr; lc.periodSizeInFrames = period;
            lc.wasapi.usage = ma_wasapi_usage_pro_audio;
            lc.dataCallback = play.empty() ? data_callback : loopback_callback;
            lc.notificationCallback = notification;
            if (ma_device_init(&ctx, &lc, &lb) != MA_SUCCESS) { ma_context_uninit(&ctx); return 3; }
            lb_ok = true;
        }
        if (!play.empty() || !rec.empty()) {
            if (ma_device_init(&ctx, &cfg, &dev) != MA_SUCCESS) {
                if (lb_ok) ma_device_uninit(&lb);
                ma_context_uninit(&ctx);
                return 3;
            }
            dev_ok = true;
        }
        std::snprintf(h->device_name, sizeof(h->device_name), "%s", name.c_str());
        if (lb_ok && ma_device_start(&lb) != MA_SUCCESS) return 3;
        if (dev_ok && ma_device_start(&dev) != MA_SUCCESS) return 3;
        h->state.store(dkp_audio::RUNNING, std::memory_order_release);
#else
        return 3;
#endif
    }
    std::printf("{\"ready\":true,\"device\":\"%s\"}\n", test_null ? "test-null" : "device");
    std::fflush(stdout);
    // stdin: "stop" or EOF stops the broker; the engine can also set h->stop
    std::thread reader([] {
        std::string line;
        while (std::getline(std::cin, line)) {
            if (line == "stop") break;
        }
        g_stop.store(true);
    });
    reader.detach();
    while (!g_stop.load() && !h->stop.load(std::memory_order_acquire))
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    g_stop.store(true);
    if (worker.joinable()) worker.join();
#ifdef DKP_HAVE_MINIAUDIO
    if (dev_ok) ma_device_uninit(&dev);
    if (lb_ok) ma_device_uninit(&lb);
    if (dev_ok || lb_ok) ma_context_uninit(&ctx);
#endif
    if (h->state.load() == dkp_audio::RUNNING) h->state.store(dkp_audio::STOPPED, std::memory_order_release);
    std::fflush(stdout);
    std::_Exit(0);   // the stdin reader thread may still block in getline: do not wait for it
}
