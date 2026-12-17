// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// tests/test_d4_params.cpp — DKP OS D4 (AS8R-04): live parameters without a graph swap.
//
// Supplier v0.7.0: every fader move compiled and swapped a whole new graph (voices, delay lines and filter state
// reset; generation +1). Here: gain/pan through a bounded queue, applied at the block start with a per-sample
// ramp; generation unchanged; -60 dB ratio, mute silence, pan, ack sequence, BUSY, invalid values, dropped ids.
#include "dkpas/engine.h"
#include <cmath>
#include <cstdio>
#include <vector>

#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x); return 2; } } while (0)

static const uint32_t SR = 48000, BS = 256;

static double rms(const std::vector<float>& v, int ch, uint32_t from, uint32_t to) {
    double s = 0; uint32_t n = 0;
    for (uint32_t i = from; i < to; ++i) { double x = v[i * 2 + ch]; s += x * x; ++n; }
    return n ? std::sqrt(s / n) : 0.0;
}

static std::vector<float> run(dkpas_engine_t* e, uint32_t blocks) {
    std::vector<float> out(blocks * BS * 2, 0.0f);
    for (uint32_t b = 0; b < blocks; ++b)
        if (dkpas_engine_process(e, nullptr, out.data() + b * BS * 2, BS, 0, nullptr) != DKPAS_OK) out.clear();
    return out;
}

int main() {
    auto* e = dkpas_engine_create(SR, 2, BS);
    REQUIRE(e && dkpas_engine_open(e) == DKPAS_OK && dkpas_engine_start(e) == DKPAS_OK);
    auto* g = dkpas_graph_create(SR, 2);
    REQUIRE(dkpas_graph_add_oscillator(g, "osc", 440.0, 0, "src") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "tgain_t1", 0.0f, 0.0f, "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "tgain_t1", "src") == DKPAS_OK);
    // build-time parameters
    REQUIRE(dkpas_graph_set_param(g, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 0.5f) == DKPAS_OK);
    REQUIRE(dkpas_graph_set_param(g, "nope", DKPAS_PARAM_GAIN_LINEAR, 0.5f) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_graph_set_param(g, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 1.0f) == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);
    REQUIRE(dkpas_graph_set_param(g, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 0.5f) == DKPAS_ERR_STATE);  // engine-owned

    auto ref = run(e, 8);
    REQUIRE(!ref.empty());
    const double r0 = rms(ref, 0, 4 * BS, 8 * BS);
    REQUIRE(r0 > 0.1);
    dkpas_rt_metrics_t m0{}; dkpas_engine_get_rt_metrics(e, &m0);

    // invalid values are refused before the queue
    uint64_t seq = 0;
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, NAN, &seq) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, -1.0f, &seq) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_PAN, 2.0f, &seq) == DKPAS_ERR_INVALID);
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", 7, 0.0f, &seq) == DKPAS_ERR_INVALID);

    // -60 dB: ratio 0.001 ± 1 % after the one-block ramp
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 0.001f, &seq) == DKPAS_OK);
    auto a = run(e, 8);
    uint64_t ack = 0, dropped = 0;
    REQUIRE(dkpas_engine_get_param_ack(e, &ack, &dropped) == DKPAS_OK && ack == seq && dropped == 0);
    const double r1 = rms(a, 0, 2 * BS, 8 * BS);
    std::printf("-60 dB: ratio %.6f\n", r1 / r0);
    REQUIRE(std::fabs(r1 / r0 - 0.001) <= 0.001 * 0.01);
    // the ramp block decreases smoothly: no step larger than the sine slope allows
    double first_q = rms(a, 0, 0, BS / 4), last_q = rms(a, 0, 3 * BS / 4, BS);
    REQUIRE(first_q > last_q && last_q > r1);

    // mute: exact silence (≤ -120 dBFS)
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 0.0f, &seq) == DKPAS_OK);
    auto s = run(e, 4);
    float peak = 0; for (uint32_t i = 2 * BS * 2; i < s.size(); ++i) peak = std::fmax(peak, std::fabs(s[i]));
    REQUIRE(peak == 0.0f);

    // pan hard left: right channel silent, left at the constant-power law
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 1.0f, &seq) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_PAN, -1.0f, &seq) == DKPAS_OK);
    auto p = run(e, 6);
    REQUIRE(rms(p, 1, 2 * BS, 6 * BS) < 1e-6 && std::fabs(rms(p, 0, 2 * BS, 6 * BS) / r0 - 1.0) < 0.01);

    // no graph swap happened for any of this (state kept: generation unchanged)
    dkpas_rt_metrics_t m1{}; dkpas_engine_get_rt_metrics(e, &m1);
    REQUIRE(m1.generation == m0.generation);

    // unknown node: processed (ack advances) but counted as dropped, applied nowhere
    REQUIRE(dkpas_engine_set_param(e, "tgain_gone", DKPAS_PARAM_GAIN_LINEAR, 0.0f, &seq) == DKPAS_OK);
    run(e, 1);
    REQUIRE(dkpas_engine_get_param_ack(e, &ack, &dropped) == DKPAS_OK && ack == seq && dropped == 1);

    // bounded queue: BUSY when full, drained by the callback afterwards
    int busy = 0, ok = 0;
    for (int i = 0; i < 400; ++i) {
        int rc = dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 0.5f, &seq);
        if (rc == DKPAS_OK) ++ok; else if (rc == DKPAS_ERR_BUSY) ++busy; else REQUIRE(false);
    }
    REQUIRE(busy > 0 && ok > 0);
    run(e, 3);
    REQUIRE(dkpas_engine_get_param_ack(e, &ack, &dropped) == DKPAS_OK && ack == seq);
    REQUIRE(dkpas_engine_set_param(e, "tgain_t1", DKPAS_PARAM_GAIN_LINEAR, 1.0f, &seq) == DKPAS_OK);

    dkpas_engine_shutdown(e);
    REQUIRE(dkpas_engine_set_param(nullptr, "x", 0, 0.0f, &seq) == DKPAS_ERR_INVALID);
    std::printf("test_d4_params: PASS\n");
    return 0;
}
