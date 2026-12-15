/* dkpas/plugin_shm.h — audio protocol between the engine and an out-of-process plugin host (DKP-DEV-011-R1, D).
 *
 * One mapped file per plugin instance: a header and two slots. The engine re-blocks audio into chunks of exactly
 * `block` frames; chunk k goes into slot k&1 (input audio, MIDI events, parameter changes), then the engine
 * publishes req_seq = k. The host processes the newest requested chunk and publishes done_seq = k; the engine takes
 * the result of chunk k at the next chunk boundary and plays it during the chunk after that (pipelined: the plugin
 * costs exactly 2 * `block` frames of latency, reported to PDC together with the plugin's own latency). The audio thread never waits: a chunk that is not done in time is
 * silence (counted as a miss); the engine submits chunk k only when the host has finished chunk k-1, so a slot is
 * never written while the host reads it. Offline rendering waits (bounded) for each chunk instead.
 * Every counter and size read from the file is validated by the reader.
 */
#ifndef DKPAS_PLUGIN_SHM_H
#define DKPAS_PLUGIN_SHM_H
#include <atomic>
#include <cstdint>

namespace dkp_plugin {

constexpr char MAGIC[8] = {'D', 'K', 'P', 'P', 'L', 'G', '0', '1'};
constexpr std::uint32_t VERSION = 1;
constexpr std::uint32_t MAX_CH = 8;
constexpr std::uint32_t MAX_BLOCK = 4096;
constexpr std::uint32_t MAX_EVENTS = 512;     /* MIDI events per chunk */
constexpr std::uint32_t MAX_PCHANGES = 256;   /* parameter changes per chunk */

enum HostState : std::uint32_t { H_STARTING = 0, H_READY = 1, H_STOPPED = 2, H_FAILED = 3 };

struct Event {            /* MIDI 1.0 channel message at a frame offset of the chunk */
    std::uint32_t offset;
    std::uint8_t status, data1, data2, pad;
};
struct ParamChange {      /* plugin parameter (plugin's own id) set at a frame offset of the chunk */
    std::uint32_t offset;
    std::uint32_t param_id;
    double value;         /* plain value in the plugin's range (CLAP) / normalized 0..1 (VST3) */
};
struct Slot {
    std::uint32_t frames;
    std::uint32_t n_events;
    std::uint32_t n_changes;
    std::uint32_t reserved;
    Event events[MAX_EVENTS];
    ParamChange changes[MAX_PCHANGES];
    float in[MAX_CH * MAX_BLOCK];   /* planar: channel c at in[c * block] */
    float out[MAX_CH * MAX_BLOCK];
};
struct Header {
    char magic[8];
    std::uint32_t version, header_size, slot_size;
    std::uint32_t sample_rate, block, in_channels, out_channels;
    std::atomic<std::uint64_t> req_seq;       /* engine: newest submitted chunk (0 = none) */
    std::atomic<std::uint64_t> done_seq;      /* host: newest finished chunk */
    std::atomic<std::uint64_t> host_beat;     /* host heartbeat */
    std::atomic<std::uint32_t> state;         /* HostState */
    std::atomic<std::uint32_t> latency;       /* plugin's own latency, frames */
    std::atomic<std::uint32_t> tail;          /* plugin tail, frames (0 = none, 0xffffffff = infinite) */
    std::atomic<std::uint32_t> stop;          /* engine/control asks the host to stop */
    std::atomic<std::uint64_t> process_errors;
    char reserved[64];
    Slot slot[2];
};
static_assert(std::atomic<std::uint64_t>::is_always_lock_free, "64-bit atomics must be lock-free across processes");

inline std::uint64_t file_size() { return sizeof(Header); }

}  // namespace dkp_plugin
#endif
