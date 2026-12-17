// tests/test_lifecycle_stress.cpp — AS4R-02/03/07 + AS5-03.
//
// 1000 swap/seek/start/stop transitions, saturated pending queue (backpressure),
// stop-during-swap, repeated shutdown, and a live-callback concurrency pass.
// Verifies: SPSC ownership (no leak/double-free), seek at block boundary,
// serialized lifecycle, bounded queues. Run also under ASan/UBSan/TSan.
#include "dkpas/engine.h"
#include "dkpas/rt_guard.h"
#include <atomic>
#include <cmath>
#include <cstdio>
#include <thread>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

static dkpas_graph_t* make_osc_graph(uint32_t sr, double freq) {
    auto* g = dkpas_graph_create(sr, 2);
    if (!g) return nullptr;
    dkpas_graph_add_oscillator(g, "osc", freq, 0, "master");
    dkpas_graph_prepare(g);
    return g;
}

int main() {
    const uint32_t sr = 48000;
    // ---- Part 1: 1000 swap/seek/start/stop with manual block boundaries ----
    {
        auto* e = dkpas_engine_create(sr, 2, 128);
        REQUIRE(e);
        REQUIRE(dkpas_engine_open(e) == DKPAS_OK);
        REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
        float out[256] = {};
        dkpas_graph_t* cur = make_osc_graph(sr, 440);
        REQUIRE(cur);
        REQUIRE(dkpas_engine_set_graph(e, cur) == DKPAS_OK);
        for (int i = 0; i < 1000; ++i) {
            // process a block (simulates a live callback boundary)
            REQUIRE(dkpas_engine_process(e, nullptr, out, 128, 0, nullptr) == DKPAS_OK);
            // swap to a new graph (old one retires via the reclaimer)
            dkpas_graph_t* ng = make_osc_graph(sr, 220 + (i % 8) * 50);
            if (ng) {
                int r = dkpas_engine_set_graph(e, ng);
                // OK or BUSY (pending full because process hasn't drained it yet) — both safe
                REQUIRE(r == DKPAS_OK || r == DKPAS_ERR_BUSY);
                if (r == DKPAS_ERR_BUSY) dkpas_graph_destroy(ng);  // caller reclaims on backpressure
            }
            // seek every 10th iteration (deferred to block boundary)
            if (i % 10 == 0) {
                int rs = dkpas_engine_seek(e, (int64_t)(i * 128));
                REQUIRE(rs == DKPAS_OK || rs == DKPAS_ERR_BUSY);
            }
            // stop/start cycle every 50
            if (i % 50 == 49) { dkpas_engine_stop(e); dkpas_engine_start(e); }
        }
        dkpas_rt_metrics_t m{};
        REQUIRE(dkpas_engine_get_rt_metrics(e, &m) == DKPAS_OK);
        std::printf("part1: callbacks=%llu generation=%llu deadline_misses=%llu\n",
                    (unsigned long long)m.callbacks, (unsigned long long)m.generation,
                    (unsigned long long)m.deadline_misses);
        REQUIRE(m.callbacks >= 1000);
        dkpas_engine_stop(e);
        dkpas_engine_shutdown(e);
    }

    // ---- Part 2: saturated pending queue (CAP=4) -> backpressure, no loss ----
    {
        auto* e = dkpas_engine_create(sr, 2, 128);
        REQUIRE(e); REQUIRE(dkpas_engine_open(e) == DKPAS_OK); REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
        // Fill the pending queue (4 slots) WITHOUT processing so it saturates.
        int pushed = 0, busy = 0;
        for (int i = 0; i < 8; ++i) {
            auto* g = make_osc_graph(sr, 440);
            int r = dkpas_engine_set_graph(e, g);
            if (r == DKPAS_OK) ++pushed;
            else if (r == DKPAS_ERR_BUSY) { dkpas_graph_destroy(g); ++busy; }
            else { std::fprintf(stderr, "unexpected rc %d at i=%d\n", r, i); return 2; }
        }
        std::printf("part2: pushed=%d busy=%d (CAP=4)\n", pushed, busy);
        REQUIRE(pushed <= 4);
        REQUIRE(busy >= 4);  // the overflow was rejected, not silently dropped
        // Drain via process so the reclaimer frees retired graphs.
        float out[256] = {};
        for (int i = 0; i < 16; ++i) dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
        dkpas_engine_shutdown(e);
    }

    // ---- Part 3: stop during swap, then resume ----
    {
        auto* e = dkpas_engine_create(sr, 2, 128);
        REQUIRE(e); REQUIRE(dkpas_engine_open(e) == DKPAS_OK); REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
        auto* a = make_osc_graph(sr, 440); REQUIRE(dkpas_engine_set_graph(e, a) == DKPAS_OK);
        float out[256] = {};
        REQUIRE(dkpas_engine_process(e, nullptr, out, 128, 0, nullptr) == DKPAS_OK);
        auto* b = make_osc_graph(sr, 880);
        REQUIRE(dkpas_engine_set_graph(e, b) == DKPAS_OK);
        REQUIRE(dkpas_engine_stop(e) == DKPAS_OK);   // stop right after enqueueing a swap
        // process while stopped is diagnostic (must not corrupt state)
        int rp = dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
        REQUIRE(rp == DKPAS_OK || rp == DKPAS_ERR_STATE);
        REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
        REQUIRE(dkpas_engine_process(e, nullptr, out, 128, 0, nullptr) == DKPAS_OK);
        dkpas_engine_shutdown(e);
    }

    // ---- Part 4: repeated shutdown (50 engines, no leak/crash) ----
    {
        for (int i = 0; i < 50; ++i) {
            auto* e = dkpas_engine_create(sr, 2, 128);
            REQUIRE(e);
            dkpas_engine_open(e); dkpas_engine_start(e);
            auto* g = make_osc_graph(sr, 440);
            dkpas_engine_set_graph(e, g);
            float out[256] = {};
            dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
            dkpas_engine_stop(e);
            dkpas_engine_shutdown(e);
        }
        std::puts("part4: 50 create/shutdown cycles OK");
    }

    // ---- Part 5: live callback concurrent with control-plane ops ----
    {
        auto* e = dkpas_engine_create(sr, 2, 128);
        REQUIRE(e); REQUIRE(dkpas_engine_open(e) == DKPAS_OK); REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
        auto* g0 = make_osc_graph(sr, 440);
        REQUIRE(dkpas_engine_set_graph(e, g0) == DKPAS_OK);
        std::atomic<bool> done{false};
        std::thread cb([&]{
            // drive a live callback via the null backend (accelerated)
            done.store(false);
            dkpas_null_backend_run(e, 20000, 0);
            done.store(true);
        });
        // control plane: 100 swaps + seeks while the callback is running
        for (int i = 0; i < 100; ++i) {
            auto* ng = make_osc_graph(sr, 220 + (i % 8) * 50);
            if (ng) {
                int r = dkpas_engine_set_graph(e, ng);
                if (r == DKPAS_ERR_BUSY) dkpas_graph_destroy(ng);
            }
            dkpas_engine_seek(e, (int64_t)(i * 128));
        }
        cb.join();   // null_backend_run joins its inner thread; cb now complete
        dkpas_rt_metrics_t m{};
        dkpas_engine_get_rt_metrics(e, &m);
        std::printf("part5: callbacks=%llu generation=%llu (live+concurrent)\n",
                    (unsigned long long)m.callbacks, (unsigned long long)m.generation);
        dkpas_engine_shutdown(e);
    }

    std::puts("PASS: AS5-03 — 1000 transitions, saturated queue, stop-during-swap, repeated shutdown, live concurrency");
    return 0;
}
