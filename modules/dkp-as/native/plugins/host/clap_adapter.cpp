// plugins/host/clap_adapter.cpp — CLAP hosting for dkpas_plugin_host (DKP-DEV-011-R1, stage D).
// Loads a .clap binary, enumerates/instantiates a plugin, audio ports, note input, parameters, state, latency,
// tail, GUI (win32 embedded into the host window). Main-thread work and the audio thread are kept apart as the
// CLAP threading model requires; the host's request_callback is serviced from idle() on the main thread.
#include "host_common.h"
#include <clap/clap.h>
#include <algorithm>
#include <atomic>
#include <cstring>
#include <thread>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <dlfcn.h>
#endif

namespace dkph {
namespace {

struct Lib {
    void* handle = nullptr;
    const clap_plugin_entry_t* entry = nullptr;
    std::string path;
    bool open(const std::string& p, std::string& err) {
        path = p;
#ifdef _WIN32
        int n = MultiByteToWideChar(CP_UTF8, 0, p.c_str(), -1, nullptr, 0);
        std::wstring w(n > 0 ? n : 1, L' ');
        if (n > 0) MultiByteToWideChar(CP_UTF8, 0, p.c_str(), -1, &w[0], n);
        HMODULE h = LoadLibraryExW(w.c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
        if (!h) { err = "cannot load the plugin binary"; return false; }
        handle = h;
        entry = (const clap_plugin_entry_t*)GetProcAddress(h, "clap_entry");
#else
        handle = dlopen(p.c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!handle) { err = std::string("cannot load the plugin binary: ") + dlerror(); return false; }
        entry = (const clap_plugin_entry_t*)dlsym(handle, "clap_entry");
#endif
        if (!entry) { err = "no clap_entry symbol"; return false; }
        if (!clap_version_is_compatible(entry->clap_version)) { err = "incompatible CLAP version"; return false; }
        if (!entry->init(p.c_str())) { err = "clap_entry.init failed"; entry = nullptr; return false; }
        return true;
    }
    ~Lib() {
        if (entry) entry->deinit();
        // the library stays mapped until process exit: some plugins keep threads alive after deinit
    }
};

PluginDesc describe(const clap_plugin_descriptor_t* d) {
    PluginDesc out;
    out.format = "clap";
    out.id = d->id ? d->id : "";
    out.name = d->name ? d->name : "";
    out.vendor = d->vendor ? d->vendor : "";
    out.version = d->version ? d->version : "";
    out.category = "effect";
    if (d->features)
        for (const char* const* f = d->features; *f; ++f)
            if (std::strcmp(*f, CLAP_PLUGIN_FEATURE_INSTRUMENT) == 0) out.category = "instrument";
    return out;
}

// ---------------- streams for state ----------------
struct OStream {
    clap_ostream_t s;
    std::vector<std::uint8_t>* buf;
    static int64_t write(const clap_ostream_t* st, const void* b, uint64_t n) {
        auto* self = (OStream*)st->ctx;
        const auto* p = (const std::uint8_t*)b;
        if (self->buf->size() + n > (64ull << 20)) return -1;         // 64 MiB state limit
        self->buf->insert(self->buf->end(), p, p + n);
        return (int64_t)n;
    }
};
struct IStream {
    clap_istream_t s;
    const std::vector<std::uint8_t>* buf;
    std::size_t pos = 0;
    static int64_t read(const clap_istream_t* st, void* b, uint64_t n) {
        auto* self = (IStream*)st->ctx;
        std::size_t left = self->buf->size() - self->pos;
        std::size_t k = (std::size_t)std::min<uint64_t>(n, left);
        std::memcpy(b, self->buf->data() + self->pos, k);
        self->pos += k;
        return (int64_t)k;
    }
};

// ---------------- events passed to process() ----------------
struct InEvents {
    clap_input_events_t list;
    std::vector<const clap_event_header_t*> ptrs;
    std::vector<clap_event_note_t> notes;
    std::vector<clap_event_midi_t> midi;
    std::vector<clap_event_param_value_t> params;
    static uint32_t size(const clap_input_events_t* l) { return (uint32_t)((InEvents*)l->ctx)->ptrs.size(); }
    static const clap_event_header_t* get(const clap_input_events_t* l, uint32_t i) {
        auto* self = (InEvents*)l->ctx;
        return i < self->ptrs.size() ? self->ptrs[i] : nullptr;
    }
};
struct OutEvents {
    clap_output_events_t list;
    static bool try_push(const clap_output_events_t*, const clap_event_header_t*) { return true; }  // ignored
};

class ClapPlugin : public Plugin {
public:
    std::unique_ptr<Lib> lib;
    const clap_plugin_t* p = nullptr;
    clap_host_t host{};
    const clap_plugin_params_t* ext_params = nullptr;
    const clap_plugin_state_t* ext_state = nullptr;
    const clap_plugin_latency_t* ext_latency = nullptr;
    const clap_plugin_tail_t* ext_tail = nullptr;
    const clap_plugin_audio_ports_t* ext_audio = nullptr;
    const clap_plugin_note_ports_t* ext_notes = nullptr;
    const clap_plugin_gui_t* ext_gui = nullptr;
    std::uint32_t nin = 0, nout = 2;
    bool active = false, processing = false, gui_created = false;
    std::atomic<bool> callback_requested{false}, restart_requested{false};
    std::thread::id main_thread = std::this_thread::get_id();
    InEvents ev;
    OutEvents oev;
    std::vector<float*> in_ptrs, out_ptrs;
    std::vector<float> dummy_in;

    ~ClapPlugin() override {
        if (p) {
            if (gui_created && ext_gui) ext_gui->destroy(p);
            if (active) p->deactivate(p);
            p->destroy(p);
        }
    }

    static bool is_main_thread(const clap_host_t* h) {
        return std::this_thread::get_id() == ((const ClapPlugin*)h->host_data)->main_thread;
    }
    static bool is_audio_thread(const clap_host_t* h) { return !is_main_thread(h); }
    // host callbacks (static, data in host_data)
    static const void* host_get_extension(const clap_host_t* h, const char* id) {
        static const clap_host_log_t log_ext = {[](const clap_host_t*, clap_log_severity, const char* msg) {
            std::fprintf(stderr, "[plugin] %s\n", msg ? msg : "");
        }};
        static const clap_host_thread_check_t tc = {is_main_thread, is_audio_thread};
        static const clap_host_latency_t lat = {[](const clap_host_t* h) {
            ((ClapPlugin*)h->host_data)->restart_requested = true;     // engine re-reads latency (PDC)
        }};
        static const clap_host_params_t prm = {
            [](const clap_host_t*, clap_param_rescan_flags) {}, [](const clap_host_t*, clap_id, clap_param_clear_flags) {},
            [](const clap_host_t* h) { ((ClapPlugin*)h->host_data)->callback_requested = true; }};
        static const clap_host_state_t st = {[](const clap_host_t*) {}};
        static const clap_host_gui_t gui = {
            [](const clap_host_t*) {},                                         // resize_hints_changed
            [](const clap_host_t*, uint32_t, uint32_t) { return true; },        // request_resize
            [](const clap_host_t*) { return false; },                          // request_show
            [](const clap_host_t*) { return false; },                          // request_hide
            [](const clap_host_t*, bool) {}};                                  // closed
        static const clap_host_audio_ports_t ap = {[](const clap_host_t*, uint32_t) { return false; },
                                                   [](const clap_host_t* h, uint32_t) { ((ClapPlugin*)h->host_data)->restart_requested = true; }};
        static const clap_host_note_ports_t np = {[](const clap_host_t*) -> uint32_t { return CLAP_NOTE_DIALECT_CLAP | CLAP_NOTE_DIALECT_MIDI; },
                                                  [](const clap_host_t*, uint32_t) {}};
        if (!std::strcmp(id, CLAP_EXT_LOG)) return &log_ext;
        if (!std::strcmp(id, CLAP_EXT_THREAD_CHECK)) return &tc;
        if (!std::strcmp(id, CLAP_EXT_LATENCY)) return &lat;
        if (!std::strcmp(id, CLAP_EXT_PARAMS)) return &prm;
        if (!std::strcmp(id, CLAP_EXT_STATE)) return &st;
        if (!std::strcmp(id, CLAP_EXT_GUI)) return &gui;
        if (!std::strcmp(id, CLAP_EXT_AUDIO_PORTS)) return &ap;
        if (!std::strcmp(id, CLAP_EXT_NOTE_PORTS)) return &np;
        return nullptr;
    }

    bool init(std::unique_ptr<Lib> l, const std::string& id, std::string& err) {
        lib = std::move(l);
        auto* f = (const clap_plugin_factory_t*)lib->entry->get_factory(CLAP_PLUGIN_FACTORY_ID);
        if (!f) { err = "no plugin factory"; return false; }
        host.clap_version = CLAP_VERSION;
        host.host_data = this;
        host.name = "DKP Audio Studio";
        host.vendor = "DKP OS";
        host.url = "";
        host.version = "0.8";
        host.get_extension = host_get_extension;
        host.request_restart = [](const clap_host_t* h) { ((ClapPlugin*)h->host_data)->restart_requested = true; };
        host.request_process = [](const clap_host_t*) {};
        host.request_callback = [](const clap_host_t* h) { ((ClapPlugin*)h->host_data)->callback_requested = true; };
        const clap_plugin_descriptor_t* d = nullptr;
        for (uint32_t i = 0, n = f->get_plugin_count(f); i < n; ++i) {
            const clap_plugin_descriptor_t* di = f->get_plugin_descriptor(f, i);
            if (di && di->id && id == di->id) d = di;
        }
        if (!d) { err = "plugin id not found in the binary"; return false; }
        desc = describe(d);
        p = f->create_plugin(f, &host, d->id);
        if (!p) { err = "create_plugin failed"; return false; }
        if (!p->init(p)) { err = "plugin init failed"; p->destroy(p); p = nullptr; return false; }
        ext_params = (const clap_plugin_params_t*)p->get_extension(p, CLAP_EXT_PARAMS);
        ext_state = (const clap_plugin_state_t*)p->get_extension(p, CLAP_EXT_STATE);
        ext_latency = (const clap_plugin_latency_t*)p->get_extension(p, CLAP_EXT_LATENCY);
        ext_tail = (const clap_plugin_tail_t*)p->get_extension(p, CLAP_EXT_TAIL);
        ext_audio = (const clap_plugin_audio_ports_t*)p->get_extension(p, CLAP_EXT_AUDIO_PORTS);
        ext_notes = (const clap_plugin_note_ports_t*)p->get_extension(p, CLAP_EXT_NOTE_PORTS);
        ext_gui = (const clap_plugin_gui_t*)p->get_extension(p, CLAP_EXT_GUI);
        nin = port_channels(true);
        nout = port_channels(false);
        if (nout == 0) { err = "the plugin has no audio output"; return false; }
        return true;
    }
    uint32_t port_channels(bool input) {
        if (!ext_audio || ext_audio->count(p, input) == 0) return input ? 0 : 2;
        clap_audio_port_info_t info{};
        if (!ext_audio->get(p, 0, input, &info)) return input ? 0 : 2;     // main port only
        return std::min<uint32_t>(info.channel_count, dkp_plugin::MAX_CH);
    }

    bool activate(double sr, std::uint32_t block) override {
        in_ptrs.assign(std::max<uint32_t>(nin, 1), nullptr);
        out_ptrs.assign(std::max<uint32_t>(nout, 1), nullptr);
        active = p->activate(p, sr, 1, block);
        return active;
    }
    void deactivate() override {
        if (active) { p->deactivate(p); active = false; }
    }
    std::uint32_t in_channels() const override { return nin; }
    std::uint32_t out_channels() const override { return nout; }
    std::uint32_t latency() override { return ext_latency ? ext_latency->get(p) : 0; }
    std::uint32_t tail() override { return ext_tail ? ext_tail->get(p) : 0; }
    std::vector<ParamInfo> params() override {
        std::vector<ParamInfo> out;
        if (!ext_params) return out;
        for (uint32_t i = 0, n = std::min<uint32_t>(ext_params->count(p), 8192); i < n; ++i) {
            clap_param_info_t info{};
            if (!ext_params->get_info(p, i, &info)) continue;
            ParamInfo pi;
            pi.id = info.id; pi.name = info.name; pi.module = info.module;
            pi.min = info.min_value; pi.max = info.max_value; pi.def = info.default_value;
            pi.automatable = (info.flags & CLAP_PARAM_IS_AUTOMATABLE) != 0;
            pi.stepped = (info.flags & CLAP_PARAM_IS_STEPPED) != 0;
            pi.hidden = (info.flags & CLAP_PARAM_IS_HIDDEN) != 0;
            pi.readonly = (info.flags & CLAP_PARAM_IS_READONLY) != 0;
            out.push_back(pi);
        }
        return out;
    }
    bool get_param(std::uint32_t id, double& v) override { return ext_params && ext_params->get_value(p, id, &v); }
    bool get_state(std::vector<std::uint8_t>& out) override {
        if (!ext_state) return false;
        OStream os{{nullptr, OStream::write}, &out};
        os.s.ctx = &os;
        return ext_state->save(p, &os.s);
    }
    bool set_state(const std::vector<std::uint8_t>& in) override {
        if (!ext_state) return false;
        IStream is{{nullptr, IStream::read}, &in};
        is.s.ctx = &is;
        return ext_state->load(p, &is.s);
    }
    bool gui_supported() override {
#ifdef _WIN32
        return ext_gui && ext_gui->is_api_supported(p, CLAP_WINDOW_API_WIN32, false);
#else
        return ext_gui && ext_gui->is_api_supported(p, CLAP_WINDOW_API_X11, false);
#endif
    }
    bool gui_show(void* parent, std::uint32_t& w, std::uint32_t& h) override {
        if (!gui_supported()) return false;
#ifdef _WIN32
        const char* api = CLAP_WINDOW_API_WIN32;
#else
        const char* api = CLAP_WINDOW_API_X11;
#endif
        if (!gui_created) {
            if (!ext_gui->create(p, api, false)) return false;
            gui_created = true;
        }
        clap_window_t win{};
        win.api = api;
#ifdef _WIN32
        win.win32 = parent;
#else
        win.x11 = (clap_xwnd)(uintptr_t)parent;
#endif
        if (!ext_gui->set_parent(p, &win)) return false;
        ext_gui->get_size(p, &w, &h);
        return ext_gui->show(p);
    }
    void gui_hide() override {
        if (gui_created) { ext_gui->hide(p); ext_gui->destroy(p); gui_created = false; }
    }
    void idle() override {
        if (callback_requested.exchange(false)) p->on_main_thread(p);
    }

    bool process(dkp_plugin::Slot& s, std::uint32_t block, std::uint64_t steady) override {
        if (!processing) {
            if (!p->start_processing(p)) return false;
            processing = true;
        }
        const uint32_t n = std::min(s.frames, block);
        // events: notes (CLAP dialect), other MIDI as raw MIDI, parameter values; sorted by time already
        ev.ptrs.clear(); ev.notes.clear(); ev.midi.clear(); ev.params.clear();
        const uint32_t ne = std::min<uint32_t>(s.n_events, dkp_plugin::MAX_EVENTS);
        const uint32_t nc = std::min<uint32_t>(s.n_changes, dkp_plugin::MAX_PCHANGES);
        std::vector<std::pair<std::uint32_t, double>> q;
        if (q_mu.try_lock()) { q.swap(queued); q_mu.unlock(); }
        ev.notes.reserve(ne); ev.midi.reserve(ne); ev.params.reserve(nc + q.size());
        for (auto& [id, v] : q) {
            clap_event_param_value_t e{};
            e.header = {sizeof(e), 0, CLAP_CORE_EVENT_SPACE_ID, CLAP_EVENT_PARAM_VALUE, 0};
            e.param_id = id; e.cookie = nullptr; e.note_id = -1; e.port_index = -1; e.channel = -1; e.key = -1; e.value = v;
            ev.params.push_back(e);
        }
        for (uint32_t i = 0; i < nc; ++i) {
            const auto& c = s.changes[i];
            clap_event_param_value_t e{};
            e.header = {sizeof(e), std::min(c.offset, n ? n - 1 : 0), CLAP_CORE_EVENT_SPACE_ID, CLAP_EVENT_PARAM_VALUE, 0};
            e.param_id = c.param_id; e.cookie = nullptr; e.note_id = -1; e.port_index = -1; e.channel = -1; e.key = -1;
            e.value = c.value;
            ev.params.push_back(e);
        }
        for (uint32_t i = 0; i < ne; ++i) {
            const auto& m = s.events[i];
            const uint32_t t = std::min(m.offset, n ? n - 1 : 0);
            const uint8_t st = m.status & 0xF0, chn = m.status & 0x0F;
            if (st == 0x90 || st == 0x80) {
                clap_event_note_t e{};
                const bool on = st == 0x90 && m.data2 > 0;
                e.header = {sizeof(e), t, CLAP_CORE_EVENT_SPACE_ID, (uint16_t)(on ? CLAP_EVENT_NOTE_ON : CLAP_EVENT_NOTE_OFF), 0};
                e.note_id = -1; e.port_index = 0; e.channel = chn; e.key = m.data1; e.velocity = m.data2 / 127.0;
                ev.notes.push_back(e);
            } else {
                clap_event_midi_t e{};
                e.header = {sizeof(e), t, CLAP_CORE_EVENT_SPACE_ID, CLAP_EVENT_MIDI, 0};
                e.port_index = 0; e.data[0] = m.status; e.data[1] = m.data1; e.data[2] = m.data2;
                ev.midi.push_back(e);
            }
        }
        for (auto& e : ev.params) ev.ptrs.push_back(&e.header);
        for (auto& e : ev.notes) ev.ptrs.push_back(&e.header);
        for (auto& e : ev.midi) ev.ptrs.push_back(&e.header);
        std::stable_sort(ev.ptrs.begin(), ev.ptrs.end(),
                         [](const clap_event_header_t* a, const clap_event_header_t* b) { return a->time < b->time; });
        ev.list = {&ev, InEvents::size, InEvents::get};
        oev.list = {&oev, OutEvents::try_push};
        for (uint32_t c = 0; c < nin; ++c) in_ptrs[c] = s.in + (std::size_t)c * block;
        for (uint32_t c = 0; c < nout; ++c) out_ptrs[c] = s.out + (std::size_t)c * block;
        clap_audio_buffer_t ain{}, aout{};
        ain.data32 = in_ptrs.data(); ain.channel_count = nin;
        aout.data32 = out_ptrs.data(); aout.channel_count = nout;
        clap_process_t pr{};
        pr.steady_time = (int64_t)steady;
        pr.frames_count = n;
        pr.transport = nullptr;
        pr.audio_inputs = nin ? &ain : nullptr;
        pr.audio_inputs_count = nin ? 1 : 0;
        pr.audio_outputs = &aout;
        pr.audio_outputs_count = 1;
        pr.in_events = &ev.list;
        pr.out_events = &oev.list;
        const clap_process_status r = p->process(p, &pr);
        return r != CLAP_PROCESS_ERROR;
    }
};

}  // namespace

std::vector<PluginDesc> clap_scan(const std::string& path, std::string& error) {
    std::vector<PluginDesc> out;
    auto lib = std::make_unique<Lib>();
    if (!lib->open(path, error)) return out;
    auto* f = (const clap_plugin_factory_t*)lib->entry->get_factory(CLAP_PLUGIN_FACTORY_ID);
    if (!f) { error = "no plugin factory"; return out; }
    for (uint32_t i = 0, n = std::min<uint32_t>(f->get_plugin_count(f), 4096); i < n; ++i) {
        const clap_plugin_descriptor_t* d = f->get_plugin_descriptor(f, i);
        if (d && d->id) out.push_back(describe(d));
    }
    return out;
}

std::unique_ptr<Plugin> clap_load(const std::string& path, const std::string& id, std::string& error) {
    auto lib = std::make_unique<Lib>();
    if (!lib->open(path, error)) return nullptr;
    auto pl = std::make_unique<ClapPlugin>();
    if (!pl->init(std::move(lib), id, error)) return nullptr;
    return pl;
}

}  // namespace dkph
