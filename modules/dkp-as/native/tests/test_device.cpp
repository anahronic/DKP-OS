// tests/test_device.cpp — Gate B / AS4-03 / AS5-05.
//
// Verifies the native device layer: the null device (explicit synthetic driver)
// opens, starts, drives dkpas_engine_process from a C++ callback (callbacks
// increase), reports backend="null", and stops/closes cleanly. enumerate()
// returns either a device count or a typed DKPAS_ERR_UNSUPPORTED (no silent
// fallback). The real miniaudio backend is compiled in (gate: __has_include);
// physical device open is NOT exercised here (NOT_RUN_HARDWARE separately).
#include "dkpas/device.h"
#include "dkpas/engine.h"
#include <chrono>
#include <cstdio>
#include <cstring>
#include <thread>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

int main() {
    const uint32_t sr = 48000;

    // enumerate: typed result (count or UNSUPPORTED) — never a silent sink.
    dkpas_device_info_t infos[8];
    uint32_t n = 0;
    int re = dkpas_device_enumerate(infos, 8, &n);
    REQUIRE(re == DKPAS_OK || re == DKPAS_ERR_UNSUPPORTED);
    std::printf("enumerate: rc=%d n=%u\n", re, n);

    // build an engine + graph so the device has something to drive.
    auto* e = dkpas_engine_create(sr, 2, 256);
    REQUIRE(e);
    REQUIRE(dkpas_engine_open(e) == DKPAS_OK);
    REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
    auto* g = dkpas_graph_create(sr, 2);
    REQUIRE(g);
    REQUIRE(dkpas_graph_add_oscillator(g, "osc", 440, 0, "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);

    // open the explicit null device and run it.
    auto* d = dkpas_device_open(e, nullptr, DKPAS_DEV_NULL);
    REQUIRE(d);
    char backend[16] = {};
    REQUIRE(dkpas_device_get_backend(d, backend, sizeof(backend)) == DKPAS_OK);
    std::printf("backend: %s\n", backend);
    REQUIRE(std::strcmp(backend, "null") == 0);
    dkpas_device_info_t info{};
    REQUIRE(dkpas_device_get_info(d, &info) == DKPAS_OK);
    REQUIRE(info.is_output == 1);

    dkpas_rt_metrics_t m0{};
    dkpas_engine_get_rt_metrics(e, &m0);
    REQUIRE(dkpas_device_start(d) == DKPAS_OK);
    // let the null driver run ~500ms of audio (256-frame blocks at 48k -> ~93 blocks/s)
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    REQUIRE(dkpas_device_stop(d) == DKPAS_OK);
    dkpas_rt_metrics_t m1{};
    dkpas_engine_get_rt_metrics(e, &m1);
    std::printf("callbacks: %llu -> %llu (driver produced %llu blocks)\n",
                (unsigned long long)m0.callbacks, (unsigned long long)m1.callbacks,
                (unsigned long long)(m1.callbacks - m0.callbacks));
    // at least ~40 blocks in 500ms (allow slack) — proves the C++ callback drove the engine
    REQUIRE(m1.callbacks > m0.callbacks + 40);

    uint64_t und = 0, ov = 0;
    dkpas_device_get_xruns(d, &und, &ov);
    std::printf("xruns: underrun=%llu overrun=%llu\n", (unsigned long long)und, (unsigned long long)ov);

    dkpas_device_close(d);
    dkpas_engine_stop(e);
    dkpas_engine_shutdown(e);
    std::puts("PASS: Gate B/AS4-03 — native device layer (null driver) drives engine from C++ callback");
    return 0;
}
