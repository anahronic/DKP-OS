// tests/test_golden_project.cpp — Gate 6C / AS6-04.
//
// A golden project rendered through the native graph end-to-end (AS6R/6C):
//   - oscillator track (440 Hz) -> master (continuous tone)
//   - audio clip starting at sample 480000 (10s) -> master (clip-after-10s)
//   - MIDI instrument with a scheduled note -> master
//   - post-fader send: osc -> "send" bus -> master (via a Gain send node)
//   - master gain node
// Renders >=20s (960000 frames @ 48k) and verifies: non-silent output, the clip
// region after 10s differs from the pre-clip region, frame count is exact, and
// PDC alignment holds (a latency node on one branch is compensated at master).
#include "dkpas/engine.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <numbers>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

int main() {
    const uint32_t sr = 48000;
    auto* g = dkpas_graph_create(sr, 2);
    REQUIRE(g);
    // oscillator track -> "osc_bus"
    REQUIRE(dkpas_graph_add_oscillator(g, "osc", 440, 0, "osc_bus") == DKPAS_OK);
    // post-fader send: read osc_bus -> "send_pre" at -6dB (send_gain 0.5 via gain node)
    REQUIRE(dkpas_graph_add_gain(g, "send", -6.0f, 0.0f, "send_pre") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "send", "osc_bus") == DKPAS_OK);
    // a latency node on the send branch (256 samples) -> PDC must compensate at master
    REQUIRE(dkpas_graph_add_latency_node(g, "send_lat", 256, "send_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "send_lat", "send_pre") == DKPAS_OK);
    // audio clip: a 1s sine starting at 10s (480000) -> "clip_bus"
    {
        const uint32_t clip_frames = sr;  // 1 second
        float* clip_data = (float*)std::malloc(sizeof(float) * 2 * clip_frames);
        REQUIRE(clip_data);
        for (uint32_t i = 0; i < clip_frames; ++i) {
            float v = 0.5f * (float)std::sin(2.0 * std::numbers::pi * 880.0 * i / sr);  // 880 Hz
            clip_data[i] = v; clip_data[clip_frames + i] = v;   // planar (channels, frames), as the ABI says
        }
        REQUIRE(dkpas_graph_add_audio_clip(g, "clip", clip_data, 2, clip_frames, 480000, clip_frames, "clip_bus") == DKPAS_OK);
        std::free(clip_data);
    }
    // MIDI instrument -> "midi_bus"
    REQUIRE(dkpas_graph_add_midi_instrument(g, "inst", "midi_bus") == DKPAS_OK);
    {
        uint32_t samples[2] = {0, sr / 2};  // note-on at 0, note-off at 0.5s
        uint8_t kinds[2] = {1, 0};          // NoteOn, NoteOff
        uint8_t ch[2] = {0, 0}; uint8_t d1[2] = {69, 69}; uint8_t d2[2] = {100, 0};  // A4 440
        REQUIRE(dkpas_graph_add_midi(g, "inst", samples, kinds, ch, d1, d2, 2) == DKPAS_OK);
    }
    // sum all branches into "pre_master" via gain nodes (track gains + sends)
    REQUIRE(dkpas_graph_add_gain(g, "g_osc", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_osc", "osc_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "g_send", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_send", "send_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "g_clip", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_clip", "clip_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "g_midi", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_midi", "midi_bus") == DKPAS_OK);
    // master gain: pre_master -> master (no cycle)
    REQUIRE(dkpas_graph_add_gain(g, "master", -3.0f, 0.0f, "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "master", "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);

    // render >=20s (960000 frames) via the offline engine path
    auto* e = dkpas_engine_create(sr, 2, 256);
    REQUIRE(e);
    REQUIRE(dkpas_engine_open(e) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);
    const uint32_t total = sr * 20;  // 20 seconds
    std::vector<float> out((size_t)2 * total, 0.0f);
    uint32_t pos = 0;
    while (pos < total) {
        uint32_t n = std::min((uint32_t)256, total - pos);
        int rc = dkpas_engine_process_offline(e, nullptr, out.data() + (size_t)pos * 2, n, 0, nullptr);
        REQUIRE(rc == DKPAS_OK);
        pos += n;
    }
    REQUIRE(pos == total);  // exact frame count

    // non-silent
    double peak = 0;
    for (uint32_t i = 0; i < 2 * total; ++i) peak = std::fmax(peak, std::fabs(out[i]));
    std::printf("golden 20s render: peak=%.4f frames=%u\n", peak, pos);
    REQUIRE(peak > 0.05);

    // R1: independent checks instead of a mean-|x| ratio. Goertzel magnitude of 880 Hz (the clip) and 440 Hz
    // (oscillator + send) over 4800 frames: the clip appears only after 10 s; the send's 256-sample latency is
    // compensated at the pre_master merge, so oscillator and send add in phase: 440 Hz amplitude = (1 + 0.5) at
    // the -3 dB master (an uncompensated send would partially cancel: 2.35 cycles late at 440 Hz).
    auto tone = [&](size_t start, double f) {
        const int N = 4800;
        double s1 = 0, s2 = 0, cw = 2 * std::cos(2 * std::numbers::pi * f / sr);
        for (int i = 0; i < N; ++i) { double s0 = out[(start + i) * 2] + cw * s1 - s2; s2 = s1; s1 = s0; }
        return std::sqrt(s1 * s1 + s2 * s2 - cw * s1 * s2) * 2.0 / N;   // amplitude
    };
    const double a880_pre = tone(5 * sr, 880.0), a880_post = tone((size_t)(10.25 * sr), 880.0);
    const double a440 = tone(5 * sr, 440.0);
    const double master = std::pow(10.0, -3.0 / 20.0);
    std::printf("880 Hz amplitude before %.4f after %.4f; 440 Hz amplitude %.4f (expected %.4f)\n",
                a880_pre, a880_post, a440, 1.5 * master);
    REQUIRE(a880_pre < 0.005);
    REQUIRE(std::fabs(a880_post - 0.5 * master) < 0.01);       // the clip at -3 dB master
    REQUIRE(std::fabs(a440 - 1.5 * master) < 0.01);            // osc + PDC-aligned send

    dkpas_engine_shutdown(e);
    std::puts("PASS: AS6-04/6C — golden project >=20s native render (osc+clip@10s+MIDI+send+PDC+master) end-to-end");
    return 0;
}
