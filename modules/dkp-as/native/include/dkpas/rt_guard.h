// dkpas/rt_guard.h — independent RT instrumentation (AS-QA-003-03).
//
// Thread-local guard activated on entry to the production audio callback.
// Global operator new/delete and C malloc/free/calloc/realloc (via link-time
// --wrap) are intercepted; when the guard is active on the calling thread,
// each allocation/free increments the RT counters and (in strict mode) flags a
// violation. This catches REAL STL new/delete and C malloc inside the callback,
// not just explicit wrapper calls.
//
// Coverage limits (documented): link-time --wrap intercepts the instrumented
// library's malloc calls and any symbol resolved at link time. Dynamically
// loaded libraries (dlopen) using their own malloc are not intercepted unless
// LD_PRELOAD is used. The instrumented build is the authoritative RT gate for
// DKP-AS own code + statically linked SDK code.
#pragma once
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace dkpas {

struct RTInstrumentStats {
    std::uint64_t alloc_count = 0;     // new/malloc/calloc/realloc(non-null)
    std::uint64_t free_count = 0;      // delete/free
    std::uint64_t lock_count = 0;      // mutex ops (recorded via rt_record_lock)
    std::uint64_t blocks = 0;          // callback blocks
    bool violation_detected = false;
};

class RTInstrument {
public:
    static RTInstrument& instance();

    // RAII guard: sets the thread-local callback-active flag on construction,
    // clears on destruction. Used at the entry/exit of the production callback.
    struct Guard {
        Guard(RTInstrument& inst, bool strict);
        ~Guard();
        RTInstrument& inst;
        bool strict;
    };

    void enable_strict(bool s) { strict_.store(s, std::memory_order_relaxed); }
    bool is_strict() const { return strict_.load(std::memory_order_relaxed); }

    // called by the intercepted allocators ONLY when the thread-local guard is active
    void record_alloc();
    void record_free();
    void record_lock();
    void record_block();

    // thread-local callback-active flag (read by interceptors)
    static bool callback_active() ;
    static void set_callback_active(bool v);

    RTInstrumentStats snapshot() const;
    void reset();

private:
    RTInstrument() = default;
    struct {
        std::atomic<std::uint64_t> alloc{0};
        std::atomic<std::uint64_t> fre{0};
        std::atomic<std::uint64_t> lock{0};
        std::atomic<std::uint64_t> blocks{0};
        std::atomic<bool> violation{false};
    } stats_;
    std::atomic<bool> strict_{false};
};

// explicit lock recording (for mutex-using code paths in tests)
void rt_record_lock();

} // namespace dkpas

// intercepted allocator hooks (implemented in rt_guard.cpp). When the DKP-AS
// library is built with DKPAS_RT_INSTRUMENT=1, operator new/delete are defined
// here and malloc/free are wrapped via --wrap at link time.
#ifdef __cplusplus
extern "C" {
#endif
void dkpas_rt_set_callback_active(int active);
int  dkpas_rt_get_alloc_count(void);
int  dkpas_rt_get_free_count(void);
int  dkpas_rt_get_lock_count(void);
int  dkpas_rt_violation_detected(void);
void dkpas_rt_reset(void);
void dkpas_rt_set_strict(int s);
#ifdef __cplusplus
}
#endif
