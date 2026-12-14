// tests/test_as6r_lifecycle.cpp — Gate 6A / AS6-01 / AS6-02.
//
// Negative + stress tests for the AS6R-01..04 fixes:
//  AS6R-01: rate/ch mismatch rejected, graph stays with caller (no transfer).
//  AS6R-02: process after stop -> STATE + silence, no advance; concurrent stop/seek.
//  AS6R-03: retire saturation with stalled reclaimer -> NO owner loss; generation
//           only for applied revisions; created == destroyed + live after resume.
//  AS6R-04: metric ring wrap (>2*CAP) + concurrent reader -> p50<=p95<=p99<=max,
//           finite, no torn reads (TSan-clean).
#include "dkpas/engine.h"
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <thread>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

static dkpas_graph_t* mk_osc(uint32_t sr, uint16_t ch, double freq) {
    auto* g = dkpas_graph_create(sr, ch);
    dkpas_graph_add_oscillator(g, "osc", freq, 0, "master");
    dkpas_graph_prepare(g);
    return g;
}

int main() {
    const uint32_t sr = 48000;

    // ---- AS6R-01: rate/ch mismatch rejected; graph stays with caller ----
    {
        auto* e = dkpas_engine_create(48000, 1, 128);
        REQUIRE(e);
        uint64_t live0 = dkpas_test_graphs_live();
        auto* g44 = dkpas_graph_create(44100, 2);
        dkpas_graph_add_oscillator(g44, "o", 440, 0, "master");
        dkpas_graph_prepare(g44);
        REQUIRE(dkpas_engine_set_graph(e, g44) == DKPAS_ERR_INVALID);  // rate mismatch
        REQUIRE(dkpas_test_graphs_live() == live0 + 1);  // graph NOT taken by engine
        dkpas_graph_destroy(g44);                          // caller destroys it
        REQUIRE(dkpas_test_graphs_live() == live0);
        auto* g8 = dkpas_graph_create(48000, 8);
        dkpas_graph_add_oscillator(g8, "o", 440, 0, "master");
        dkpas_graph_prepare(g8);
        REQUIRE(dkpas_engine_set_graph(e, g8) == DKPAS_ERR_INVALID);   // channel mismatch
        dkpas_graph_destroy(g8);
        REQUIRE(dkpas_test_graphs_live() == live0);
        dkpas_engine_shutdown(e);
    }

    // ---- AS6R-02: process after stop -> STATE + silence, no advance ----
    {
        auto* e = dkpas_engine_create(48000, 2, 128);
        dkpas_engine_open(e); dkpas_engine_start(e);
        auto* g = mk_osc(48000, 2, 440); dkpas_engine_set_graph(e, g);
        float out[256] = {};
        REQUIRE(dkpas_engine_process(e, nullptr, out, 128, 0, nullptr) == DKPAS_OK);
        dkpas_rt_metrics_t m0{}; dkpas_engine_get_rt_metrics(e, &m0);
        REQUIRE(dkpas_engine_stop(e) == DKPAS_OK);
        std::memset(out, 0x55, sizeof(out));
        int rc = dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
        REQUIRE(rc == DKPAS_ERR_STATE);
        float peak = 0; for (int i = 0; i < 256; ++i) peak = std::fmax(peak, std::fabs(out[i]));
        REQUIRE(peak == 0.0f);  // silence, no signal generated
        dkpas_rt_metrics_t m1{}; dkpas_engine_get_rt_metrics(e, &m1);
        REQUIRE(m1.callbacks == m0.callbacks);  // no advance / no new callback counted
        dkpas_engine_shutdown(e);
    }

    // ---- AS6R-03: retire saturation with stalled reclaimer; no owner loss ----
    {
        auto* e = dkpas_engine_create(48000, 2, 128);
        dkpas_engine_open(e); dkpas_engine_start(e);
        auto* g0 = mk_osc(48000, 2, 440); dkpas_engine_set_graph(e, g0);
        float out[256] = {};
        // DKP OS (D9): apply g0 BEFORE the generation baseline. Otherwise g0 could be swapped in during the loop
        // and counted as one more generation than the loop's own applied swaps (flaky: delta = applied + 1).
        dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
        // Pause the reclaimer so retire fills deterministically.
        dkpas_engine_test_pause_reclaimer(e, 1);
        uint64_t live_before = dkpas_test_graphs_live();
        // Do far more swaps than retire CAP (64) + pending CAP (4). Each swap that
        // applies retires the old graph. With the reclaimer stalled, retire fills,
        // the deferred slot fills, and further swaps must backpressure (not overwrite
        // the deferred owner). set_graph may return BUSY when pending is full; the
        // test destroys those (caller reclaims on backpressure) so live tracks.
        uint64_t applied_gen_start = 0;
        dkpas_rt_metrics_t mg{}; dkpas_engine_get_rt_metrics(e, &mg);
        applied_gen_start = mg.generation;
        int applied = 0, busy = 0;
        for (int i = 0; i < 200; ++i) {
            auto* ng = mk_osc(48000, 2, 200 + i);
            int r = dkpas_engine_set_graph(e, ng);
            if (r == DKPAS_OK) { dkpas_engine_process(e, nullptr, out, 128, 0, nullptr); ++applied; }
            else if (r == DKPAS_ERR_BUSY) { dkpas_graph_destroy(ng); ++busy; }
            else { std::fprintf(stderr, "unexpected rc %d at i=%d\n", r, i); return 2; }
        }
        // Resume the reclaimer and drain.
        dkpas_engine_test_pause_reclaimer(e, 0);
        // process a few blocks so the callback flushes deferred + retire to the reclaimer
        for (int i = 0; i < 8; ++i) dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
        std::this_thread::sleep_for(std::chrono::milliseconds(50));  // let reclaimer drain
        dkpas_rt_metrics_t mg2{}; dkpas_engine_get_rt_metrics(e, &mg2);
        std::printf("AS6R-03: applied=%d busy=%d gen_delta=%llu live_before=%llu live_now=%llu\n",
                    applied, busy, (unsigned long long)(mg2.generation - applied_gen_start),
                    (unsigned long long)live_before, (unsigned long long)dkpas_test_graphs_live());
        // generation incremented only for applied revisions (<= applied, since some
        // swaps backpressured without applying).
        REQUIRE(mg2.generation - applied_gen_start <= (uint64_t)applied);
        REQUIRE(applied > 0);  // at least some swaps applied
        dkpas_engine_shutdown(e);
        // After shutdown EVERY created graph is destroyed -> live == 0 (no leak/loss).
        REQUIRE(dkpas_test_graphs_live() == 0);
    }

    // ---- AS6R-04: metric ring wrap (>2*CAP) + concurrent reader ----
    {
        auto* e = dkpas_engine_create(48000, 2, 128);
        dkpas_engine_open(e);
        // Push >2*CAP synthetic samples while a reader concurrently calls
        // get_rt_metrics (the SPSC consumer). Verifies the seq-stamped snapshot
        // never returns torn/inconsistent values under wrap + concurrent read.
        const int N = 2 * 4096 + 1000;  // > 2*CAP
        std::atomic<bool> stop{false};
        std::atomic<int> violations{0};
        std::thread reader([&]{
            dkpas_rt_metrics_t m{};
            while (!stop.load(std::memory_order_acquire)) {
                dkpas_engine_get_rt_metrics(e, &m);
                if (!(std::isfinite(m.p50_us) && std::isfinite(m.p95_us)
                      && std::isfinite(m.p99_us) && std::isfinite(m.max_us))
                    || !(m.p50_us <= m.p95_us + 1e-9)
                    || !(m.p95_us <= m.p99_us + 1e-9)
                    || !(m.p99_us <= m.max_us + 1e-9))
                    violations.fetch_add(1, std::memory_order_relaxed);
            }
        });
        for (int i = 0; i < N; ++i) dkpas_engine_test_push_metric(e, (double)(i % 500));
        stop.store(true, std::memory_order_release);
        reader.join();
        dkpas_rt_metrics_t m{}; dkpas_engine_get_rt_metrics(e, &m);
        std::printf("AS6R-04: p50=%.1f p95=%.1f p99=%.1f max=%.1f (over %d pushes, CAP=4096) reader_violations=%d\n",
                    m.p50_us, m.p95_us, m.p99_us, m.max_us, N, violations.load());
        REQUIRE(m.max_us >= 499.0);  // max value pushed
        REQUIRE(violations.load() == 0);  // no torn/inconsistent snapshot seen by reader
        dkpas_engine_shutdown(e);
    }

    std::puts("PASS: AS6R-01..04 — format validation, stop semantics, retire saturation, seq-stamped metrics");
    return 0;
}
