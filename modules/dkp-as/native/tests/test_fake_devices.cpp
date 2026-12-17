// tests/test_fake_devices.cpp — Gate 6B / AS6R-05 / AS6-03.
//
// Verifies selectable fake devices A/B produce REALLY DIFFERENT streams (440 vs
// 880 Hz) through the same C++ callback/engine/Input-node path; an unsupported
// device_id is rejected; capture-only mode reports is_input. Physical device
// open is NOT_RUN_HARDWARE (separate hardware script).
#include "dkpas/device.h"
#include "dkpas/engine.h"
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <thread>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

static double freq_of(const float* interl, uint32_t frames, uint32_t sr) {
    int zc = 0;
    for (uint32_t i = 1; i < frames; ++i) {
        float cur = interl[i * 2], prev = interl[(i - 1) * 2];
        if ((cur >= 0.0f) != (prev >= 0.0f)) ++zc;
    }
    return (zc / 2.0) * ((double)sr / frames);
}

static dkpas_engine_t* mk_engine_with_input_graph() {
    auto* e = dkpas_engine_create(48000, 2, 256);
    dkpas_engine_open(e); dkpas_engine_start(e);
    auto* g = dkpas_graph_create(48000, 2);
    dkpas_graph_add_input(g, "in", "master");   // route device input -> master
    dkpas_graph_prepare(g);
    dkpas_engine_set_graph(e, g);
    return e;
}

int main() {
    // --- unsupported device_id rejected ---
    {
        auto* e = dkpas_engine_create(48000, 2, 256);
        dkpas_engine_open(e);
        auto* d = dkpas_device_open(e, "bogus_device_xyz", DKPAS_DEV_PLAYBACK);
        REQUIRE(d == nullptr);  // unknown id rejected, not silently default
        dkpas_engine_shutdown(e);
    }

    // --- fakeA vs fakeB: really different streams (440 vs 880 Hz) ---
    double fA = 0, fB = 0;
    for (int trial = 0; trial < 2; ++trial) {
        const char* id = (trial == 0) ? "fakeA" : "fakeB";
        auto* e = mk_engine_with_input_graph();
        auto* d = dkpas_device_open(e, id, DKPAS_DEV_CAPTURE);
        REQUIRE(d);
        char be[16] = {};
        dkpas_device_get_backend(d, be, sizeof(be));
        REQUIRE(std::strcmp(be, id) == 0);
        dkpas_device_info_t info{};
        dkpas_device_get_info(d, &info);
        REQUIRE(info.is_input == 1);  // capture mode
        REQUIRE(dkpas_device_start(d) == DKPAS_OK);
        // let the driver produce several blocks
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        dkpas_device_stop(d);
        float blk[256 * 2];
        int n = dkpas_device_test_get_last_block(d, blk, 256);
        REQUIRE(n == 256);
        double f = freq_of(blk, 256, 48000);
        if (trial == 0) fA = f; else fB = f;
        std::printf("%s: measured freq = %.1f Hz\n", id, f);
        dkpas_device_close(d);
        dkpas_engine_shutdown(e);
    }
    // fakeA ~440, fakeB ~880 — really different streams
    REQUIRE(fA > 350.0 && fA < 530.0);
    REQUIRE(fB > 700.0 && fB < 1060.0);
    REQUIRE(fB > fA * 1.5);

    std::puts("PASS: AS6R-05/6B — fake devices A/B produce different streams; unsupported id rejected; capture mode correct");
    return 0;
}
