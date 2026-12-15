// core/assets.cpp (DKP-DEV-011-R1, R1-ENG) — immutable, reference-counted audio assets shared by graphs.
// A graph rebuild references the same asset instead of copying audio (the v0.6 graph copied every clip into a
// fixed 8 MB pool, which also limited a project to ~21 s of stereo audio). Control thread only; the last
// reference of an asset used by a retired graph is dropped by the reclaimer thread, never by the callback.
#include "dkpas/engine.h"
#include "dkpas/graph.h"
#include <atomic>
#include <cmath>
#include <mutex>
#include <new>
#include <unordered_map>

namespace dkpas {

namespace {
std::mutex g_asset_mu;
std::unordered_map<std::uint64_t, AssetRef>& store() {
    static std::unordered_map<std::uint64_t, AssetRef> s;
    return s;
}
std::uint64_t g_next_handle = 1;
std::atomic<std::uint64_t> g_assets_alive{0};

struct CountedAsset : Asset {
    CountedAsset() { g_assets_alive.fetch_add(1, std::memory_order_relaxed); }
    ~CountedAsset() { g_assets_alive.fetch_sub(1, std::memory_order_relaxed); }
};
}  // namespace

AssetRef asset_lookup(std::uint64_t handle) {
    std::lock_guard<std::mutex> lk(g_asset_mu);
    auto it = store().find(handle);
    return it == store().end() ? AssetRef() : it->second;
}

}  // namespace dkpas

extern "C" {

// Copy planar float32 audio (channel c at planar[c * frames]) into a new immutable asset — the same layout as the
// Python AudioData (channels, frames) and the v0.6 dkpas_graph_add_audio_clip. Non-finite samples are rejected.
DKPAS_API int dkpas_asset_create(const float* planar, uint32_t channels, uint64_t frames, uint32_t sample_rate,
                                 uint64_t* handle) {
    if (!planar || !handle || channels == 0 || channels > 8 || frames == 0 || sample_rate == 0 ||
        sample_rate > 768000)
        return DKPAS_ERR_INVALID;
    if (frames > (1ull << 36) / channels) return DKPAS_ERR_OVERFLOW;          // 256 GiB of samples: refuse
    std::shared_ptr<dkpas::CountedAsset> a;
    try {
        a = std::make_shared<dkpas::CountedAsset>();
        a->data.resize((size_t)channels * frames);
    } catch (const std::bad_alloc&) {
        return DKPAS_ERR_NOMEM;
    }
    a->channels = channels; a->frames = frames; a->sample_rate = sample_rate;
    for (uint64_t i = 0; i < frames; ++i)
        for (uint32_t c = 0; c < channels; ++c) {
            const float v = planar[(size_t)c * frames + i];
            if (!std::isfinite(v)) return DKPAS_ERR_INVALID;
            a->data[(size_t)c * frames + i] = v;
        }
    std::lock_guard<std::mutex> lk(dkpas::g_asset_mu);
    *handle = dkpas::g_next_handle++;
    dkpas::store()[*handle] = a;
    return DKPAS_OK;
}

// Drop the caller's handle; graphs that use the asset keep it alive until they are destroyed.
DKPAS_API int dkpas_asset_release(uint64_t handle) {
    std::lock_guard<std::mutex> lk(dkpas::g_asset_mu);
    return dkpas::store().erase(handle) ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_asset_info(uint64_t handle, uint32_t* channels, uint64_t* frames, uint32_t* sample_rate) {
    dkpas::AssetRef a = dkpas::asset_lookup(handle);
    if (!a) return DKPAS_ERR_INVALID;
    if (channels) *channels = a->channels;
    if (frames) *frames = a->frames;
    if (sample_rate) *sample_rate = a->sample_rate;
    return DKPAS_OK;
}

// Assets alive in memory (held by the store or by any graph). After every graph and handle is gone: 0.
DKPAS_API uint64_t dkpas_test_assets_alive(void) { return dkpas::g_assets_alive.load(); }

}  // extern "C"
