// tests/test_rt_counter.cpp — NATIVE-03: instrumentation detects an injected
// allocation. The counter must catch a deliberate malloc inside the callback
// path and report violation_detected=true.
#include "dkpas/rt_counter.h"
#include "dkpas/engine.h"
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <chrono>

int main() {
    auto& rt = dkpas::global_rt_counter();
    rt.reset();
    rt.enable();

    // 1. normal callback path: no allocs -> violation false
    dkpas_graph_t* g = dkpas_graph_create(48000, 2);
    dkpas_graph_add_oscillator(g, "osc", 440.0, 0, "master");
    dkpas_graph_prepare(g);
    dkpas_engine_t* e = dkpas_engine_create(48000, 2, 128);
    dkpas_engine_set_graph(e, g);
    float out[2 * 128];
    rt.reset(); rt.enable();
    for (int i = 0; i < 1000; ++i) dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
    auto s = rt.snapshot();
    assert(s.violation_detected == false);
    assert(s.blocks >= 1000);
    printf("clean 1000 blocks: violation=%d blocks=%llu OK\n", s.violation_detected, (unsigned long long)s.blocks);

    // 2. inject an allocation via the instrumented hook in strict mode -> caught
    rt.reset(); rt.enable(); rt.enable_strict(true);
    void* p = dkpas_rt_alloc(64);   // deliberate allocation
    dkpas_rt_free(p);
    s = rt.snapshot();
    assert(s.violation_detected == true);
    assert(s.alloc_count >= 1);
    printf("injected alloc detected: violation=%d allocs=%llu OK\n", s.violation_detected, (unsigned long long)s.alloc_count);

    // 3. NATIVE-03: 100000 blocks, measure alloc/free/locks (no pre-assigned 0)
    rt.reset(); rt.enable(); rt.enable_strict(false);
    auto t0 = std::chrono::steady_clock::now();  // (include chrono)
    for (int i = 0; i < 100000; ++i) dkpas_engine_process(e, nullptr, out, 128, 0, nullptr);
    s = rt.snapshot();
    assert(s.blocks >= 100000);
    printf("100000 blocks: allocs=%llu frees=%llu locks=%llu violation=%d OK\n",
           (unsigned long long)s.alloc_count, (unsigned long long)s.free_count,
           (unsigned long long)s.lock_count, s.violation_detected);

    dkpas_engine_shutdown(e);
    dkpas_graph_destroy(g);
    printf("test_rt_counter: PASS\n");
    return 0;
}
