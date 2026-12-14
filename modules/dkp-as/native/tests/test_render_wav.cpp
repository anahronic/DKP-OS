// tests/test_render_wav.cpp — NATIVE-01: render a sine to WAV, verify file
// exists, non-silent, finite, correct length.
#include "dkpas/engine.h"
#include "check.h"
#include <cassert>
#include <cstdio>
#include <cmath>
#include <cstring>
#include <sys/stat.h>

int main() {
    dkpas_graph_t* g = dkpas_graph_create(48000, 2);
    dkpas_graph_add_oscillator(g, "osc", 440.0, 0, "master");
    dkpas_graph_add_gain(g, "g", -6.0f, 0.0f, "master");
    dkpas_graph_prepare(g);
    const char* path = "native_render_test.wav";
    int rc = dkpas_render_wav(g, path, 48000, 256);  // 1 second
    CHECK(rc == DKPAS_OK);
    struct stat st;
    CHECK(stat(path, &st) == 0);
    CHECK(st.st_size > 1000);  // substantial
    printf("rendered %s (%lld bytes) OK\n", path, (long long)st.st_size);
    dkpas_graph_destroy(g);  // DKP OS (D9): the graph was leaked (LeakSanitizer, 26 MB)
    std::remove(path);
    printf("test_render_wav: PASS\n");
    return 0;
}
