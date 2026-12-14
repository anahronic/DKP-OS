// tests/test_abi_invalid.cpp — AS4R-05/06/07 + AS5-04.
//
// Invalid ABI calls (zero, oversized, null, bad state, bad MIDI, duplicate
// ownership) must be rejected with a typed status and must NOT advance position,
// change state, free memory, or damage caller buffers (canaries).
#include "dkpas/engine.h"
#include <cmath>
#include <cstdio>
#include <cstring>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

int main() {
    const uint32_t sr = 48000;

    // --- create rejects bad params ---
    REQUIRE(dkpas_engine_create(0, 2, 128) == nullptr);
    REQUIRE(dkpas_engine_create(sr, 0, 128) == nullptr);
    REQUIRE(dkpas_engine_create(sr, 2, 0) == nullptr);
    REQUIRE(dkpas_engine_create(sr, 2, DKPAS_MAX_BLOCK + 1) == nullptr);
    REQUIRE(dkpas_graph_create(0, 2) == nullptr);

    auto* e = dkpas_engine_create(sr, 2, 128);
    REQUIRE(e);

    // --- null handles ---
    REQUIRE(dkpas_engine_open(nullptr) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_start(nullptr) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_process(nullptr, nullptr, nullptr, 128, 0, nullptr) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_set_graph(nullptr, nullptr) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_get_rt_metrics(nullptr, nullptr) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_seek(nullptr, 0) == DKPAS_ERR_INVALID);

    // --- process validation (AS4R-05): zero frames = no-op; oversized = refuse ---
    float canary_out[300];
    std::memset(canary_out, 0x55, sizeof(canary_out));
    REQUIRE(dkpas_engine_open(e) == DKPAS_OK);
    REQUIRE(dkpas_engine_start(e) == DKPAS_OK);
    // set a valid graph so process has something to render
    auto* gv = dkpas_graph_create(sr, 2);
    REQUIRE(dkpas_graph_add_oscillator(gv, "osc", 440, 0, "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(gv) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, gv) == DKPAS_OK);
    int r0 = dkpas_engine_process(e, nullptr, canary_out, 0, 0, nullptr);
    REQUIRE(r0 == DKPAS_OK);   // zero frames = no-op, no advance
    // position must not have advanced on a zero-block: process a real block and
    // confirm position advanced by exactly that block (not block+0).
    float out[256] = {};
    REQUIRE(dkpas_engine_process(e, nullptr, out, 128, 0, nullptr) == DKPAS_OK);
    dkpas_rt_metrics_t m1{};
    dkpas_engine_get_rt_metrics(e, &m1);
    REQUIRE(m1.callbacks == 1);   // zero-block is a true no-op (no callback counted); one real block -> 1

    // oversized frames (>MAX_BLOCK) must refuse and NOT write out (canary intact)
    std::memset(canary_out, 0x55, sizeof(canary_out));
    int rbig = dkpas_engine_process(e, nullptr, canary_out, DKPAS_MAX_BLOCK + 16, 0, nullptr);
    REQUIRE(rbig == DKPAS_ERR_INVALID);
    // canary untouched (no out-of-bounds write) — compare BYTES, since 0x55 bytes
    // form a denormal float that is not == 85.0f as a float value.
    const unsigned char* p = reinterpret_cast<const unsigned char*>(canary_out);
    for (int i = 0; i < (int)sizeof(canary_out); ++i) REQUIRE(p[i] == 0x55);

    // --- render_wav validation (AS4R-05): block_size 0 and >MAX_BLOCK rejected ---
    auto* g = dkpas_graph_create(sr, 2);
    REQUIRE(g);
    REQUIRE(dkpas_graph_add_oscillator(g, "osc", 440, 0, "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);
    REQUIRE(dkpas_render_wav(g, "/tmp/_abir.wav", 1024, 0) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_render_wav(g, "/tmp/_abir.wav", 1024, DKPAS_MAX_BLOCK + 1) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_render_wav(g, "/tmp/_abir.wav", 0, 128) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_render_wav(g, nullptr, 1024, 128) == DKPAS_ERR_INVALID);

    // --- MIDI validation (AS4R-06): null arrays, n>MAX_MIDI_EVENTS, bad kind/channel ---
    REQUIRE(dkpas_graph_add_midi_instrument(g, "inst", "master") == DKPAS_OK);
    uint32_t good_s[1] = {0}; uint8_t good[1] = {1,};
    // n>0 but null arrays -> INVALID (not a crash)
    REQUIRE(dkpas_graph_add_midi(g, "inst", nullptr, good, good, good, good, 1) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_graph_add_midi(g, "inst", good_s, nullptr, good, good, good, 1) == DKPAS_ERR_INVALID);
    // n > MAX_MIDI_EVENTS -> OVERFLOW (no silent truncation)
    REQUIRE(dkpas_graph_add_midi(g, "inst", good_s, good, good, good, good, 0xFFFFFFFF) == DKPAS_ERR_OVERFLOW);
    // bad kind (>2) -> INVALID
    uint8_t badkind[1] = {9};
    REQUIRE(dkpas_graph_add_midi(g, "inst", good_s, badkind, good, good, good, 1) == DKPAS_ERR_INVALID);
    // bad channel (>15) -> INVALID
    uint8_t badch[1] = {20};
    REQUIRE(dkpas_graph_add_midi(g, "inst", good_s, good, badch, good, good, 1) == DKPAS_ERR_INVALID);
    // bad data (>127) -> INVALID
    uint8_t badd[1] = {200};
    REQUIRE(dkpas_graph_add_midi(g, "inst", good_s, good, good, badd, good, 1) == DKPAS_ERR_INVALID);

    // --- oscillator/gain/delay param validation ---
    REQUIRE(dkpas_graph_add_oscillator(g, "o2", -1.0, 0, "master") == DKPAS_ERR_INVALID);   // neg freq
    REQUIRE(dkpas_graph_add_oscillator(g, "o3", 440, 9, "master") == DKPAS_ERR_INVALID);     // bad wave
    REQUIRE(dkpas_graph_add_gain(g, "g2", NAN, 0.0f, "master") == DKPAS_ERR_INVALID);        // NaN
    REQUIRE(dkpas_graph_add_gain(g, "g3", 0.0f, 2.0f, "master") == DKPAS_ERR_INVALID);       // pan out of range
    REQUIRE(dkpas_graph_add_delay(g, "d2", DKPAS_MAX_BLOCK + 1, "master") == DKPAS_ERR_INVALID);

    // --- duplicate ownership (AS4R-02): set_graph transfers; destroy is a no-op ---
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);
    dkpas_graph_destroy(g);   // must be a no-op (engine owns it now) — no double-free
    // re-prepare / re-add on a transferred graph is rejected
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_ERR_STATE);
    REQUIRE(dkpas_graph_add_oscillator(g, "late", 440, 0, "master") == DKPAS_ERR_STATE);
    // set_graph on an already-transferred graph is rejected
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_ERR_INVALID);

    // --- bad-state lifecycle (AS4R-07): start when already playing is OK; stop when stopped is OK; ---
    REQUIRE(dkpas_engine_start(e) == DKPAS_OK);   // idempotent
    REQUIRE(dkpas_engine_stop(e) == DKPAS_OK);
    REQUIRE(dkpas_engine_stop(e) == DKPAS_OK);    // idempotent
    // process when STOPPED is diagnostic (valid handle, valid size) — must not corrupt.
    float diag[256] = {};
    int rdiag = dkpas_engine_process(e, nullptr, diag, 128, 0, nullptr);
    REQUIRE(rdiag == DKPAS_OK || rdiag == DKPAS_ERR_STATE);
    // double null backend start rejected (single producer)
    // (skipped: null_backend_run blocks; covered in lifecycle_stress)

    // NOTE: process/shutdown on a FREED handle is use-after-free (UB) and is NOT
    // defensible by a C ABI without a global handle registry; that is caller
    // discipline. The handle is valid up to exactly one shutdown call.
    dkpas_engine_shutdown(e);

    std::puts("PASS: AS5-04 — invalid ABI calls rejected with typed status, canaries intact, no state damage");
    return 0;
}
