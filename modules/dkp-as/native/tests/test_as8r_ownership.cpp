// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// tests/test_as8r_ownership.cpp — AS8R-01 (DKP-DEV-011 D1): graph ownership, device teardown, shutdown.
//
//  1. a transferred graph: dkpas_graph_destroy is a no-op, the engine frees it exactly once;
//  2. double destroy of a caller-owned graph: second call refused (no use-after-free);
//  3. shutdown with a running device still bound: the device is stopped and detached first, a later
//     device_close is safe, device_start after shutdown is refused;
//  4. 1000 swaps with the reclaimer + 100 create/shutdown cycles: graphs_live returns to baseline;
//  5. shutdown with a pending (not yet applied) swap and with an active capture;
//  6. a graph of a different rate is rejected and stays with the caller.
#include "dkpas/device.h"
#include "dkpas/engine.h"
#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); return 2; } } while (0)

static dkpas_graph_t* mk_osc(uint32_t sr, uint16_t ch, double freq) {
    auto* g = dkpas_graph_create(sr, ch);
    dkpas_graph_add_oscillator(g, "osc", freq, 0, "master");
    dkpas_graph_prepare(g);
    return g;
}

int main(int argc, char** argv) {
    const uint64_t base = dkpas_test_graphs_live();

    // 1. transferred graph: caller destroy is a no-op; shutdown frees it once
    {
        auto* e = dkpas_engine_create(48000, 2, 128);
        REQUIRE(dkpas_engine_open(e) == DKPAS_OK);
        auto* g = mk_osc(48000, 2, 440);
        REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);
        dkpas_graph_destroy(g);                       // refused: the engine owns it
        REQUIRE(dkpas_graph_test_is_live(g) == 1);
        float out[256] = {};
        REQUIRE(dkpas_engine_process_offline(e, nullptr, out, 128, 0, nullptr) == DKPAS_OK);
        dkpas_engine_shutdown(e);
        REQUIRE(dkpas_graph_test_is_live(g) == 0);   // freed by shutdown
        dkpas_graph_destroy(g);                       // stale handle after free: refused, no deref
        REQUIRE(dkpas_test_graphs_live() == base);
    }

    // 2. double destroy of a caller-owned graph
    {
        auto* g = mk_osc(48000, 2, 440);
        dkpas_graph_destroy(g);
        REQUIRE(dkpas_graph_test_is_live(g) == 0);
        dkpas_graph_destroy(g);                       // second call: refused
        REQUIRE(dkpas_test_graphs_live() == base);
    }

    // 3. shutdown while a device is running and still bound to the engine
    {
        auto* e = dkpas_engine_create(48000, 2, 128);
        dkpas_engine_open(e);
        REQUIRE(dkpas_engine_set_graph(e, mk_osc(48000, 2, 440)) == DKPAS_OK);
        REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
        auto* dev = dkpas_device_open(e, "fakeA", DKPAS_DEV_DUPLEX);
        REQUIRE(dev != nullptr);
        REQUIRE(dkpas_device_start(dev) == DKPAS_OK);
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
        dkpas_engine_shutdown(e);                     // device stopped + detached before anything is freed
        REQUIRE(dkpas_device_start(dev) == DKPAS_ERR_STATE);
        dkpas_device_close(dev);                      // safe after the engine is gone
        REQUIRE(dkpas_test_graphs_live() == base);
    }

    // 4. 1000 swaps with the reclaimer, then 100 create/shutdown cycles
    {
        auto* e = dkpas_engine_create(48000, 2, 64);
        dkpas_engine_open(e);
        dkpas_engine_start(e);
        float out[128] = {};
        int accepted = 0;
        for (int i = 0; i < 1000; ++i) {
            auto* g = mk_osc(48000, 2, 220.0 + (i % 50));
            int rc = dkpas_engine_set_graph(e, g);
            if (rc == DKPAS_OK) ++accepted;
            else { REQUIRE(rc == DKPAS_ERR_BUSY); dkpas_graph_destroy(g); }
            REQUIRE(dkpas_engine_process(e, nullptr, out, 64, 0, nullptr) == DKPAS_OK);
        }
        REQUIRE(accepted >= 900);
        dkpas_engine_shutdown(e);
        REQUIRE(dkpas_test_graphs_live() == base);
        for (int i = 0; i < 100; ++i) {
            auto* e2 = dkpas_engine_create(i % 2 ? 44100 : 48000, 2, 128);
            dkpas_engine_open(e2);
            REQUIRE(dkpas_engine_set_graph(e2, mk_osc(i % 2 ? 44100 : 48000, 2, 330)) == DKPAS_OK);
            dkpas_engine_shutdown(e2);
        }
        REQUIRE(dkpas_test_graphs_live() == base);
    }

    // 5. shutdown with a pending swap and an active capture
    {
        std::string wav = (argc > 1 ? std::string(argv[1]) : std::string(".")) + "/as8r_capture.wav";
        auto* e = dkpas_engine_create(48000, 2, 128);
        dkpas_engine_open(e);
        dkpas_engine_start(e);
        REQUIRE(dkpas_engine_set_graph(e, mk_osc(48000, 2, 440)) == DKPAS_OK);
        float in[256] = {}, out[256] = {};
        REQUIRE(dkpas_engine_process(e, in, out, 128, 0, nullptr) == DKPAS_OK);
        REQUIRE(dkpas_engine_set_graph(e, mk_osc(48000, 2, 880)) == DKPAS_OK);   // pending, not yet applied
        REQUIRE(dkpas_engine_start_capture(e, wav.c_str()) == DKPAS_OK);
        for (int i = 0; i < 10; ++i) dkpas_engine_process(e, in, out, 128, 0, nullptr);
        dkpas_engine_shutdown(e);                     // capture finalized, graphs freed once
        REQUIRE(dkpas_test_graphs_live() == base);
        std::remove(wav.c_str());
    }

    // 6. different rate: rejected, stays with the caller
    {
        auto* e = dkpas_engine_create(48000, 2, 128);
        dkpas_engine_open(e);
        auto* g = mk_osc(44100, 2, 440);
        REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_ERR_INVALID);
        REQUIRE(dkpas_graph_test_is_live(g) == 1);
        dkpas_graph_destroy(g);
        dkpas_engine_shutdown(e);
        REQUIRE(dkpas_test_graphs_live() == base);
    }
    std::printf("test_as8r_ownership: OK\n");
    return 0;
}
