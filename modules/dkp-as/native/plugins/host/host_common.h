// plugins/host/host_common.h — shared pieces of dkpas_plugin_host: minimal JSON, base64, the plugin interface
// implemented by the CLAP and VST3 adapters, and the shared-memory audio loop.
#pragma once
#include "dkpas/plugin_shm.h"
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace dkph {

// ---------- tiny JSON (flat objects of strings / numbers / booleans; enough for the control protocol) ----------
struct JsonObj {
    std::map<std::string, std::string> str;
    std::map<std::string, double> num;
    std::map<std::string, bool> boolean;
    bool has(const std::string& k) const { return str.count(k) || num.count(k) || boolean.count(k); }
};
bool json_parse_flat(const std::string& line, JsonObj& out);
std::string json_escape(const std::string& s);

std::string b64_encode(const std::vector<std::uint8_t>& data);
bool b64_decode(const std::string& s, std::vector<std::uint8_t>& out);

struct ParamInfo {
    std::uint32_t id = 0;
    std::string name, module;
    double min = 0, max = 1, def = 0;
    bool automatable = true, stepped = false, hidden = false, readonly = false;
};

struct PluginDesc {
    std::string format, id, name, vendor, version, category;   // category: "instrument" | "effect"
};

// One loaded plugin instance. Main-thread methods are called from the main thread only; process() from the
// audio thread only (CLAP/VST3 thread rules).
struct Plugin {
    virtual ~Plugin() = default;
    virtual bool activate(double sr, std::uint32_t block) = 0;
    virtual void deactivate() = 0;
    virtual std::uint32_t in_channels() const = 0;
    virtual std::uint32_t out_channels() const = 0;
    virtual std::uint32_t latency() = 0;
    virtual std::uint32_t tail() = 0;
    virtual std::vector<ParamInfo> params() = 0;
    virtual bool get_param(std::uint32_t id, double& v) = 0;
    virtual bool get_state(std::vector<std::uint8_t>& out) = 0;
    virtual bool set_state(const std::vector<std::uint8_t>& in) = 0;
    virtual bool gui_supported() = 0;
    virtual bool gui_show(void* parent_window, std::uint32_t& w, std::uint32_t& h) = 0;
    virtual void gui_hide() = 0;
    virtual void idle() {}                     // main-thread housekeeping (callbacks requested by the plugin)
    // audio thread: process one chunk of the shared slot; returns false on a plugin error
    virtual bool process(dkp_plugin::Slot& slot, std::uint32_t block, std::uint64_t steady_time) = 0;
    // a parameter set from the main thread, applied in the next process() call
    void queue_param(std::uint32_t id, double v) {
        std::lock_guard<std::mutex> lk(q_mu);
        queued.emplace_back(id, v);
    }
    std::mutex q_mu;
    std::vector<std::pair<std::uint32_t, double>> queued;
    PluginDesc desc;
};

std::vector<PluginDesc> clap_scan(const std::string& path, std::string& error);
std::unique_ptr<Plugin> clap_load(const std::string& path, const std::string& id, std::string& error);
std::vector<PluginDesc> vst3_scan(const std::string& path, std::string& error);
std::unique_ptr<Plugin> vst3_load(const std::string& path, const std::string& id, std::string& error);

}  // namespace dkph
