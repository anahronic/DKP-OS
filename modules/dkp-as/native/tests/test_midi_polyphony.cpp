// tests/test_midi_polyphony.cpp — AS-QA-003-08: MIDI note sustains across
// hundreds of callbacks; NoteOff triggers release (not hard cutoff).
#include "dkpas/engine.h"
#include "check.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <vector>
static double rms(const float* x, int n){double s=0;for(int i=0;i<n;++i)s+=(double)x[i]*x[i];return std::sqrt(s/n);}
int main(){
    uint32_t sr=48000;
    dkpas_graph_t* g=dkpas_graph_create(sr,2);
    dkpas_graph_add_midi_instrument(g,"synth","master");
    uint32_t ms[]={(uint32_t)0,(uint32_t)(0.9*sr)};
    uint8_t k[]={1,0}; uint8_t c[]={0,0}; uint8_t d1[]={69,69}; uint8_t d2[]={100,0};   // NoteOn, NoteOff (ABI)
    CHECK(dkpas_graph_add_midi(g,"synth",ms,k,c,d1,d2,2)==DKPAS_OK);
    CHECK(dkpas_graph_prepare(g)==DKPAS_OK);
    dkpas_engine_t* e=dkpas_engine_create(sr,2,128);
    dkpas_engine_open(e); dkpas_engine_start(e); dkpas_engine_set_graph(e,g);
    std::vector<float> out(2*sr,0.0f);
    uint32_t pos=0;
    while(pos<sr){uint32_t n=std::min((uint32_t)128,sr-pos);dkpas_engine_process(e,nullptr,out.data()+pos*2,n,0,nullptr);pos+=n;}
    // sustained region (0.1s..0.8s) audible
    double r_sus=rms(out.data()+2*(int)(0.1*sr),(int)(0.7*sr));
    printf("sustained RMS (0.1-0.8s)=%.6f\n",r_sus);
    CHECK_MSG(r_sus>0.01,"note not sustained across blocks");
    // after NoteOff(0.9s)+release(0.2s), last 192 frames (near 1.0s) much quieter
    double r_end=rms(out.data()+2*(sr-192),192);
    printf("end RMS (last 192 frames)=%.6f\n",r_end);
    CHECK_MSG(r_end < r_sus*0.5,"NoteOff did not release");
    dkpas_engine_shutdown(e);
    printf("test_midi_polyphony: PASS\n");
    return 0;
}
