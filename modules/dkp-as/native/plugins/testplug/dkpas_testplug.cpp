// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// plugins/testplug/dkpas_testplug.cpp — deterministic CLAP test plugins of DKP Audio Studio (DKP-DEV-011-R1, D).
// Three plugins in one binary, built locally (no third-party code besides the CLAP headers, MIT):
//   org.dkp-os.test.gain   — stereo gain, parameter 1 "gain" (linear 0..4, default 1), sample-accurate changes,
//                            saves/loads its parameter as state
//   org.dkp-os.test.delay  — stereo delay of exactly 100 frames, reported as latency (PDC test)
//   org.dkp-os.test.sine   — instrument: one sine voice per note (equal temperament, A4 = 440 Hz), amplitude = velocity
// Test-only switches (parameter 99 "crash"/"hang" on the gain plugin) let the tests prove crash isolation.
#include <clap/clap.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <chrono>

namespace {

enum Kind { GAIN, DELAY, SINE };

struct Inst {
    clap_plugin_t plugin;
    const clap_host_t* host;
    Kind kind;
    double sr = 48000.0;
    double gain = 1.0;
    double fault = 0.0;          // 1 = crash on next process, 2 = hang on next process
    float ring[2][100] = {};
    unsigned wp = 0;
    struct Voice { bool on = false; int key = 0; double phase = 0, amp = 0; } voices[16];
};

const char* gain_features[] = {CLAP_PLUGIN_FEATURE_AUDIO_EFFECT, CLAP_PLUGIN_FEATURE_UTILITY, nullptr};
const char* delay_features[] = {CLAP_PLUGIN_FEATURE_AUDIO_EFFECT, CLAP_PLUGIN_FEATURE_DELAY, nullptr};
const char* sine_features[] = {CLAP_PLUGIN_FEATURE_INSTRUMENT, CLAP_PLUGIN_FEATURE_SYNTHESIZER, nullptr};
const clap_plugin_descriptor_t descs[3] = {
    {CLAP_VERSION_INIT, "org.dkp-os.test.gain", "DKP Test Gain", "DKP OS", "", "", "", "1.0.0", "", gain_features},
    {CLAP_VERSION_INIT, "org.dkp-os.test.delay", "DKP Test Delay", "DKP OS", "", "", "", "1.0.0", "", delay_features},
    {CLAP_VERSION_INIT, "org.dkp-os.test.sine", "DKP Test Sine", "DKP OS", "", "", "", "1.0.0", "", sine_features},
};

Inst* self(const clap_plugin_t* p) { return (Inst*)p->plugin_data; }

// ---- audio ports ----
uint32_t ports_count(const clap_plugin_t* p, bool is_input) { return is_input && self(p)->kind == SINE ? 0 : 1; }
bool ports_get(const clap_plugin_t* p, uint32_t index, bool is_input, clap_audio_port_info_t* info) {
    if (index != 0 || (is_input && self(p)->kind == SINE)) return false;
    info->id = is_input ? 0 : 1;
    std::snprintf(info->name, sizeof(info->name), "%s", is_input ? "in" : "out");
    info->flags = CLAP_AUDIO_PORT_IS_MAIN;
    info->channel_count = 2;
    info->port_type = CLAP_PORT_STEREO;
    info->in_place_pair = CLAP_INVALID_ID;
    return true;
}
const clap_plugin_audio_ports_t audio_ports = {ports_count, ports_get};

// ---- note ports (instrument) ----
uint32_t notes_count(const clap_plugin_t* p, bool is_input) { return is_input && self(p)->kind == SINE ? 1 : 0; }
bool notes_get(const clap_plugin_t* p, uint32_t index, bool is_input, clap_note_port_info_t* info) {
    if (index != 0 || !is_input || self(p)->kind != SINE) return false;
    info->id = 0;
    info->supported_dialects = CLAP_NOTE_DIALECT_CLAP | CLAP_NOTE_DIALECT_MIDI;
    info->preferred_dialect = CLAP_NOTE_DIALECT_CLAP;
    std::snprintf(info->name, sizeof(info->name), "notes");
    return true;
}
const clap_plugin_note_ports_t note_ports = {notes_count, notes_get};

// ---- params (gain plugin) ----
uint32_t params_count(const clap_plugin_t* p) { return self(p)->kind == GAIN ? 2 : 0; }
bool params_info(const clap_plugin_t* p, uint32_t index, clap_param_info_t* info) {
    if (self(p)->kind != GAIN || index > 1) return false;
    std::memset(info, 0, sizeof(*info));
    if (index == 0) {
        info->id = 1; info->flags = CLAP_PARAM_IS_AUTOMATABLE;
        std::snprintf(info->name, sizeof(info->name), "gain");
        info->min_value = 0.0; info->max_value = 4.0; info->default_value = 1.0;
    } else {
        info->id = 99; info->flags = CLAP_PARAM_IS_HIDDEN | CLAP_PARAM_IS_STEPPED;
        std::snprintf(info->name, sizeof(info->name), "fault (test)");
        info->min_value = 0.0; info->max_value = 2.0; info->default_value = 0.0;
    }
    return true;
}
bool params_value(const clap_plugin_t* p, clap_id id, double* v) {
    if (id == 1) { *v = self(p)->gain; return true; }
    if (id == 99) { *v = self(p)->fault; return true; }
    return false;
}
bool params_to_text(const clap_plugin_t*, clap_id, double v, char* out, uint32_t n) { std::snprintf(out, n, "%.4f", v); return true; }
bool params_from_text(const clap_plugin_t*, clap_id, const char* t, double* v) { *v = std::atof(t); return true; }
void apply_event(Inst* s, const clap_event_header_t* h);
void params_flush(const clap_plugin_t* p, const clap_input_events_t* in, const clap_output_events_t*) {
    for (uint32_t i = 0, n = in->size(in); i < n; ++i) apply_event(self(p), in->get(in, i));
}
const clap_plugin_params_t params_ext = {params_count, params_info, params_value, params_to_text, params_from_text, params_flush};

// ---- state (gain) ----
bool state_save(const clap_plugin_t* p, const clap_ostream_t* s) {
    const double g = self(p)->gain;
    return s->write(s, &g, sizeof(g)) == (int64_t)sizeof(g);
}
bool state_load(const clap_plugin_t* p, const clap_istream_t* s) {
    double g = 1.0;
    if (s->read(s, &g, sizeof(g)) != (int64_t)sizeof(g) || !(g >= 0.0 && g <= 4.0)) return false;
    self(p)->gain = g;
    return true;
}
const clap_plugin_state_t state_ext = {state_save, state_load};

// ---- latency (delay) ----
uint32_t latency_get(const clap_plugin_t* p) { return self(p)->kind == DELAY ? 100 : 0; }
const clap_plugin_latency_t latency_ext = {latency_get};

void apply_event(Inst* s, const clap_event_header_t* h) {
    if (h->space_id != CLAP_CORE_EVENT_SPACE_ID) return;
    if (h->type == CLAP_EVENT_PARAM_VALUE) {
        auto* e = (const clap_event_param_value_t*)h;
        if (e->param_id == 1) s->gain = e->value;
        if (e->param_id == 99) s->fault = e->value;
    } else if (h->type == CLAP_EVENT_NOTE_ON && s->kind == SINE) {
        auto* e = (const clap_event_note_t*)h;
        for (auto& v : s->voices)
            if (!v.on) { v.on = true; v.key = e->key; v.phase = 0; v.amp = e->velocity; break; }
    } else if (h->type == CLAP_EVENT_NOTE_OFF && s->kind == SINE) {
        auto* e = (const clap_event_note_t*)h;
        for (auto& v : s->voices) if (v.on && v.key == e->key) v.on = false;
    }
}

clap_process_status process(const clap_plugin_t* p, const clap_process_t* pr) {
    Inst* s = self(p);
    if (s->fault == 1.0) std::abort();                                   // test: crash
    if (s->fault == 2.0) for (;;) std::this_thread::sleep_for(std::chrono::seconds(1));   // test: hang
    const uint32_t n = pr->frames_count;
    const uint32_t ne = pr->in_events->size(pr->in_events);
    uint32_t ev = 0;
    float** out = pr->audio_outputs[0].data32;
    float** in = pr->audio_inputs_count ? pr->audio_inputs[0].data32 : nullptr;
    for (uint32_t i = 0; i < n; ++i) {
        while (ev < ne) {
            const clap_event_header_t* h = pr->in_events->get(pr->in_events, ev);
            if (h->time > i) break;
            apply_event(s, h);
            ++ev;
        }
        for (int c = 0; c < 2; ++c) {
            float x = in ? in[c][i] : 0.0f;
            if (s->kind == GAIN) out[c][i] = (float)(x * s->gain);
            else if (s->kind == DELAY) {
                out[c][i] = s->ring[c][s->wp];
                s->ring[c][s->wp] = x;
            }
        }
        if (s->kind == DELAY) s->wp = (s->wp + 1) % 100;
        if (s->kind == SINE) {
            double acc = 0;
            for (auto& v : s->voices) {
                if (!v.on) continue;
                acc += v.amp * std::sin(v.phase);
                v.phase += 2.0 * 3.14159265358979323846 * 440.0 * std::pow(2.0, (v.key - 69) / 12.0) / s->sr;
                if (v.phase > 6.283185307179586) v.phase -= 6.283185307179586;
            }
            out[0][i] = out[1][i] = (float)acc;
        }
    }
    return CLAP_PROCESS_CONTINUE;
}

const void* get_extension(const clap_plugin_t* p, const char* id) {
    if (!std::strcmp(id, CLAP_EXT_AUDIO_PORTS)) return &audio_ports;
    if (!std::strcmp(id, CLAP_EXT_NOTE_PORTS) && self(p)->kind == SINE) return &note_ports;
    if (!std::strcmp(id, CLAP_EXT_PARAMS) && self(p)->kind == GAIN) return &params_ext;
    if (!std::strcmp(id, CLAP_EXT_STATE) && self(p)->kind == GAIN) return &state_ext;
    if (!std::strcmp(id, CLAP_EXT_LATENCY) && self(p)->kind == DELAY) return &latency_ext;
    return nullptr;
}

const clap_plugin_t* create(const clap_plugin_factory_t*, const clap_host_t* host, const char* id) {
    for (int k = 0; k < 3; ++k) {
        if (std::strcmp(id, descs[k].id) != 0) continue;
        Inst* s = new Inst();
        s->host = host;
        s->kind = (Kind)k;
        s->plugin.desc = &descs[k];
        s->plugin.plugin_data = s;
        s->plugin.init = [](const clap_plugin_t*) { return true; };
        s->plugin.destroy = [](const clap_plugin_t* p) { delete self(p); };
        s->plugin.activate = [](const clap_plugin_t* p, double sr, uint32_t, uint32_t) { self(p)->sr = sr; return true; };
        s->plugin.deactivate = [](const clap_plugin_t*) {};
        s->plugin.start_processing = [](const clap_plugin_t*) { return true; };
        s->plugin.stop_processing = [](const clap_plugin_t*) {};
        s->plugin.reset = [](const clap_plugin_t* p) { std::memset(self(p)->ring, 0, sizeof(self(p)->ring)); };
        s->plugin.process = process;
        s->plugin.get_extension = get_extension;
        s->plugin.on_main_thread = [](const clap_plugin_t*) {};
        return &s->plugin;
    }
    return nullptr;
}

const clap_plugin_factory_t factory = {
    [](const clap_plugin_factory_t*) -> uint32_t { return 3; },
    [](const clap_plugin_factory_t*, uint32_t i) -> const clap_plugin_descriptor_t* { return i < 3 ? &descs[i] : nullptr; },
    create};

}  // namespace

extern "C" {
#ifdef _WIN32
__declspec(dllexport)
#else
__attribute__((visibility("default")))
#endif
extern const clap_plugin_entry_t clap_entry = {
    CLAP_VERSION_INIT,
    [](const char*) { return true; },
    []() {},
    [](const char* fid) -> const void* { return std::strcmp(fid, CLAP_PLUGIN_FACTORY_ID) == 0 ? &factory : nullptr; }};
}
