// tools/dkpas_native_render.cpp — standalone executable: render a sine (or
// project) to a WAV file via the native C ABI. Proves NATIVE-01.
#include "dkpas/engine.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>

int main(int argc, char** argv) {
    const char* out = argc > 1 ? argv[1] : "native_render.wav";
    double freq = argc > 2 ? std::atof(argv[2]) : 440.0;
    uint32_t frames = argc > 3 ? (uint32_t)std::atoi(argv[3]) : 48000;
    uint32_t sr = 48000;
    dkpas_graph_t* g = dkpas_graph_create(sr, 2);
    dkpas_graph_add_oscillator(g, "osc", freq, 0, "master");
    dkpas_graph_add_gain(g, "g", -6.0f, 0.0f, "master");
    dkpas_graph_prepare(g);
    int rc = dkpas_render_wav(g, out, frames, 256);
    if (rc != DKPAS_OK) { fprintf(stderr, "render failed: %d\n", rc); return 1; }
    printf("rendered %s (%u frames, %.0f Hz, sr=%u)\n", out, frames, freq, sr);
    dkpas_graph_destroy(g);
    return 0;
}
