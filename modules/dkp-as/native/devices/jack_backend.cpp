// devices/jack_backend.cpp — JACK device adapter stub (compiles standalone).
#include "dkpas/engine.h"
extern "C" int dkpas_jack_open(dkpas_engine_t* /*e*/, const char* /*client_name*/) {
    return DKPAS_ERR_UNSUPPORTED;  // NOT_IMPLEMENTED: use the miniaudio backend
}
