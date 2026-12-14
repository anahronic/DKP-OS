// tests/test_graph_wiring.cpp — AS-QA-003-04: real bus wiring, no silent master.
// C1: osc->gain(0dB)->master: unity (no pan law on internal node); -60dB ratio 0.001.
// Orphan bus: osc->"orphan" (no path to master) => master silent (not routed to master).
#include "dkpas/engine.h"
#include "check.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <vector>
static double rms(const float* x, int n){double s=0;for(int i=0;i<n;++i)s+=(double)x[i]*x[i];return std::sqrt(s/n);}
static double run_graph(dkpas_graph_t* g, uint32_t frames, std::vector<float>& out){
    dkpas_engine_t* e=dkpas_engine_create(48000,2,256);
    dkpas_engine_open(e); dkpas_engine_start(e); dkpas_engine_set_graph(e,g);
    out.assign(2*frames,0.0f);
    uint32_t pos=0;
    while(pos<frames){uint32_t n=std::min((uint32_t)256,frames-pos);dkpas_engine_process(e,nullptr,out.data()+pos*2,n,0,nullptr);pos+=n;}
    dkpas_engine_shutdown(e);
    return rms(out.data(),frames);
}
int main(){
    // C1a: osc->gain(0dB)->master = unity (internal gain, no pan law)
    dkpas_graph_t* g0=dkpas_graph_create(48000,2);
    dkpas_graph_add_oscillator(g0,"osc",440.0,0,"bus1");
    dkpas_graph_add_gain(g0,"g0",0.0f,0.0f,"master");
    dkpas_graph_set_in_bus(g0,"g0","bus1");
    CHECK(dkpas_graph_prepare(g0)==DKPAS_OK);
    std::vector<float> o0; double r0=run_graph(g0,4800,o0);
    printf("osc->gain(0dB)->master RMS=%.6f\n",r0);
    CHECK_MSG(r0>0.1,"unity chain silent");

    // C1b: osc->gain(-60dB)->master, ratio ~0.001
    dkpas_graph_t* g60=dkpas_graph_create(48000,2);
    dkpas_graph_add_oscillator(g60,"osc",440.0,0,"bus1");
    dkpas_graph_add_gain(g60,"g60",20.0f*(float)std::log10(0.001f),0.0f,"master"); // -60dB
    dkpas_graph_set_in_bus(g60,"g60","bus1");
    CHECK(dkpas_graph_prepare(g60)==DKPAS_OK);
    std::vector<float> o60; double r60=run_graph(g60,4800,o60);
    double ratio=r60/r0;
    printf("osc->gain(-60dB)->master RMS=%.6f ratio=%.6f\n",r60,ratio);
    CHECK_MSG(std::fabs(ratio-0.001)<0.0003,"-60dB ratio wrong");

    // Orphan bus: osc->"orphan" (no reader, no path to master) => master SILENT
    dkpas_graph_t* gor=dkpas_graph_create(48000,2);
    dkpas_graph_add_oscillator(gor,"osc",440.0,0,"orphan_bus");
    CHECK(dkpas_graph_prepare(gor)==DKPAS_OK);
    std::vector<float> oor; double ror=run_graph(gor,4800,oor);
    printf("osc->orphan_bus master RMS=%.6f (expect ~0, not routed to master)\n",ror);
    CHECK_MSG(ror<0.001,"orphan output leaked to master");

    printf("test_graph_wiring: PASS\n");
    return 0;
}
