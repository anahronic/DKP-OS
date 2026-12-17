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

#define DKPAS_API_VERSION 0x00090000ULL  // 0.9.0 — Live session (R1-E) on top of graph v3 (0.8.0)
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

/* ---------------- R1-ENG (DKP-DEV-011-R1): graph v3 ----------------
 * Assets: immutable planar audio shared between graphs (no copy on rebuild). */
DKPAS_API int dkpas_asset_create(const float* planar, uint32_t channels, uint64_t frames, uint32_t sample_rate,
                                 uint64_t* handle);
DKPAS_API int dkpas_asset_release(uint64_t handle);
DKPAS_API int dkpas_asset_info(uint64_t handle, uint32_t* channels, uint64_t* frames, uint32_t* sample_rate);
DKPAS_API uint64_t dkpas_test_assets_alive(void);

/* Generic nodes. type: "strip", "gain", "send", "input", "clips", "metronome", "osc", "sine_inst", "synth",
 * "sampler", "drumrack", "fx.utility", "fx.eq", "fx.comp", "fx.limiter", "fx.gate", "fx.delay", "fx.reverb",
 * "fx.saturator", "fx.chorus", "fx.filter", "fx.meter". Parameter ids: dkpas/params.h. */
DKPAS_API int dkpas_graph_add_node(dkpas_graph_t* g, const char* id, const char* type, const char* in_bus,
                                   const char* out_bus);
DKPAS_API int dkpas_graph_set_sidechain(dkpas_graph_t* g, const char* node_id, const char* sc_bus);
DKPAS_API int dkpas_graph_add_aux_out(dkpas_graph_t* g, const char* node_id, const char* bus);
DKPAS_API int dkpas_graph_node_param(dkpas_graph_t* g, const char* node_id, uint32_t param, float value);
DKPAS_API int dkpas_graph_add_clip(dkpas_graph_t* g, const char* node_id, uint64_t asset, int64_t position,
                                   uint64_t src_offset, uint64_t length, float gain, float pan, uint64_t fade_in,
                                   uint64_t fade_out, int reverse);
DKPAS_API int dkpas_graph_set_sample(dkpas_graph_t* g, const char* node_id, uint32_t slot, uint64_t asset,
                                     uint8_t root, uint8_t lo_key, uint8_t hi_key, uint8_t lo_vel, uint8_t hi_vel);
/* shapes: 0 linear, 1 step, 2 linear in log domain (gain in dB); positions in samples, non-decreasing */
DKPAS_API int dkpas_graph_add_automation(dkpas_graph_t* g, const char* node_id, uint32_t param, uint32_t n,
                                         const int64_t* pos, const float* values, const uint8_t* shapes);
DKPAS_API int dkpas_graph_set_tempo(dkpas_graph_t* g, uint32_t n, const int64_t* samples, const double* bpm,
                                    const uint8_t* num, const uint8_t* den);
DKPAS_API int dkpas_graph_add_midi64(dkpas_graph_t* g, const char* node_id, const int64_t* samples,
                                     const uint8_t* kinds, const uint8_t* ch_, const uint8_t* d1,
                                     const uint8_t* d2, uint32_t n);
DKPAS_API int dkpas_graph_get_latency(dkpas_graph_t* g, uint32_t* total);
DKPAS_API int dkpas_graph_node_info(dkpas_graph_t* g, const char* node_id, uint32_t* latency, uint32_t* pdc,
                                    uint32_t* in_lat, uint32_t* tail);
DKPAS_API const char* dkpas_graph_error(dkpas_graph_t* g);
/* R1-D: out-of-process plugins (type "plugin"): attach the node to a plugin host stream file, map parameter slots */
DKPAS_API int dkpas_graph_plugin_attach(dkpas_graph_t* g, const char* node_id, const char* path);
DKPAS_API int dkpas_graph_plugin_map_param(dkpas_graph_t* g, const char* node_id, uint32_t slot, uint32_t plugin_param,
                                           double lo, double hi);
DKPAS_API int dkpas_engine_get_plugin_stats(dkpas_engine_t* e, const char* node_id, uint64_t* misses, uint64_t* chunks);

/* Live control of the active graph */
DKPAS_API int dkpas_engine_set_node_param(dkpas_engine_t* e, const char* node_id, uint32_t param, float value,
                                          uint64_t* seq_out);
DKPAS_API int dkpas_engine_touch(dkpas_engine_t* e, const char* node_id, uint32_t param, int hold, uint64_t* seq_out);
DKPAS_API int dkpas_engine_set_loop(dkpas_engine_t* e, int64_t start, int64_t end, int enabled);
DKPAS_API int dkpas_engine_get_loop_wraps(dkpas_engine_t* e, uint64_t* wraps);
DKPAS_API int dkpas_engine_set_playing(dkpas_engine_t* e, int playing);
DKPAS_API int dkpas_engine_set_midi_target(dkpas_engine_t* e, const char* node_id);
DKPAS_API int dkpas_engine_send_midi(dkpas_engine_t* e, const char* node_id, const dkpas_midi_event_t* evs, uint32_t n);
DKPAS_API int dkpas_engine_get_midi_dropped(dkpas_engine_t* e, uint64_t* dropped);
DKPAS_API int dkpas_engine_get_node_meter(dkpas_engine_t* e, const char* node_id, float* out4);
DKPAS_API int dkpas_engine_get_latency(dkpas_engine_t* e, uint32_t* total);
DKPAS_API int dkpas_engine_read_scope(dkpas_engine_t* e, const char* node_id, float* out, uint32_t n, uint32_t* got);

/* R1-E: Live session. A Live track has session slots (scene index) played by a "launcher" node (audio) and/or an
 * instrument node (MIDI), and an arrangement node that is silenced while the session owns the track. Slots are part
 * of the graph; what plays and what is queued belongs to the engine and survives graph rebuilds.
 * Quantisation: 0 immediate (after a 2 ms declick), >0 beats, <0 bars (-1 = 1 bar, -2 = 2 bars, -4 = 4 bars). */
DKPAS_API int dkpas_graph_live_track(dkpas_graph_t* g, const char* track_id, const char* audio_node,
                                     const char* midi_node, const char* gate_node);
DKPAS_API int dkpas_graph_live_audio_slot(dkpas_graph_t* g, const char* track_id, uint32_t slot, uint64_t asset,
                                          uint64_t src, uint64_t len, uint64_t start, uint64_t loop_start,
                                          uint64_t loop_end, int loop, float gain, float pan, uint64_t fade_in,
                                          uint64_t fade_out, int reverse);
DKPAS_API int dkpas_graph_live_midi_slot(dkpas_graph_t* g, const char* track_id, uint32_t slot, uint32_t n,
                                         const double* beats, const uint8_t* kinds, const uint8_t* ch_,
                                         const uint8_t* d1, const uint8_t* d2, double len_b, double start_b,
                                         double loop_start_b, double loop_end_b, int loop);
/* follow actions: 0 none, 1 stop, 2 again, 3 next, 4 previous, 5 first, 6 last, 7 any, 8 other */
DKPAS_API int dkpas_graph_live_follow(dkpas_graph_t* g, const char* track_id, uint32_t slot, double after_beats,
                                      uint32_t action);
DKPAS_API int dkpas_graph_live_scene(dkpas_graph_t* g, uint32_t scene, double bpm);
/* the project's ticks per beat: live tempo changes land on this grid (0 = anywhere) */
DKPAS_API int dkpas_graph_set_ppq(dkpas_graph_t* g, uint32_t ppq);

/* R1-F: live 'EBU Mode' loudness meter of an fx.loudness node (BS.1770, Tech 3341/3342). LUFS/LU; -200 = no value
 * yet. control op: 0 reset, 1 pause (integrated/LRA/max stop, M/S continue), 2 run. A rebuilt graph continues the
 * measurement of a meter node with the same id. */
typedef struct dkpas_loudness_s {
    double momentary, short_term, integrated, lra, max_momentary, max_short_term;
    double true_peak_dbtp, sample_peak_dbfs;
    double seconds;          /* measured duration (running) */
    uint64_t gating_blocks;  /* 400 ms blocks above -70 LUFS so far */
    int32_t running;
} dkpas_loudness_t;
DKPAS_API int dkpas_engine_get_loudness(dkpas_engine_t* e, const char* node_id, dkpas_loudness_t* out);
DKPAS_API int dkpas_engine_loudness_control(dkpas_engine_t* e, const char* node_id, int op);
/* ops: 1 launch(track, slot), 2 stop(track), 3 scene(slot), 4 stop all, 5 back to arrangement(track or all),
 * 6 panic, 7 tempo(bpm), 8 tempo committed to the project, 9 cancel queued(track), 10 reset. flags: 1 legato */
DKPAS_API int dkpas_engine_live_command(dkpas_engine_t* e, uint32_t op, const char* track_id, int32_t slot,
                                        double quant, uint32_t flags, double bpm, uint64_t* seq_out);
typedef struct dkpas_live_event_s {
    uint32_t kind;     /* 1 queued, 2 started, 3 stopped, 4 back, 5 tempo, 6 cancelled, 7 midi in, 8 failed, 9 ended */
    int32_t slot;      /* queued: slot, -1 stop, -3 back */
    int64_t sample;    /* exact transport sample of the transition */
    double beat;       /* beat at `sample`; tempo: bpm */
    uint64_t track;    /* FNV-1a 64 of the track id (0: global) */
    uint64_t seq;      /* command sequence (0: follow action / end of clip) */
    uint32_t fade;     /* stopped: declick fade that ends at `sample` */
    uint8_t midi[4];   /* midi in: kind, channel, data1, data2 */
} dkpas_live_event_t;
DKPAS_API int dkpas_engine_live_events(dkpas_engine_t* e, dkpas_live_event_t* out, uint32_t max, uint32_t* got);
DKPAS_API int dkpas_engine_live_reset(dkpas_engine_t* e);
DKPAS_API int dkpas_engine_live_capture_midi(dkpas_engine_t* e, int on);
DKPAS_API int dkpas_engine_live_stats(dkpas_engine_t* e, uint64_t* events_dropped, uint64_t* midi_dropped);

#ifdef __cplusplus
}
#endif
