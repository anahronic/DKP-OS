// core/spsc.h — bounded single-producer / single-consumer ring buffer.
//
// Used by the engine graph lifecycle (AS4R-01/02/03/04):
//   - pending ring: control thread (producer) -> callback (consumer)
//   - retire ring : callback (producer) -> reclaimer thread (consumer)
//   - seek ring   : control thread (producer) -> callback (consumer)
//
// SPSC discipline: exactly one producer thread AND one consumer thread per
// instance. producer uses push(), consumer uses pop(). Both are wait-free and
// allocation-free (fixed array). Memory ordering:
//   head: producer-owned, relaxed writes; consumer reads with acquire.
//   tail: consumer-owned, relaxed writes; producer reads with acquire.
//   slot write-before-publish ordered by head.store(release); consumer
//   sees the slot contents after tail-aware acquire of head.
// CAP must be >= 2 and is rounded to a power-of-two-free fixed size.
#pragma once
#include <atomic>
#include <cstddef>
#include <cstdint>

namespace dkpas {

template <typename T, std::size_t CAP>
struct SPSCRing {
    static_assert(CAP >= 2, "SPSCRing CAP must be >= 2");
    T slots[CAP];
    std::atomic<std::size_t> head{0};  // producer writes next item here
    std::atomic<std::size_t> tail{0};  // consumer reads next item here

    // Producer side. Returns false if full (backpressure) — caller must NOT
    // drop the owner; retry or reject at the control plane instead.
    bool push(const T& v) {
        const std::size_t h = head.load(std::memory_order_relaxed);
        const std::size_t next = (h + 1) % CAP;
        if (next == tail.load(std::memory_order_acquire)) return false;  // full
        slots[h] = v;
        head.store(next, std::memory_order_release);
        return true;
    }

    // Consumer side. Returns false if empty.
    bool pop(T& out) {
        const std::size_t t = tail.load(std::memory_order_relaxed);
        if (t == head.load(std::memory_order_acquire)) return false;  // empty
        out = slots[t];
        tail.store((t + 1) % CAP, std::memory_order_release);
        return true;
    }

    // Approximate size (advisory; not atomic-consistent, only for telemetry).
    std::size_t size_approx() const {
        const std::size_t h = head.load(std::memory_order_relaxed);
        const std::size_t t = tail.load(std::memory_order_relaxed);
        return (h + CAP - t) % CAP;
    }
};

} // namespace dkpas
