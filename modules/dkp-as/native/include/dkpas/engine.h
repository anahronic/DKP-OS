// dkpas/engine.h — versioned C ABI for the DKP-AS native engine.
// Opaque handles, fixed-width types, explicit ownership/length/error codes.
// No C++ exceptions cross the ABI boundary.
#pragma once
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct dkpas_engine_s dkpas_engine_t;
typedef struct dkpas_graph_s dkpas_graph_t;

#define DKPAS_API_VERSION 0x00060000ULL  // 0.6.0 — format validation, stop semantics, retire saturation, seq-stamped metrics (AS6R-01..04)
#define DKPAS_MAX_BLOCK 4096            // max frames per process_block (caller capacity)
#define DKPAS_OK 0
#define DKPAS_ERR_INVALID -1
#define DKPAS_ERR_NOMEM -2
#define DKPAS_ERR_UNSUPPORTED -3
#define DKPAS_ERR_DEVICE -4
#define DKPAS_ERR_CANCELLED -5
#define DKPAS_ERR_BUSY -6      // pending/retire queue full (backpressure) — AS4R-02
#define DKPAS_ERR_STATE -7     // wrong lifecycle state for operation — AS4R-07
#define DKPAS_ERR_OVERFLOW -8  // input exceeds bounded capacity (e.g. MIDI) — AS4R-06

// Export visibility: DKPAS_API marks functions exported from the shared lib.
#if defined(DKPAS_ENGINE_EXPORTS)
  #if defined(_WIN32)
    #define DKPAS_API __declspec(dllexport)
  #else
    #define DKPAS_API __attribute__((visibility("default")))
  #endif
#else
  #define DKPAS_API
#endif

// Live MIDI event (AS4R-07): passed to dkpas_engine_process as a contiguous
// array of n_events dkpas_midi_event_t. Applied sample-accurately within the
// block to instrument nodes of the active graph. kind: 0=NoteOff,1=NoteOn,2=CC.
typedef struct {
    uint64_t sample_offset;  // 0..frames-1 within this block
    uint8_t  kind;
    uint8_t  channel;
    uint8_t  data1;
    uint8_t  data2;
} dkpas_midi_event_t;

// lifecycle
DKPAS_API dkpas_engine_t* dkpas_engine_create(uint32_t sample_rate, uint16_t channels, uint16_t block_size);
DKPAS_API int dkpas_engine_open(dkpas_engine_t* e);
DKPAS_API int dkpas_engine_start(dkpas_engine_t* e);
DKPAS_API int dkpas_engine_stop(dkpas_engine_t* e);
DKPAS_API int dkpas_engine_seek(dkpas_engine_t* e, int64_t sample);
DKPAS_API int dkpas_engine_process(dkpas_engine_t* e, const float* in, float* out, uint32_t frames, uint32_t n_events, const void* events);
// AS6R-02/6B: OFFLINE render (capture/render/explicit control-thread calls).
// Works in STOPPED (device stopped + quiescent). NOT the device callback entry.
DKPAS_API int dkpas_engine_process_offline(dkpas_engine_t* e, const float* in, float* out, uint32_t frames, uint32_t n_events, const void* events);
DKPAS_API int dkpas_engine_reset(dkpas_engine_t* e);
DKPAS_API void dkpas_engine_shutdown(dkpas_engine_t* e);

// graph
DKPAS_API dkpas_graph_t* dkpas_graph_create(uint32_t sample_rate, uint16_t channels);
DKPAS_API int dkpas_graph_add_oscillator(dkpas_graph_t* g, const char* id, double freq, int wave_type, const char* out_bus);
DKPAS_API int dkpas_graph_add_input(dkpas_graph_t* g, const char* id, const char* out_bus);
DKPAS_API int dkpas_graph_add_gain(dkpas_graph_t* g, const char* id, float gain_db, float pan, const char* out_bus);
DKPAS_API int dkpas_graph_add_delay(dkpas_graph_t* g, const char* id, uint32_t delay_samples, const char* out_bus);
DKPAS_API int dkpas_graph_add_midi_instrument(dkpas_graph_t* g, const char* id, const char* out_bus);
DKPAS_API int dkpas_graph_add_audio_clip(dkpas_graph_t* g, const char* id, const float* data, uint32_t channels, uint32_t frames, uint32_t start, uint32_t length, const char* out_bus);
DKPAS_API int dkpas_graph_add_midi(dkpas_graph_t* g, const char* node_id, const uint32_t* samples, const uint8_t* kinds, const uint8_t* channels_, const uint8_t* d1, const uint8_t* d2, uint32_t n);
DKPAS_API int dkpas_graph_add_latency_node(dkpas_graph_t* g, const char* id, uint32_t latency, const char* out_bus);
DKPAS_API int dkpas_graph_set_in_bus(dkpas_graph_t* g, const char* node_id, const char* in_bus);
DKPAS_API int dkpas_graph_prepare(dkpas_graph_t* g);
DKPAS_API int dkpas_engine_set_graph(dkpas_engine_t* e, dkpas_graph_t* g);
DKPAS_API int dkpas_engine_set_synth_input(dkpas_engine_t* e, int mode);

// Query the engine's negotiated format (AS6R-05): the device layer uses this to
// configure the native callback at the SAME rate/channels/block as the engine,
// instead of fixed defaults. Returns DKPAS_OK or DKPAS_ERR_INVALID.
DKPAS_API int dkpas_engine_get_format(dkpas_engine_t* e, uint32_t* sr, uint16_t* ch, uint16_t* bs);
DKPAS_API int dkpas_engine_get_meter(dkpas_engine_t* e, float* rms_l, float* rms_r, int64_t* position);
// AS6-06 streaming capture (callback -> SPSC ring -> writer -> atomic file).
DKPAS_API int dkpas_engine_start_capture(dkpas_engine_t* e, const char* path);
DKPAS_API int dkpas_engine_stop_capture(dkpas_engine_t* e);
DKPAS_API int dkpas_engine_get_capture_status(dkpas_engine_t* e, uint64_t* captured, uint64_t* dropped);
DKPAS_API void dkpas_graph_destroy(dkpas_graph_t* g);
// AS8R-01 (DKP OS) test hook: 1 if the handle is a live (not freed) graph, else 0.
DKPAS_API int dkpas_graph_test_is_live(const dkpas_graph_t* g);

// offline render to a WAV file
DKPAS_API int dkpas_render_wav(dkpas_graph_t* g, const char* path, uint32_t total_frames, uint32_t block_size);

// null backend callback thread (realtime-paced on monotonic clock).
// realtime_pace != 0 => sleep_until the next block deadline; == 0 => accelerated.
DKPAS_API int dkpas_null_backend_run(dkpas_engine_t* e, uint32_t blocks, int realtime_pace);
// metrics
typedef struct {
    uint64_t blocks;
    uint64_t alloc_count;
    uint64_t free_count;
    uint64_t lock_count;
    int violation_detected;
    double p50_us;
    double p95_us;
    double p99_us;
    double max_us;
    uint64_t deadline_misses;
    uint64_t frames_in;
    uint64_t frames_out;
    uint64_t callbacks;
    uint64_t generation;
} dkpas_rt_metrics_t;
DKPAS_API int dkpas_engine_get_rt_metrics(dkpas_engine_t* e, dkpas_rt_metrics_t* out);

// DKP OS (D6, AS8R-06): capture facts for the take — engine position of the first captured frame (-1: none),
// complete frames written, frames dropped on overflow (whole blocks), channel count. The writer stops with
// DKPAS_ERR_OVERFLOW before a WAV would exceed the 4 GiB RIFF limit.
// test hook: hold the capture writer so the ring overflows deterministically (tests only)
DKPAS_API void dkpas_engine_test_pause_capture_writer(dkpas_engine_t* e, int paused);
DKPAS_API int dkpas_engine_get_capture_info(dkpas_engine_t* e, int64_t* start_frame, uint64_t* frames_written,
                                            uint64_t* frames_dropped, uint16_t* channels);

// DKP OS (D4, AS8R-04): live parameters without a graph swap. A bounded queue (256) from the control thread to
// the audio callback; the callback applies them at the next block start with a per-sample ramp over the block.
// value: GAIN_LINEAR 0..16 (0 = silence), PAN -1..+1. Returns DKPAS_ERR_BUSY when the queue is full (caller
// retries), the message sequence number in *seq_out. dkpas_engine_get_param_ack: last processed sequence number
// and the number of messages that named no gain node of the active graph (dropped, never applied elsewhere).
enum { DKPAS_PARAM_GAIN_LINEAR = 0, DKPAS_PARAM_PAN = 1,
       DKPAS_PARAM_PAN_LAW_ALWAYS = 2 /* graph-only: 1 = FIX-08 track law (constant power at centre too) */ };
DKPAS_API int dkpas_engine_set_param(dkpas_engine_t* e, const char* node_id, int param, float value,
                                     uint64_t* seq_out);
DKPAS_API int dkpas_engine_get_param_ack(dkpas_engine_t* e, uint64_t* applied_seq, uint64_t* dropped);
// The same parameters on a graph that is still being built (before dkpas_engine_set_graph).
DKPAS_API int dkpas_graph_set_param(dkpas_graph_t* g, const char* node_id, int param, float value);

DKPAS_API uint64_t dkpas_api_version(void);

// ---- Test hooks (NOT for production; deterministic AS6R-03/04 tests) ----
DKPAS_API void dkpas_engine_test_pause_reclaimer(dkpas_engine_t* e, int paused);
DKPAS_API uint64_t dkpas_test_graphs_live(void);
DKPAS_API void dkpas_engine_test_push_metric(dkpas_engine_t* e, double us);

#ifdef __cplusplus
}
#endif
