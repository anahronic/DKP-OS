// tests/test_pdc.cpp — AS-QA-003-05: PDC by DAG paths. Two impulse paths
// (clean + latency_node with algo_latency L) align at sample L. No doubling.
// Uses dkpas_graph_add_latency_node (reported algo_latency), NOT creative delay.
#include "dkpas/engine.h"
#include "check.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>
int main(){
    int delays[]={1,127,128,129,1024};
    for(int d:delays){
        dkpas_graph_t* g=dkpas_graph_create(48000,2);
        float imp[2]={1.0f,1.0f};
        dkpas_graph_add_audio_clip(g,"clipA",imp,2,1,0,1,"busA");
        dkpas_graph_add_gain(g,"gainA",0.0f,0.0f,"master");
        dkpas_graph_set_in_bus(g,"gainA","busA");
        dkpas_graph_add_audio_clip(g,"clipB",imp,2,1,0,1,"busB");
        dkpas_graph_add_latency_node(g,"lat",(uint32_t)d,"master");
        dkpas_graph_set_in_bus(g,"lat","busB");
        CHECK(dkpas_graph_prepare(g)==DKPAS_OK);
        dkpas_engine_t* e=dkpas_engine_create(48000,2,4096);
        dkpas_engine_open(e); dkpas_engine_start(e); dkpas_engine_set_graph(e,g);
        std::vector<float> out(2*8192,0.0f);
        for(uint32_t pp=0;pp<8192;pp+=4096){uint32_t nn=std::min((uint32_t)4096,8192-pp);dkpas_engine_process(e,nullptr,out.data()+pp*2,nn,0,nullptr);}
        int peak=0; float best=0;
        for(int i=0;i<8192;++i) if(std::fabs(out[i*2])>std::fabs(best)){best=out[i*2];peak=i;}
        printf("PDC latency=%d: peak at %d (expect %d) amp=%.3f\n",d,peak,d,best);
        CHECK_MSG(std::abs(peak-d)<=1,"PDC impulse not aligned");
        CHECK_MSG(best>1.0,"impulses not summed");
        dkpas_engine_shutdown(e);
    }
    {
        dkpas_graph_t* g=dkpas_graph_create(48000,2);
        float imp[2]={1.0f,1.0f};
        dkpas_graph_add_audio_clip(g,"clip",imp,2,1,0,1,"busB");
        dkpas_graph_add_latency_node(g,"lat",256,"master");
        dkpas_graph_set_in_bus(g,"lat","busB");
        dkpas_graph_prepare(g);
        dkpas_engine_t* e=dkpas_engine_create(48000,2,4096);
        dkpas_engine_set_graph(e,g);
        std::vector<float> out(2*8192,0.0f);
        for(uint32_t pp=0;pp<8192;pp+=4096){uint32_t nn=std::min((uint32_t)4096,8192-pp);dkpas_engine_process(e,nullptr,out.data()+pp*2,nn,0,nullptr);}
        int peak=0;float best=0;
        for(int i=0;i<8192;++i) if(std::fabs(out[i*2])>std::fabs(best)){best=out[i*2];peak=i;}
        printf("no-doubling: single latency 256 peak at %d (expect 256)\n",peak);
        CHECK_MSG(std::abs(peak-256)<=1,"latency doubled");
        dkpas_engine_shutdown(e);
    }
    printf("test_pdc: PASS\n");
    return 0;
}
