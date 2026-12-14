// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// tests/test_d6_capture.cpp — DKP OS D6 (AS8R-06): capture overflow drops whole blocks, never part of a frame.
// Supplier v0.7.0 pushed sample by sample: an overflow in the middle of a block dropped part of a frame and the
// rest of the file had left and right swapped. Input here: left = +x, right = -x; after a forced overflow every
// written frame must still satisfy right == -left. Also: start frame and frame counts of the capture.
#include "dkpas/engine.h"
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <thread>
#include <chrono>
#include <vector>

#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); return 2; } } while (0)

int main() {
    const uint32_t SR = 48000, BS = 256;
    auto* e = dkpas_engine_create(SR, 2, BS);
    REQUIRE(e && dkpas_engine_open(e) == DKPAS_OK && dkpas_engine_start(e) == DKPAS_OK);
    auto* g = dkpas_graph_create(SR, 2);
    REQUIRE(dkpas_graph_add_input(g, "in", "master") == DKPAS_OK && dkpas_graph_prepare(g) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);
    std::vector<float> in(BS * 2), out(BS * 2);
    float out0[BS * 2];
    // advance the position first: the take must not start at 0
    for (int b = 0; b < 10; ++b) REQUIRE(dkpas_engine_process(e, in.data(), out0, BS, 0, nullptr) == DKPAS_OK);
    const char* path = "d6_capture_test.wav";
    std::remove(path);
    REQUIRE(dkpas_engine_start_capture(e, path) == DKPAS_OK);
    dkpas_engine_test_pause_capture_writer(e, 1);
    uint64_t k = 0;
    for (int b = 0; b < 1200; ++b) {                       // ~6.4 s of input into a ~2 s ring -> overflow
        for (uint32_t i = 0; i < BS; ++i, ++k) {
            float x = 0.5f * (float)std::sin(0.01 * (double)k) + 0.001f;
            in[i * 2] = x; in[i * 2 + 1] = -x;
        }
        REQUIRE(dkpas_engine_process(e, in.data(), out.data(), BS, 0, nullptr) == DKPAS_OK);
    }
    dkpas_engine_test_pause_capture_writer(e, 0);
    REQUIRE(dkpas_engine_stop_capture(e) == DKPAS_OK);
    int64_t start = -2; uint64_t written = 0, dropped = 0; uint16_t ch = 0;
    REQUIRE(dkpas_engine_get_capture_info(e, &start, &written, &dropped, &ch) == DKPAS_OK);
    std::printf("start=%lld written=%llu dropped=%llu ch=%u\n", (long long)start, (unsigned long long)written,
                (unsigned long long)dropped, ch);
    REQUIRE(start == 10 * BS && ch == 2);
    REQUIRE(dropped > 0 && dropped % BS == 0);              // whole blocks
    REQUIRE(written + dropped == 1200ull * BS);
    // every frame in the file: right == -left (no partial frame anywhere)
    std::FILE* f = std::fopen(path, "rb");
    REQUIRE(f);
    unsigned char hdr[44];
    REQUIRE(std::fread(hdr, 1, 44, f) == 44);
    uint32_t data_size; std::memcpy(&data_size, hdr + 40, 4);
    REQUIRE(data_size == written * 2 * 3);
    unsigned char fr[6];
    uint64_t frames = 0;
    while (std::fread(fr, 1, 6, f) == 6) {
        int32_t l = fr[0] | (fr[1] << 8) | (fr[2] << 16); if (l & 0x800000) l -= 0x1000000;
        int32_t r = fr[3] | (fr[4] << 8) | (fr[5] << 16); if (r & 0x800000) r -= 0x1000000;
        REQUIRE(std::abs(l + r) <= 1);
        ++frames;
    }
    std::fclose(f);
    REQUIRE(frames == written);
    std::remove(path);
    dkpas_engine_shutdown(e);
    std::printf("test_d6_capture: PASS\n");
    return 0;
}
