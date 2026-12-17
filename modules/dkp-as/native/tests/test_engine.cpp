// tests/test_engine.cpp — C ABI lifecycle + NATIVE-02: linear graph max abs
// error <= 1e-5 at block sizes 64/128/256/512/1024. v0.3.0: internal gain node
// does NOT apply pan law by default (AS-QA-003-04) => unity chain = sin*1.0.
#include "dkpas/engine.h"
#include "check.h"
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>
#include <algorithm>
#include <numbers>
int main(){
    dkpas_engine_t* e=dkpas_engine_create(48000,2,128);
    CHECK(e);
    CHECK(dkpas_engine_open(e)==DKPAS_OK);
    CHECK(dkpas_engine_start(e)==DKPAS_OK);
    CHECK(dkpas_api_version()==DKPAS_API_VERSION);
    printf("ABI lifecycle + version OK\n");
    int blocks[]={64,128,256,512,1024};
    for(int bs:blocks){
        dkpas_graph_t* g=dkpas_graph_create(48000,2);
        dkpas_graph_add_oscillator(g,"osc",440.0,0,"bus1");
        dkpas_graph_add_gain(g,"g",0.0f,0.0f,"master");  // unity, pan=0 (no pan law)
        dkpas_graph_set_in_bus(g,"g","bus1");
        CHECK(dkpas_graph_prepare(g)==DKPAS_OK);
        dkpas_engine_t* eng=dkpas_engine_create(48000,2,(uint16_t)bs);
        dkpas_engine_set_graph(eng,g);
        const uint32_t total=4800;
        std::vector<float> out(2*total,0.0f);
        uint32_t pos=0;
        while(pos<total){uint32_t n=std::min((uint32_t)bs,total-pos);dkpas_engine_process(eng,nullptr,out.data()+pos*2,n,0,nullptr);pos+=n;}
        // oracle: sin(2*pi*440*i/48000) * 1.0 (unity; no pan law on internal node)
        double max_err=0;
        for(uint32_t i=0;i<total;++i){
            double oracle=std::sin(2.0*std::numbers::pi*440.0*i/48000.0);
            double err=std::fabs(out[i*2]-oracle);
            if(err>max_err) max_err=err;
        }
        CHECK_MSG(max_err<1e-5,"NATIVE-02 abs error too high");
        printf("NATIVE-02 bs=%d: max abs error %.2e OK\n",bs,max_err);
        dkpas_engine_shutdown(eng);
    }
    dkpas_engine_shutdown(e);
    printf("test_engine: PASS\n");
    return 0;
}
