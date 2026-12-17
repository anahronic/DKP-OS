// plugins/host/vst3_adapter.cpp — VST 3 hosting for dkpas_plugin_host (DKP-DEV-011-R1, stage D), built on the
// hosting helpers of the VST 3 SDK 3.8.1 (MIT): module loading, PlugProvider (component + controller, connected),
// processing setup, main stereo buses, note events, MIDI CC / pitch bend through IMidiMapping, parameter changes
// with sample offsets, component + controller state, latency, tail, editor (HWND on Windows).
#include "host_common.h"

#include "pluginterfaces/base/funknownimpl.h"
#include "pluginterfaces/gui/iplugview.h"
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivstcomponent.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstevents.h"
#include "pluginterfaces/vst/ivstmidicontrollers.h"
#include "pluginterfaces/vst/ivstprocesscontext.h"
#include "public.sdk/source/common/memorystream.h"
#include "public.sdk/source/vst/hosting/eventlist.h"
#include "public.sdk/source/vst/hosting/hostclasses.h"
#include "public.sdk/source/vst/hosting/module.h"
#include "public.sdk/source/vst/hosting/parameterchanges.h"
#include "public.sdk/source/vst/hosting/plugprovider.h"
#include "public.sdk/source/vst/utility/stringconvert.h"

#include <algorithm>
#include <cstring>

using namespace Steinberg;
using namespace Steinberg::Vst;

namespace dkph {
namespace {

HostApplication& host_app() {
    static HostApplication app;
    static bool set = [] { PluginContextFactory::instance().setPluginContext(&app); return true; }();
    (void)set;
    return app;
}

PluginDesc describe(const VST3::Hosting::ClassInfo& ci) {
    PluginDesc d;
    d.format = "vst3";
    d.id = ci.ID().toString();
    d.name = ci.name();
    d.vendor = ci.vendor();
    d.version = ci.version();
    d.category = ci.subCategoriesString().find("Instrument") != std::string::npos ? "instrument" : "effect";
    return d;
}

// The controller reports edits (GUI knobs) here; they are forwarded to the processor in the next block.
class ComponentHandler : public U::ImplementsNonDestroyable<U::Directly<IComponentHandler>> {
public:
    Plugin* owner = nullptr;
    std::atomic<bool> latency_changed{false};
    tresult PLUGIN_API beginEdit(ParamID) override { return kResultOk; }
    tresult PLUGIN_API performEdit(ParamID id, ParamValue v) override { if (owner) owner->queue_param(id, v); return kResultOk; }
    tresult PLUGIN_API endEdit(ParamID) override { return kResultOk; }
    tresult PLUGIN_API restartComponent(int32 flags) override {
        if (flags & kLatencyChanged) latency_changed = true;
        return kResultOk;
    }
};

class PlugFrame : public U::ImplementsNonDestroyable<U::Directly<IPlugFrame>> {
public:
    tresult PLUGIN_API resizeView(IPlugView* view, ViewRect* r) override {
        if (!view || !r) return kInvalidArgument;
        view->onSize(r);
        return kResultTrue;
    }
};

class Vst3Plugin : public Plugin {
public:
    VST3::Hosting::Module::Ptr module;
    IPtr<PlugProvider> provider;
    IPtr<IComponent> component;
    IPtr<IEditController> controller;
    FUnknownPtr<IAudioProcessor> processor;
    FUnknownPtr<IMidiMapping> midi_map;
    IPtr<IPlugView> view;
    ComponentHandler handler;
    PlugFrame frame;
    std::uint32_t nin = 0, nout = 2;
    bool active = false, processing = false;
    std::uint32_t block = 256;
    ParameterChanges changes{256};
    EventList events{dkp_plugin::MAX_EVENTS};
    std::vector<float*> ins, outs;

    ~Vst3Plugin() override {
        if (view) { view->removed(); view = nullptr; }
        deactivate();
        if (controller) controller->setComponentHandler(nullptr);
        processor = nullptr;
        midi_map = nullptr;
        component = nullptr;
        controller = nullptr;
        provider = nullptr;
    }

    static std::uint32_t bus_channels(IComponent* c, BusDirection dir) {
        if (c->getBusCount(kAudio, dir) <= 0) return 0;
        BusInfo info{};
        if (c->getBusInfo(kAudio, dir, 0, info) != kResultOk) return 0;
        return (std::uint32_t)std::min<int32>(info.channelCount, (int32)dkp_plugin::MAX_CH);
    }

    bool init(VST3::Hosting::Module::Ptr m, const std::string& id, std::string& err) {
        module = std::move(m);
        host_app();
        const auto& factory = module->getFactory();
        for (auto& ci : factory.classInfos()) {
            if (ci.category() != kVstAudioEffectClass || ci.ID().toString() != id) continue;
            desc = describe(ci);
            provider = owned(new PlugProvider(factory, ci, true));
            if (!provider->initialize()) { err = "the plugin could not be initialized"; return false; }
            component = provider->getComponentPtr();
            controller = provider->getControllerPtr();
            break;
        }
        if (!component) { err = "plugin id not found in the module"; return false; }
        processor = FUnknownPtr<IAudioProcessor>(component);
        if (!processor) { err = "the component has no audio processor"; return false; }
        if (controller) {
            handler.owner = this;
            controller->setComponentHandler(&handler);
            midi_map = FUnknownPtr<IMidiMapping>(controller);
        }
        nin = bus_channels(component, kInput);
        nout = bus_channels(component, kOutput);
        if (nout == 0) { err = "the plugin has no audio output"; return false; }
        return true;
    }

    bool activate(double sr, std::uint32_t blk) override {
        block = blk;
        ProcessSetup setup{kRealtime, kSample32, (int32)blk, sr};
        if (processor->setupProcessing(setup) != kResultOk) return false;
        SpeakerArrangement in_arr = nin == 1 ? SpeakerArr::kMono : SpeakerArr::kStereo;
        SpeakerArrangement out_arr = nout == 1 ? SpeakerArr::kMono : SpeakerArr::kStereo;
        if (nin <= 2 && nout <= 2) processor->setBusArrangements(nin ? &in_arr : nullptr, nin ? 1 : 0, &out_arr, 1);
        if (nin) component->activateBus(kAudio, kInput, 0, true);
        component->activateBus(kAudio, kOutput, 0, true);
        if (component->getBusCount(kEvent, kInput) > 0) component->activateBus(kEvent, kInput, 0, true);
        if (component->setActive(true) != kResultOk) return false;
        active = true;
        ins.assign(std::max<std::uint32_t>(nin, 1), nullptr);
        outs.assign(std::max<std::uint32_t>(nout, 1), nullptr);
        return true;
    }
    void deactivate() override {
        if (processing) { processor->setProcessing(false); processing = false; }
        if (active) { component->setActive(false); active = false; }
    }
    std::uint32_t in_channels() const override { return nin; }
    std::uint32_t out_channels() const override { return nout; }
    std::uint32_t latency() override { return processor ? processor->getLatencySamples() : 0; }
    std::uint32_t tail() override { return processor ? processor->getTailSamples() : 0; }
    std::vector<ParamInfo> params() override {
        std::vector<ParamInfo> out;
        if (!controller) return out;
        for (int32 i = 0, n = std::min<int32>(controller->getParameterCount(), 8192); i < n; ++i) {
            ParameterInfo info{};
            if (controller->getParameterInfo(i, info) != kResultOk) continue;
            ParamInfo p;
            p.id = info.id;
            p.name = VST3::StringConvert::convert(info.title);
            p.min = 0.0; p.max = 1.0; p.def = info.defaultNormalizedValue;
            p.automatable = (info.flags & ParameterInfo::kCanAutomate) != 0;
            p.stepped = info.stepCount > 0;
            p.hidden = (info.flags & ParameterInfo::kIsHidden) != 0;
            p.readonly = (info.flags & ParameterInfo::kIsReadOnly) != 0;
            out.push_back(p);
        }
        return out;
    }
    bool get_param(std::uint32_t id, double& v) override {
        if (!controller) return false;
        v = controller->getParamNormalized(id);
        return true;
    }
    // state = u32 size + component state + controller state
    bool get_state(std::vector<std::uint8_t>& out) override {
        MemoryStream cs, es;
        if (component->getState(&cs) != kResultOk) return false;
        if (controller) controller->getState(&es);
        const std::uint32_t n = (std::uint32_t)cs.getSize();
        out.resize(4);
        std::memcpy(out.data(), &n, 4);
        out.insert(out.end(), cs.getData(), cs.getData() + cs.getSize());
        out.insert(out.end(), es.getData(), es.getData() + es.getSize());
        return true;
    }
    bool set_state(const std::vector<std::uint8_t>& in) override {
        if (in.size() < 4) return false;
        std::uint32_t n = 0;
        std::memcpy(&n, in.data(), 4);
        if (n > in.size() - 4) return false;
        MemoryStream cs((void*)(in.data() + 4), n);
        if (component->setState(&cs) != kResultOk) return false;
        if (controller) {
            MemoryStream cs2((void*)(in.data() + 4), n);
            controller->setComponentState(&cs2);
            if (in.size() > 4 + n) {
                MemoryStream es((void*)(in.data() + 4 + n), (TSize)(in.size() - 4 - n));
                controller->setState(&es);
            }
        }
        return true;
    }
    bool gui_supported() override {
#ifdef _WIN32
        if (!controller) return false;
        if (!view) view = owned(controller->createView(ViewType::kEditor));
        return view && view->isPlatformTypeSupported(kPlatformTypeHWND) == kResultTrue;
#else
        return false;      // X11 editors need the host run loop (IRunLoop); not provided by this host yet
#endif
    }
    bool gui_show(void* parent, std::uint32_t& w, std::uint32_t& h) override {
#ifdef _WIN32
        if (!gui_supported()) return false;
        view->setFrame(&frame);
        if (view->attached(parent, kPlatformTypeHWND) != kResultOk) return false;
        ViewRect r{};
        if (view->getSize(&r) == kResultOk) { w = (std::uint32_t)r.getWidth(); h = (std::uint32_t)r.getHeight(); }
        return true;
#else
        (void)parent; (void)w; (void)h;
        return false;
#endif
    }
    void gui_hide() override {
        if (view) { view->removed(); view = nullptr; }
    }

    bool process(dkp_plugin::Slot& s, std::uint32_t blk, std::uint64_t) override {
        if (!processing) {
            processor->setProcessing(true);
            processing = true;
        }
        const int32 n = (int32)std::min(s.frames, blk);
        changes.clearQueue();
        events.clear();
        std::vector<std::pair<std::uint32_t, double>> q;
        if (q_mu.try_lock()) { q.swap(queued); q_mu.unlock(); }
        int32 idx = 0, pidx = 0;
        for (auto& [id, v] : q) {
            if (auto* pq = changes.addParameterData(id, idx)) pq->addPoint(0, v, pidx);
        }
        for (std::uint32_t i = 0; i < std::min<std::uint32_t>(s.n_changes, dkp_plugin::MAX_PCHANGES); ++i) {
            const auto& c = s.changes[i];
            if (auto* pq = changes.addParameterData(c.param_id, idx))
                pq->addPoint((int32)std::min<std::uint32_t>(c.offset, n ? n - 1 : 0), c.value, pidx);
        }
        for (std::uint32_t i = 0; i < std::min<std::uint32_t>(s.n_events, dkp_plugin::MAX_EVENTS); ++i) {
            const auto& m = s.events[i];
            const int32 off = (int32)std::min<std::uint32_t>(m.offset, n ? n - 1 : 0);
            const std::uint8_t st = m.status & 0xF0;
            const int16 ch = (int16)(m.status & 0x0F);
            if (st == 0x90 || st == 0x80) {
                Event e{};
                e.busIndex = 0; e.sampleOffset = off; e.ppqPosition = 0; e.flags = Event::kIsLive;
                if (st == 0x90 && m.data2 > 0) {
                    e.type = Event::kNoteOnEvent;
                    e.noteOn = {ch, (int16)m.data1, 0.f, m.data2 / 127.f, 0, -1};
                } else {
                    e.type = Event::kNoteOffEvent;
                    e.noteOff = {ch, (int16)m.data1, m.data2 / 127.f, -1, 0.f};
                }
                events.addEvent(e);
            } else if ((st == 0xB0 || st == 0xE0 || st == 0xD0) && midi_map) {
                // MIDI CC / pitch bend / channel pressure arrive as parameter changes of the mapped parameter
                CtrlNumber cc = st == 0xB0 ? (CtrlNumber)m.data1 : st == 0xE0 ? (CtrlNumber)ControllerNumbers::kPitchBend
                                                                               : (CtrlNumber)ControllerNumbers::kAfterTouch;
                ParamID pid = 0;
                if (midi_map->getMidiControllerAssignment(0, ch, cc, pid) == kResultTrue) {
                    const double v = st == 0xE0 ? (((int)m.data2 << 7) | m.data1) / 16383.0
                                                : (st == 0xB0 ? m.data2 : m.data1) / 127.0;
                    if (auto* pq = changes.addParameterData(pid, idx)) pq->addPoint(off, v, pidx);
                }
            }
        }
        for (std::uint32_t c = 0; c < nin; ++c) ins[c] = s.in + (std::size_t)c * blk;
        for (std::uint32_t c = 0; c < nout; ++c) outs[c] = s.out + (std::size_t)c * blk;
        AudioBusBuffers ib{}, ob{};
        ib.numChannels = (int32)nin; ib.channelBuffers32 = ins.data();
        ob.numChannels = (int32)nout; ob.channelBuffers32 = outs.data();
        ProcessData d{};
        d.processMode = kRealtime;
        d.symbolicSampleSize = kSample32;
        d.numSamples = n;
        d.numInputs = nin ? 1 : 0;
        d.numOutputs = 1;
        d.inputs = nin ? &ib : nullptr;
        d.outputs = &ob;
        d.inputParameterChanges = &changes;
        d.inputEvents = &events;
        return processor->process(d) == kResultOk;
    }
};

}  // namespace

std::vector<PluginDesc> vst3_scan(const std::string& path, std::string& error) {
    std::vector<PluginDesc> out;
    host_app();
    auto m = VST3::Hosting::Module::create(path, error);
    if (!m) return out;
    for (auto& ci : m->getFactory().classInfos())
        if (ci.category() == kVstAudioEffectClass) out.push_back(describe(ci));
    return out;
}

std::unique_ptr<Plugin> vst3_load(const std::string& path, const std::string& id, std::string& error) {
    host_app();
    auto m = VST3::Hosting::Module::create(path, error);
    if (!m) return nullptr;
    auto p = std::make_unique<Vst3Plugin>();
    if (!p->init(std::move(m), id, error)) return nullptr;
    return p;
}

}  // namespace dkph
