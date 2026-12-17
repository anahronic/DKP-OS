// tests/test_midi.cpp — MIDI schedule + instrument produces audible output
#include "dkpas/engine.h"
#include "check.h"
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>

int main() {
    dkpas_graph_t* g = dkpas_graph_create(48000, 2);
    dkpas_graph_add_midi_instrument(g, "synth", "master");
    // note_on A4 (69) at sample 0, velocity 100
    uint32_t samples[] = {0};
    uint8_t kinds[] = {1};  // NoteOn (ABI: 0 NoteOff, 1 NoteOn, 2 CC)
    uint8_t ch[] = {0};
    uint8_t d1[] = {69};
    uint8_t d2[] = {100};
    dkpas_graph_add_midi(g, "synth", samples, kinds, ch, d1, d2, 1);
    dkpas_graph_prepare(g);
    dkpas_engine_t* e = dkpas_engine_create(48000, 2, 256);
    dkpas_engine_set_graph(e, g);
    float out[2 * 4800];
    std::memset(out, 0, sizeof(out));
    for(uint32_t pp=0;pp<4800;pp+=256){uint32_t nn=std::min((uint32_t)256,4800-pp);dkpas_engine_process(e,nullptr,out+pp*2,nn,0,nullptr);}
    // verify audible: RMS > 0.01
    double rms = 0;
    for (int i = 0; i < 4800; ++i) rms += (double)out[i*2] * out[i*2];
    rms = std::sqrt(rms / 4800);
    CHECK(rms > 0.01);
    printf("MIDI instrument RMS %.4f OK\n", rms);
    dkpas_engine_shutdown(e);
    printf("test_midi: PASS\n");
    return 0;
}
