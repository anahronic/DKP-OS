// tests/test_r1_graph.cpp — R1-ENG under sanitizers: a graph with every processor type renders finite audio; then
// an "audio thread" processes blocks continuously while the control thread changes live parameters, touches
// automation, sends live MIDI, toggles the loop, seeks and swaps whole graphs. ASan/UBSan/TSan builds run it in CI.
// At the end every graph and every asset is freed exactly once.
#include "check.h"
#include "r1_full_graph.h"
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <thread>
#include <vector>

extern "C" uint64_t dkpas_test_graphs_live(void);

int main() {
    const uint32_t sr = 48000;
    {
        dkpas_graph_t* g = r1_full_graph(sr);
        CHECK_MSG(g != nullptr, "full graph did not prepare");
        uint32_t lat = 0;
        CHECK(dkpas_graph_get_latency(g, &lat) == DKPAS_OK && lat > 0);
        dkpas_engine_t* e = dkpas_engine_create(sr, 2, 256);
        CHECK(dkpas_engine_open(e) == DKPAS_OK && dkpas_engine_set_graph(e, g) == DKPAS_OK);
        std::vector<float> out(2 * 256);
        double energy = 0.0;
        for (int b = 0; b < 30 * 48000 / 256; ++b) {
            CHECK(dkpas_engine_process_offline(e, nullptr, out.data(), 256, 0, nullptr) == DKPAS_OK);
            for (float v : out) { CHECK(std::isfinite(v)); energy += (double)v * v; }
        }
        CHECK(energy > 1.0);
        dkpas_engine_shutdown(e);
        std::printf("full graph: 30 s rendered, latency %u, finite, non-silent\n", lat);
    }
    {
        dkpas_engine_t* e = dkpas_engine_create(sr, 2, 128);
        dkpas_graph_t* g0 = r1_full_graph(sr, 0);
        CHECK(g0 && dkpas_engine_open(e) == DKPAS_OK && dkpas_engine_start(e) == DKPAS_OK);
        CHECK(dkpas_engine_set_graph(e, g0) == DKPAS_OK);
        std::atomic<bool> run{true};
        std::atomic<uint64_t> blocks{0}, nonfinite{0};
        std::thread audio([&] {
            std::vector<float> in(2 * 128, 0.0f), out(2 * 128);
            while (run.load()) {
                dkpas_engine_process(e, in.data(), out.data(), 128, 0, nullptr);
                for (float v : out) if (!std::isfinite(v)) nonfinite++;
                blocks++;
            }
        });
        const char* nodes[] = {"t1:fader", "t2:fader", "r1", "t1:eq", "m:lim", "t2:inst", "t3:drm", "ret:rev"};
        const uint32_t params[] = {DKPAS_P_GAIN, DKPAS_P_PAN, DKPAS_P_GAIN, DKPAS_P_EQ_BAND0 + 1, DKPAS_P_LIM_CEILING,
                                   DKPAS_P_SYN_CUTOFF, 0 * 4 + DKPAS_P_PAD_LEVEL, DKPAS_P_REV_MIX};
        const float values[] = {0.7f, 0.3f, 0.2f, 1500.0f, -3.0f, 900.0f, 0.5f, 0.6f};
        auto t0 = std::chrono::steady_clock::now();
        int swaps = 0, i = 0;
        uint64_t live_events = 0;
        while (std::chrono::steady_clock::now() - t0 < std::chrono::seconds(3)) {
            const int k = i % 8;
            uint64_t seq = 0;
            dkpas_engine_set_node_param(e, nodes[k], params[k], values[k] * (1.0f - 0.1f * (i % 3)), &seq);
            dkpas_engine_touch(e, "t1:fader", DKPAS_P_GAIN, i % 2, &seq);
            dkpas_midi_event_t ev{0, 1, 0, (uint8_t)(60 + i % 12), 100};
            dkpas_engine_send_midi(e, "t2:inst", &ev, 1);
            ev.kind = 0;
            dkpas_engine_send_midi(e, "t2:inst", &ev, 1);
            dkpas_engine_set_loop(e, 1000, 1000 + 48000 + i % 777, i % 4 == 0);
            if (i % 10 == 0) dkpas_engine_seek(e, (int64_t)(i % 5) * 12345);
            // R1-E: Live commands and event draining from the control thread while the audio thread plays
            const double quants[4] = {0.0, 1.0, -1.0, 0.5};
            dkpas_engine_live_command(e, 1, (i % 2) ? "t1" : "t2", i % 3, quants[i % 4], (uint32_t)(i % 5 == 0), 0.0, &seq);
            if (i % 7 == 0) dkpas_engine_live_command(e, 3, nullptr, i % 2, quants[(i + 1) % 4], 0, 0.0, &seq);
            if (i % 11 == 0) dkpas_engine_live_command(e, 2, "t1", -1, 0.0, 0, 0.0, &seq);
            if (i % 13 == 0) dkpas_engine_live_command(e, 5, nullptr, -1, 0.0, 0, 0.0, &seq);
            if (i % 17 == 0) dkpas_engine_live_command(e, 7, nullptr, -1, 1.0, 0, 80.0 + i % 40, &seq);
            if (i % 19 == 0) dkpas_engine_live_command(e, 8, nullptr, -1, 0.0, 0, 0.0, &seq);
            if (i % 23 == 0) dkpas_engine_live_command(e, 6, nullptr, -1, 0.0, 0, 0.0, &seq);
            dkpas_engine_live_capture_midi(e, i % 2);
            {   // R1-F: live loudness readout and control while the audio thread meters (and graphs swap)
                dkpas_loudness_t lo;
                dkpas_engine_get_loudness(e, "m:loudness", &lo);
                if (i % 9 == 0) dkpas_engine_loudness_control(e, "m:loudness", i % 3);
            }
            {
                dkpas_live_event_t lev[64];
                uint32_t got_ev = 0;
                dkpas_engine_live_events(e, lev, 64, &got_ev);
                live_events += got_ev;
            }
            if (i % 25 == 0) {
                dkpas_graph_t* g = r1_full_graph(sr, 1 + swaps % 3);
                CHECK(g != nullptr);
                if (dkpas_engine_set_graph(e, g) == DKPAS_OK) ++swaps; else dkpas_graph_destroy(g);
            }
            float meter[4];
            dkpas_engine_get_node_meter(e, "t1:fader", meter);
            float scope[512]; uint32_t got = 0;
            dkpas_engine_read_scope(e, "m:meter", scope, 512, &got);
            uint32_t lat = 0;
            dkpas_engine_get_latency(e, &lat);
            ++i;
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }
        run.store(false);
        audio.join();
        dkpas_engine_stop(e);
        dkpas_engine_shutdown(e);
        std::printf("concurrent: %llu blocks, %d graph swaps, %d control rounds, %llu live events, non-finite %llu\n",
                    (unsigned long long)blocks.load(), swaps, i, (unsigned long long)live_events,
                    (unsigned long long)nonfinite.load());
        CHECK(blocks.load() > 200 && swaps > 5 && nonfinite.load() == 0);   // sanitizer builds are slower
    }
    CHECK(dkpas_test_graphs_live() == 0);
    CHECK(dkpas_test_assets_alive() == 0);
    std::puts("test_r1_graph: PASS");
    return 0;
}
