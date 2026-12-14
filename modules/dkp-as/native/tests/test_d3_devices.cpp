// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// tests/test_d3_devices.cpp — DKP OS D3 (AS8R-03): device ids select a device, no silent default.
//
// Supplier v0.7.0: enumerate produced "playback/N" and open ignored N (always the default device); an id that
// was not resolvable still opened the default. Here: stable ids, the id resolves or the open is refused,
// default flag and backend are reported, a null device reports running/lost state. Physical devices are
// exercised only when the machine has them (NOT_RUN_HARDWARE otherwise — printed, not faked).
#include "dkpas/device.h"
#include "dkpas/engine.h"
#include <cctype>
#include <cstdio>
#include <cstring>
#include <set>
#include <string>
#include <thread>
#include <chrono>

#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); return 2; } } while (0)

static bool well_formed(const char* id, const char* kind) {
    std::string s(id), k = std::string(kind) + ":";
    if (s.rfind(k, 0) != 0) return false;
    if (s.size() < k.size() + 16 + 2) return false;
    for (size_t i = k.size(); i < k.size() + 16; ++i)
        if (!std::isxdigit((unsigned char)s[i])) return false;
    return s[k.size() + 16] == ':';
}

int main() {
    REQUIRE(dkpas_device_info_size() == sizeof(dkpas_device_info_t));
    dkpas_device_info_t a[64], b[64];
    uint32_t na = 0, nb = 0;
    int ra = dkpas_device_enumerate(a, 64, &na);
    int rb = dkpas_device_enumerate(b, 64, &nb);
    REQUIRE(ra == DKPAS_OK || ra == DKPAS_ERR_UNSUPPORTED);
    REQUIRE(ra == rb && na == nb);
    std::set<std::string> ids;
    int def_out = 0, def_in = 0;
    for (uint32_t i = 0; i < na; ++i) {
        REQUIRE(std::strcmp(a[i].id, b[i].id) == 0);                 // stable between enumerations
        REQUIRE(well_formed(a[i].id, a[i].is_output ? "playback" : "capture"));
        REQUIRE(ids.insert(a[i].id).second);                          // unique
        def_out += a[i].is_output && a[i].is_default;
        def_in += a[i].is_input && a[i].is_default;
        std::printf("device %s [%s]%s %s\n", a[i].id, a[i].backend, a[i].is_default ? " (default)" : "", a[i].name);
    }
    REQUIRE(def_out <= 1 && def_in <= 1);

    auto* e = dkpas_engine_create(48000, 2, 256);
    REQUIRE(e && dkpas_engine_open(e) == DKPAS_OK);
    // ids that do not resolve are refused — never the default device in disguise
    REQUIRE(dkpas_device_open(e, "playback:0000000000000000:0", DKPAS_DEV_PLAYBACK) == nullptr);
    REQUIRE(dkpas_device_open(e, "playback/9999", DKPAS_DEV_PLAYBACK) == nullptr);
    REQUIRE(dkpas_device_open(e, "speakers", DKPAS_DEV_PLAYBACK) == nullptr);
    REQUIRE(dkpas_device_open(e, "capture:0000000000000000:0", DKPAS_DEV_CAPTURE) == nullptr);
    for (uint32_t i = 0; i < na; ++i) {                               // wrong direction is refused
        if (a[i].is_input) REQUIRE(dkpas_device_open(e, a[i].id, DKPAS_DEV_PLAYBACK) == nullptr);
        if (a[i].is_output) REQUIRE(dkpas_device_open(e, a[i].id, DKPAS_DEV_CAPTURE) == nullptr);
    }

    // explicit test device: running / not lost; stop -> not running, still not lost
    REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
    auto* nd = dkpas_device_open(e, "fakeA", DKPAS_DEV_NULL);
    REQUIRE(nd);
    int running = -1, lost = -1;
    REQUIRE(dkpas_device_get_state(nd, &running, &lost) == DKPAS_OK && running == 0 && lost == 0);
    REQUIRE(dkpas_device_start(nd) == DKPAS_OK);
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    REQUIRE(dkpas_device_get_state(nd, &running, &lost) == DKPAS_OK && running == 1 && lost == 0);
    REQUIRE(dkpas_device_stop(nd) == DKPAS_OK);
    REQUIRE(dkpas_device_get_state(nd, &running, &lost) == DKPAS_OK && running == 0 && lost == 0);
    dkpas_device_close(nd);
    REQUIRE(dkpas_device_get_state(nullptr, &running, &lost) == DKPAS_ERR_INVALID);

    // a physical output selected by id (only where the machine has one)
    const dkpas_device_info_t* out = nullptr;
    for (uint32_t i = 0; i < na; ++i) if (a[i].is_output) { out = &a[i]; break; }
    if (out) {
        auto* pd = dkpas_device_open(e, out->id, DKPAS_DEV_PLAYBACK);
        if (pd) {
            char be[16] = {0};
            REQUIRE(dkpas_device_get_backend(pd, be, sizeof(be)) == DKPAS_OK && std::strcmp(be, "miniaudio") == 0);
            dkpas_device_close(pd);                                   // opened, never started: no sound
            std::printf("physical output opened by id: %s\n", out->id);
        } else {
            std::printf("physical output %s present but busy/unavailable (typed refusal)\n", out->id);
        }
    } else {
        std::printf("NOT_RUN_HARDWARE: no physical output device on this machine\n");
    }
    dkpas_engine_shutdown(e);
    std::printf("test_d3_devices: PASS\n");
    return 0;
}
