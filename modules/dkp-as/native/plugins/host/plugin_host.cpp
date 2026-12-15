// plugins/host/plugin_host.cpp — dkpas_plugin_host: one plugin instance per process (DKP-DEV-011-R1, stage D).
//
//   dkpas_plugin_host --scan PATH [--format clap|vst3]
//       one JSON line per plugin in the binary/bundle; exit 0, or 3 when nothing could be loaded
//   dkpas_plugin_host --run --format clap|vst3 --path PATH --id ID --shm FILE --sr N --block N
//       creates FILE (plugin_shm.h), processes chunks on its audio thread, prints {"ready":true,...};
//       stdin: one JSON command per line: info | params | get_param | set_param | get_state | set_state |
//       gui_show | gui_hide | stop ; every reply is one JSON line {"id":..,"ok":true|false,...}
//
// Crash isolation: a plugin that crashes or hangs takes only this process down; the engine outputs silence for
// it and Audio Studio shows a crashed placeholder. Security isolation comes from the process sandbox it runs in
// (inside DKP OS: the module's isolated sandbox, inherited by this child process). Nothing here starts a shell or
// parses more than the flat JSON commands above.
#define DKP_AUDIO_SHM_IMPLEMENTATION
#include "dkpas/audio_shm.h"
#include "host_common.h"

#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <iostream>
#include <thread>

#ifdef _WIN32
#include <timeapi.h>
#endif

namespace dkph {

// ---------------- tiny JSON ----------------
static void skip_ws(const std::string& s, size_t& i) { while (i < s.size() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r' || s[i] == '\n')) ++i; }

static bool parse_string(const std::string& s, size_t& i, std::string& out) {
    if (i >= s.size() || s[i] != '"') return false;
    ++i;
    out.clear();
    while (i < s.size()) {
        char c = s[i++];
        if (c == '"') return true;
        if (c == (char)92) {
            if (i >= s.size()) return false;
            char e = s[i++];
            switch (e) {
                case '"': out += '"'; break;
                case 'n': out += (char)10; break;
                case 't': out += (char)9; break;
                case 'r': out += (char)13; break;
                case '/': out += '/'; break;
                case 'u': {
                    if (i + 4 > s.size()) return false;
                    unsigned v = (unsigned)std::strtoul(s.substr(i, 4).c_str(), nullptr, 16);
                    i += 4;
                    if (v < 0x80) out += (char)v;
                    else if (v < 0x800) { out += (char)(0xC0 | (v >> 6)); out += (char)(0x80 | (v & 0x3F)); }
                    else { out += (char)(0xE0 | (v >> 12)); out += (char)(0x80 | ((v >> 6) & 0x3F)); out += (char)(0x80 | (v & 0x3F)); }
                    break;
                }
                default:
                    if (e == (char)92) out += (char)92; else return false;
            }
        } else {
            out += c;
        }
    }
    return false;
}

bool json_parse_flat(const std::string& s, JsonObj& o) {
    size_t i = 0;
    skip_ws(s, i);
    if (i >= s.size() || s[i] != '{') return false;
    ++i;
    skip_ws(s, i);
    if (i < s.size() && s[i] == '}') return true;
    while (i < s.size()) {
        std::string key;
        skip_ws(s, i);
        if (!parse_string(s, i, key)) return false;
        skip_ws(s, i);
        if (i >= s.size() || s[i] != ':') return false;
        ++i;
        skip_ws(s, i);
        if (i >= s.size()) return false;
        if (s[i] == '"') {
            std::string v;
            if (!parse_string(s, i, v)) return false;
            o.str[key] = v;
        } else if (s.compare(i, 4, "true") == 0) { o.boolean[key] = true; i += 4; }
        else if (s.compare(i, 5, "false") == 0) { o.boolean[key] = false; i += 5; }
        else if (s.compare(i, 4, "null") == 0) { i += 4; }
        else {
            char* end = nullptr;
            double v = std::strtod(s.c_str() + i, &end);
            if (end == s.c_str() + i) return false;
            o.num[key] = v;
            i = (size_t)(end - s.c_str());
        }
        skip_ws(s, i);
        if (i < s.size() && s[i] == ',') { ++i; continue; }
        if (i < s.size() && s[i] == '}') return true;
        return false;
    }
    return false;
}

std::string json_escape(const std::string& s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == 92) { o += (char)92; o += (char)c; }
        else if (c < 0x20) { char b[8]; std::snprintf(b, sizeof(b), "%cu%04x", 92, c); o += b; }
        else o += (char)c;
    }
    return o + "\"";
}

static const char* B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
std::string b64_encode(const std::vector<std::uint8_t>& d) {
    std::string o;
    o.reserve((d.size() + 2) / 3 * 4);
    for (size_t i = 0; i < d.size(); i += 3) {
        std::uint32_t v = (std::uint32_t)d[i] << 16;
        if (i + 1 < d.size()) v |= (std::uint32_t)d[i + 1] << 8;
        if (i + 2 < d.size()) v |= d[i + 2];
        o += B64[(v >> 18) & 63]; o += B64[(v >> 12) & 63];
        o += i + 1 < d.size() ? B64[(v >> 6) & 63] : '=';
        o += i + 2 < d.size() ? B64[v & 63] : '=';
    }
    return o;
}
bool b64_decode(const std::string& s, std::vector<std::uint8_t>& out) {
    int map[256];
    for (int& m : map) m = -1;
    for (int k = 0; k < 64; ++k) map[(unsigned char)B64[k]] = k;
    out.clear();
    std::uint32_t buf = 0;
    int bits = 0;
    for (unsigned char c : s) {
        if (c == '=') break;
        if (map[c] < 0) return false;
        buf = (buf << 6) | (std::uint32_t)map[c];
        bits += 6;
        if (bits >= 8) { bits -= 8; out.push_back((std::uint8_t)((buf >> bits) & 0xFF)); }
    }
    return true;
}

}  // namespace dkph

using namespace dkph;

namespace {

std::mutex g_out_mu;
void reply(const std::string& line) {
    std::lock_guard<std::mutex> lk(g_out_mu);
    std::fwrite(line.data(), 1, line.size(), stdout);
    std::fputc(10, stdout);
    std::fflush(stdout);
}

int do_scan(const std::string& path, const std::string& fmt) {
    std::string err;
    std::vector<PluginDesc> list;
    const bool vst3 = fmt == "vst3" || (fmt.empty() && path.size() > 5 && path.substr(path.size() - 5) == ".vst3");
    list = vst3 ? vst3_scan(path, err) : clap_scan(path, err);
    for (auto& d : list)
        reply("{\"format\":" + json_escape(d.format) + ",\"id\":" + json_escape(d.id) + ",\"name\":" + json_escape(d.name) +
              ",\"vendor\":" + json_escape(d.vendor) + ",\"version\":" + json_escape(d.version) + ",\"category\":" +
              json_escape(d.category) + "}");
    if (list.empty()) {
        reply("{\"error\":" + json_escape(err.empty() ? "no plugins" : err) + "}");
        return 3;
    }
    return 0;
}

struct Shared {
    dkp_audio::Mapping map;
    dkp_plugin::Header* h = nullptr;
};

void audio_thread(Plugin* p, Shared* sh, std::atomic<bool>* run) {
#ifdef _WIN32
    timeBeginPeriod(1);
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);
#endif
    dkp_plugin::Header* h = sh->h;
    std::uint64_t done = 0, steady = 0;
    int idle = 0;
    while (run->load() && !h->stop.load(std::memory_order_acquire)) {
        const std::uint64_t req = h->req_seq.load(std::memory_order_acquire);
        if (req > done) {
            dkp_plugin::Slot& s = h->slot[req & 1];
            if (s.frames > h->block) s.frames = h->block;                // never trust the engine's count
            if (!p->process(s, h->block, steady)) h->process_errors.fetch_add(1, std::memory_order_relaxed);
            steady += s.frames;
            done = req;
            h->done_seq.store(done, std::memory_order_release);
            idle = 0;
        } else if (++idle < 200) {
            std::this_thread::yield();
        } else {
            std::this_thread::sleep_for(std::chrono::microseconds(500));
        }
        h->host_beat.fetch_add(1, std::memory_order_relaxed);
    }
#ifdef _WIN32
    timeEndPeriod(1);
#endif
}

#ifdef _WIN32
HWND g_window = nullptr;
LRESULT CALLBACK wndproc(HWND w, UINT m, WPARAM a, LPARAM b) {
    if (m == WM_CLOSE) { ShowWindow(w, SW_HIDE); return 0; }
    return DefWindowProcW(w, m, a, b);
}
HWND make_window(const std::string& title) {
    static bool reg = false;
    if (!reg) {
        WNDCLASSW wc{};
        wc.lpfnWndProc = wndproc;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = L"DkpPluginEditor";
        wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
        RegisterClassW(&wc);
        reg = true;
    }
    int n = MultiByteToWideChar(CP_UTF8, 0, title.c_str(), -1, nullptr, 0);
    std::wstring wt(n > 0 ? n : 1, L' ');
    if (n > 0) MultiByteToWideChar(CP_UTF8, 0, title.c_str(), -1, &wt[0], n);
    return CreateWindowExW(0, L"DkpPluginEditor", wt.c_str(), WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
                           CW_USEDEFAULT, CW_USEDEFAULT, 640, 480, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
}
#endif

}  // namespace

int main(int argc, char** argv) {
    std::string mode, fmt, path, id, shm;
    double sr = 48000;
    std::uint32_t block = 256;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto val = [&]() -> std::string { return i + 1 < argc ? argv[++i] : std::string(); };
        if (a == "--scan") { mode = "scan"; path = val(); }
        else if (a == "--run") mode = "run";
        else if (a == "--format") fmt = val();
        else if (a == "--path") path = val();
        else if (a == "--id") id = val();
        else if (a == "--shm") shm = val();
        else if (a == "--sr") sr = std::atof(val().c_str());
        else if (a == "--block") block = (std::uint32_t)std::atoi(val().c_str());
        else { std::fprintf(stderr, "bad argument %s\n", a.c_str()); return 2; }
    }
    if (mode == "scan" && !path.empty()) return do_scan(path, fmt);
    if (mode != "run" || path.empty() || id.empty() || shm.empty() || (fmt != "clap" && fmt != "vst3") || sr < 8000 ||
        sr > 384000 || block < 16 || block > dkp_plugin::MAX_BLOCK)
        return 2;
    std::string err;
    std::unique_ptr<Plugin> p = fmt == "clap" ? clap_load(path, id, err) : vst3_load(path, id, err);
    if (!p) { reply("{\"ready\":false,\"error\":" + json_escape(err) + "}"); return 3; }
    if (!p->activate(sr, block)) { reply("{\"ready\":false,\"error\":\"activate failed\"}"); return 3; }
    Shared sh;
    if (!sh.map.create(shm.c_str(), dkp_plugin::file_size())) { reply("{\"ready\":false,\"error\":\"shm\"}"); return 4; }
    auto* h = new (sh.map.data()) dkp_plugin::Header();
    std::memcpy(h->magic, dkp_plugin::MAGIC, 8);
    h->version = dkp_plugin::VERSION;
    h->header_size = (std::uint32_t)sizeof(dkp_plugin::Header);
    h->slot_size = (std::uint32_t)sizeof(dkp_plugin::Slot);
    h->sample_rate = (std::uint32_t)sr;
    h->block = block;
    h->in_channels = p->in_channels();
    h->out_channels = p->out_channels();
    h->latency.store(p->latency());
    h->tail.store(p->tail());
    sh.h = h;
    h->state.store(dkp_plugin::H_READY, std::memory_order_release);
    std::atomic<bool> run{true};
    std::thread audio(audio_thread, p.get(), &sh, &run);
    reply("{\"ready\":true,\"format\":" + json_escape(fmt) + ",\"name\":" + json_escape(p->desc.name) + ",\"vendor\":" +
          json_escape(p->desc.vendor) + ",\"category\":" + json_escape(p->desc.category) + ",\"in\":" +
          std::to_string(p->in_channels()) + ",\"out\":" + std::to_string(p->out_channels()) + ",\"latency\":" +
          std::to_string(p->latency()) + ",\"tail\":" + std::to_string(p->tail()) + "}");

    // stdin reader -> command queue serviced on the main thread (plugin main-thread rules)
    std::mutex qmu;
    std::deque<std::string> cmds;
    std::atomic<bool> eof{false};
    std::thread reader([&] {
        std::string line;
        while (std::getline(std::cin, line)) {
            if (line.size() > (96u << 20)) continue;                     // oversized: ignored
            std::lock_guard<std::mutex> lk(qmu);
            cmds.push_back(line);
        }
        eof = true;
    });
    reader.detach();
    std::uint32_t last_latency = p->latency();
    bool stop = false;
    while (!stop && !eof.load() && !h->stop.load()) {
#ifdef _WIN32
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
#endif
        p->idle();
        const std::uint32_t lat = p->latency();
        if (lat != last_latency) {
            last_latency = lat;
            h->latency.store(lat, std::memory_order_release);
            reply("{\"event\":\"latency\",\"latency\":" + std::to_string(lat) + "}");
        }
        std::string line;
        {
            std::lock_guard<std::mutex> lk(qmu);
            if (!cmds.empty()) { line = cmds.front(); cmds.pop_front(); }
        }
        if (line.empty()) { std::this_thread::sleep_for(std::chrono::milliseconds(5)); continue; }
        JsonObj o;
        if (!json_parse_flat(line, o) || !o.str.count("cmd")) { reply("{\"ok\":false,\"error\":\"bad command\"}"); continue; }
        const std::string cmd = o.str["cmd"];
        const std::string rid = o.num.count("id") ? std::to_string((long long)o.num["id"]) : "null";
        auto ok = [&](const std::string& extra) { reply("{\"id\":" + rid + ",\"ok\":true" + (extra.empty() ? "" : "," + extra) + "}"); };
        auto fail = [&](const std::string& e) { reply("{\"id\":" + rid + ",\"ok\":false,\"error\":" + json_escape(e) + "}"); };
        if (cmd == "stop") { ok(""); stop = true; }
        else if (cmd == "info") {
            ok("\"latency\":" + std::to_string(p->latency()) + ",\"tail\":" + std::to_string(p->tail()) + ",\"in\":" +
               std::to_string(p->in_channels()) + ",\"out\":" + std::to_string(p->out_channels()) + ",\"gui\":" +
               (p->gui_supported() ? "true" : "false"));
        } else if (cmd == "params") {
            std::string arr = "[";
            bool first = true;
            for (auto& pi : p->params()) {
                double v = pi.def;
                p->get_param(pi.id, v);
                char num[160];
                std::snprintf(num, sizeof(num), ",\"min\":%.17g,\"max\":%.17g,\"default\":%.17g,\"value\":%.17g", pi.min,
                              pi.max, pi.def, v);
                arr += std::string(first ? "" : ",") + "{\"id\":" + std::to_string(pi.id) + ",\"name\":" + json_escape(pi.name) +
                       num + ",\"automatable\":" + (pi.automatable ? "true" : "false") + ",\"stepped\":" +
                       (pi.stepped ? "true" : "false") + ",\"hidden\":" + (pi.hidden ? "true" : "false") + "}";
                first = false;
            }
            ok("\"params\":" + arr + "]");
        } else if (cmd == "get_param") {
            double v = 0;
            if (p->get_param((std::uint32_t)o.num["param"], v)) { char b[64]; std::snprintf(b, sizeof(b), "\"value\":%.17g", v); ok(b); }
            else fail("no such parameter");
        } else if (cmd == "set_param") {
            if (!o.num.count("param") || !o.num.count("value") || !std::isfinite(o.num["value"])) fail("param/value");
            else { p->queue_param((std::uint32_t)o.num["param"], o.num["value"]); ok(""); }
        } else if (cmd == "get_state") {
            std::vector<std::uint8_t> st;
            if (p->get_state(st)) ok("\"data\":\"" + b64_encode(st) + "\"");
            else fail("the plugin has no state interface");
        } else if (cmd == "set_state") {
            std::vector<std::uint8_t> st;
            if (!b64_decode(o.str["data"], st)) fail("state is not base64");
            else if (p->set_state(st)) ok("");
            else fail("the plugin refused the state");
        } else if (cmd == "gui_show") {
#ifdef _WIN32
            if (!g_window) g_window = make_window(p->desc.name);
            std::uint32_t w = 640, hh = 480;
            if (!p->gui_show(g_window, w, hh)) fail("the plugin has no editor for this platform");
            else {
                RECT r{0, 0, (LONG)w, (LONG)hh};
                AdjustWindowRect(&r, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, FALSE);
                SetWindowPos(g_window, nullptr, 0, 0, r.right - r.left, r.bottom - r.top, SWP_NOMOVE | SWP_NOZORDER);
                ShowWindow(g_window, SW_SHOW);
                ok("\"width\":" + std::to_string(w) + ",\"height\":" + std::to_string(hh));
            }
#else
            fail("plugin editors are not supported on this platform by DKP Audio Studio yet");
#endif
        } else if (cmd == "gui_hide") {
            p->gui_hide();
#ifdef _WIN32
            if (g_window) ShowWindow(g_window, SW_HIDE);
#endif
            ok("");
        } else {
            fail("unknown command");
        }
    }
    run = false;
    h->state.store(dkp_plugin::H_STOPPED, std::memory_order_release);
    audio.join();
    p->gui_hide();
    p->deactivate();
    p.reset();
    std::fflush(stdout);
    std::_Exit(0);
}
