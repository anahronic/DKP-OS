// devices/null_backend.cpp — the realtime-paced null callback thread is now
// implemented in core/engine.cpp (dkpas_null_backend_run) using steady_clock
// pacing + synthetic input. This file is kept as an anchor for the build graph
// and any future device-independent helpers.
#include "dkpas/engine.h"
namespace dkpas {}
