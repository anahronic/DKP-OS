// tests/test_streaming_capture.cpp — Gate 6D / AS6-06.
//
// Verifies the streaming capture path: callback -> bounded SPSC ring -> non-RT
// writer -> atomic WAV file. Uses the fakeA device (deterministic 440 Hz input
// stream) driving the engine; the capture ring taps the input; the writer
// drains to disk. Asserts: file exists, ~1s duration, non-silent, 0 dropped
// frames (no overflow with a 2s ring + a live writer).
#include "dkpas/device.h"
#include "dkpas/engine.h"
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <thread>
#include <vector>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

int main() {
    const uint32_t sr = 48000;
    auto* e = dkpas_engine_create(sr, 2, 256);
    REQUIRE(e);
    dkpas_engine_open(e); dkpas_engine_start(e);
    auto* g = dkpas_graph_create(sr, 2);
    REQUIRE(dkpas_graph_add_input(g, "in", "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);

    // open the fakeA device (capture) — injects a deterministic 440 Hz stream
    auto* d = dkpas_device_open(e, "fakeA", DKPAS_DEV_CAPTURE);
    REQUIRE(d);
    // arm streaming capture BEFORE the device starts
    // DKP OS (D9): a file in the test directory (CTest runs in the build folder); "/tmp/..." does not exist on
    // Windows runners (it resolved to C:\tmp only where such a folder happened to exist)
    const char* path = "dkpas_stream_capture_test.wav";
    std::remove(path);
    REQUIRE(dkpas_engine_start_capture(e, path) == DKPAS_OK);
    REQUIRE(dkpas_device_start(d) == DKPAS_OK);

    // run ~1 second (the device drives the callback; capture taps the input)
    std::this_thread::sleep_for(std::chrono::milliseconds(1100));
    dkpas_device_stop(d);
    REQUIRE(dkpas_engine_stop_capture(e) == DKPAS_OK);

    uint64_t captured = 0, dropped = 0;
    REQUIRE(dkpas_engine_get_capture_status(e, &captured, &dropped) == DKPAS_OK);
    std::printf("capture: captured=%llu samples dropped=%llu\n",
                (unsigned long long)captured, (unsigned long long)dropped);

    // verify the WAV file: exists, ~1s, non-silent
    FILE* fp = std::fopen(path, "rb");
    REQUIRE(fp);
    char hdr[44];
    REQUIRE(std::fread(hdr, 1, 44, fp) == 44);
    REQUIRE(std::memcmp(hdr, "RIFF", 4) == 0);
    REQUIRE(std::memcmp(hdr + 8, "WAVE", 4) == 0);
    uint32_t data_size = *(uint32_t*)(hdr + 40);
    uint16_t ch = *(uint16_t*)(hdr + 22);
    uint32_t fsr = *(uint32_t*)(hdr + 24);
    std::printf("WAV: ch=%u sr=%u data_bytes=%u dur=%.2fs\n", ch, fsr, data_size, (double)data_size / (fsr * ch * 3));
    REQUIRE(ch == 2);
    REQUIRE(fsr == sr);
    // ~1s captured (allow 0.5..2.0s for scheduling slack)
    double dur = (double)data_size / (fsr * ch * 3);
    REQUIRE(dur > 0.5 && dur < 2.0);
    // non-silent: read some samples + check peak
    std::vector<uint8_t> body(data_size);
    std::fread(body.data(), 1, data_size, fp);
    std::fclose(fp);
    float peak = 0;
    for (uint32_t i = 0; i + 2 < data_size; i += 3 * 64) {  // sample every 64 frames
        int32_t s = body[i] | (body[i+1] << 8) | (body[i+2] << 16);
        if (s & 0x800000) s |= 0xFF000000;
        float f = s / 8388607.0f;
        if (std::fabs(f) > peak) peak = std::fabs(f);
    }
    std::printf("capture peak=%.4f\n", peak);
    REQUIRE(peak > 0.1);  // real 440 Hz signal captured
    // no overflow (the 2s ring + live writer absorbed the 1s stream)
    REQUIRE(dropped == 0);

    dkpas_device_close(d);
    dkpas_engine_shutdown(e);
    std::puts("PASS: AS6-06/6D — streaming capture (callback->SPSC ring->writer->atomic WAV) records real input");
    return 0;
}
