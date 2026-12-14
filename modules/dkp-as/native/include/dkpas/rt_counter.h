// dkpas/rt_counter.h — RT-safety instrumentation (NATIVE-03, AT-05).
// Counts allocations/frees/locks made inside the RT callback via an
// instrumented allocator hook. Deliberately detects an injected allocation.
#pragma once
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace dkpas {

struct RTStats {
    std::uint64_t alloc_count = 0;
    std::uint64_t free_count = 0;
    std::uint64_t lock_count = 0;
    std::uint64_t blocks = 0;
    bool violation_detected = false;
};

// Thread-safe counters. The RT callback calls record_alloc/record_free/record_lock.
// In strict mode, record_alloc sets violation_detected (the test injects an alloc
// and asserts the counter caught it — NATIVE-03).
class RTCounter {
public:
    void enable_strict(bool s) { strict_.store(s, std::memory_order_relaxed); }
    void record_alloc(std::size_t n = 1) {
        if (!enabled_.load(std::memory_order_relaxed)) return;
        stats_.alloc_count += n;
        if (strict_.load(std::memory_order_relaxed)) {
            stats_.violation_detected = true;
        }
    }
    void record_free(std::size_t n = 1) {
        if (!enabled_.load(std::memory_order_relaxed)) return;
        stats_.free_count += n;
    }
    void record_lock() {
        if (!enabled_.load(std::memory_order_relaxed)) return;
        stats_.lock_count++;
        if (strict_.load(std::memory_order_relaxed)) {
            stats_.violation_detected = true;
        }
    }
    void record_block() {
        if (!enabled_.load(std::memory_order_relaxed)) return;
        stats_.blocks++;
    }
    void enable() { enabled_.store(true, std::memory_order_relaxed); }
    void disable() { enabled_.store(false, std::memory_order_relaxed); }
    RTStats snapshot() const {
        RTStats s;
        s.alloc_count = stats_.alloc_count.load();
        s.free_count = stats_.free_count.load();
        s.lock_count = stats_.lock_count.load();
        s.blocks = stats_.blocks.load();
        s.violation_detected = stats_.violation_detected.load();
        return s;
    }
    void reset() {
        stats_.alloc_count = 0;
        stats_.free_count = 0;
        stats_.lock_count = 0;
        stats_.blocks = 0;
        stats_.violation_detected = false;
    }
private:
    struct {
        std::atomic<std::uint64_t> alloc_count{0};
        std::atomic<std::uint64_t> free_count{0};
        std::atomic<std::uint64_t> lock_count{0};
        std::atomic<std::uint64_t> blocks{0};
        std::atomic<bool> violation_detected{false};
    } stats_;
    std::atomic<bool> enabled_{false};
    std::atomic<bool> strict_{false};
};

// Global RT counter used by the engine callback. The RT callback path
// routes allocations through dkpas_rt_alloc/dkpas_rt_free which increment it.
// In strict mode any allocation sets violation_detected (NATIVE-03 test).
RTCounter& global_rt_counter();

} // namespace dkpas

// Instrumented allocation hooks for the RT path. The engine uses these
// instead of raw new/malloc inside the callback so the counter sees every
// allocation. A deliberately-injected allocation in the test is caught.
extern "C" void* dkpas_rt_alloc(std::size_t n);
extern "C" void dkpas_rt_free(void* p);
