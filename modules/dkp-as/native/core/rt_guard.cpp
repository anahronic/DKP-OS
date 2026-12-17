// core/rt_guard.cpp — RT instrumentation: global operator new/delete + malloc
// interposition (--wrap) + thread-local callback guard (AS-QA-003-03).
#include "dkpas/rt_guard.h"
#include <cstdlib>
#include <new>
#include <cstring>

namespace dkpas {

static thread_local bool tls_callback_active = false;

bool RTInstrument::callback_active() { return tls_callback_active; }
void RTInstrument::set_callback_active(bool v) { tls_callback_active = v; }

RTInstrument& RTInstrument::instance() {
    static RTInstrument inst;
    return inst;
}

RTInstrument::Guard::Guard(RTInstrument& i, bool s) : inst(i), strict(s) {
    tls_callback_active = true;
    inst.enable_strict(s);
}
RTInstrument::Guard::~Guard() {
    tls_callback_active = false;
    inst.enable_strict(false);
}

void RTInstrument::record_alloc() {
    stats_.alloc.fetch_add(1, std::memory_order_relaxed);
    if (strict_.load(std::memory_order_relaxed))
        stats_.violation.store(true, std::memory_order_relaxed);
}
void RTInstrument::record_free() {
    stats_.fre.fetch_add(1, std::memory_order_relaxed);
}
void RTInstrument::record_lock() {
    stats_.lock.fetch_add(1, std::memory_order_relaxed);
    if (strict_.load(std::memory_order_relaxed))
        stats_.violation.store(true, std::memory_order_relaxed);
}
void RTInstrument::record_block() {
    stats_.blocks.fetch_add(1, std::memory_order_relaxed);
}

RTInstrumentStats RTInstrument::snapshot() const {
    RTInstrumentStats s;
    s.alloc_count = stats_.alloc.load();
    s.free_count = stats_.fre.load();
    s.lock_count = stats_.lock.load();
    s.blocks = stats_.blocks.load();
    s.violation_detected = stats_.violation.load();
    return s;
}
void RTInstrument::reset() {
    stats_.alloc.store(0); stats_.fre.store(0);
    stats_.lock.store(0); stats_.blocks.store(0);
    stats_.violation.store(false);
}

void rt_record_lock() { RTInstrument::instance().record_lock(); }

} // namespace dkpas

extern "C" {
void dkpas_rt_set_callback_active(int active) { dkpas::RTInstrument::set_callback_active(active != 0); }
int  dkpas_rt_get_alloc_count(void) { return (int)dkpas::RTInstrument::instance().snapshot().alloc_count; }
int  dkpas_rt_get_free_count(void) { return (int)dkpas::RTInstrument::instance().snapshot().free_count; }
int  dkpas_rt_get_lock_count(void) { return (int)dkpas::RTInstrument::instance().snapshot().lock_count; }
int  dkpas_rt_violation_detected(void) { return dkpas::RTInstrument::instance().snapshot().violation_detected ? 1 : 0; }
void dkpas_rt_reset(void) { dkpas::RTInstrument::instance().reset(); }
void dkpas_rt_set_strict(int s) { dkpas::RTInstrument::instance().enable_strict(s != 0); }
}

// ---- Global operator new/delete overloads (only when DKPAS_RT_INSTRUMENT) ----
#ifdef DKPAS_RT_INSTRUMENT
static inline bool rt_active() { return dkpas::RTInstrument::callback_active(); }

void* operator new(std::size_t n) {
    if (rt_active()) dkpas::RTInstrument::instance().record_alloc();
    void* p = std::malloc(n);
    if (!p) throw std::bad_alloc();
    return p;
}
void* operator new[](std::size_t n) {
    if (rt_active()) dkpas::RTInstrument::instance().record_alloc();
    void* p = std::malloc(n);
    if (!p) throw std::bad_alloc();
    return p;
}
void operator delete(void* p) noexcept {
    if (rt_active()) dkpas::RTInstrument::instance().record_free();
    std::free(p);
}
void operator delete[](void* p) noexcept {
    if (rt_active()) dkpas::RTInstrument::instance().record_free();
    std::free(p);
}
void operator delete(void* p, std::size_t) noexcept {
    if (rt_active()) dkpas::RTInstrument::instance().record_free();
    std::free(p);
}
void operator delete[](void* p, std::size_t) noexcept {
    if (rt_active()) dkpas::RTInstrument::instance().record_free();
    std::free(p);
}
#endif

// ---- malloc/free/calloc/realloc interposition via --wrap ----
// ONLY built with DKPAS_RT_INSTRUMENT (the rt_instrumented_test target links
// with -Wl,--wrap=malloc,...). The regular engine build excludes these so
// __real_* (provided only by --wrap) is never referenced.
#ifdef DKPAS_RT_INSTRUMENT
extern "C" {
void* __real_malloc(size_t);
void  __real_free(void*);
void* __real_calloc(size_t, size_t);
void* __real_realloc(void*, size_t);
}

extern "C" void* __wrap_malloc(size_t n) {
    if (dkpas::RTInstrument::callback_active()) dkpas::RTInstrument::instance().record_alloc();
    return __real_malloc(n);
}
extern "C" void __wrap_free(void* p) {
    if (dkpas::RTInstrument::callback_active()) dkpas::RTInstrument::instance().record_free();
    __real_free(p);
}
extern "C" void* __wrap_calloc(size_t n, size_t sz) {
    if (dkpas::RTInstrument::callback_active()) dkpas::RTInstrument::instance().record_alloc();
    return __real_calloc(n, sz);
}
extern "C" void* __wrap_realloc(void* p, size_t n) {
    if (dkpas::RTInstrument::callback_active() && (p == nullptr || n > 0))
        dkpas::RTInstrument::instance().record_alloc();
    return __real_realloc(p, n);
}
#endif
