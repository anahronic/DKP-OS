// SPDX-FileCopyrightText: 2026 DKP OS contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// plugins/testplug/dkpas_testplug_vst3.cpp — deterministic VST 3 test plugins of DKP Audio Studio
// (DKP-DEV-011-R1, stage D): the VST 3 counterparts of dkpas_testplug.clap, built locally on the VST 3 SDK (MIT),
// so that VST 3 hosting is tested on every platform and in CI without third-party plugins.
//   DKP Test Gain VST3  — stereo gain, parameter 1 "Gain": normalised 0..1 = linear 0..4 (default 0.25 = x1), each
//                         change applied at its sample; state = the parameter. Parameter 99 "Fault" (hidden, test
//                         only): 0.5 = crash (abort) on the next block, 1.0 = hang.
//   DKP Test Delay VST3 — stereo delay of exactly 100 frames, reported as latency (PDC)
//   DKP Test Sine VST3  — instrument: one sine voice per note (equal temperament, A4 = 440 Hz), amplitude = velocity
#include "public.sdk/source/main/pluginfactory.h"
#include "public.sdk/source/vst/vstsinglecomponenteffect.h"
#include "base/source/fstreamer.h"
#include "pluginterfaces/base/ibstream.h"
#include "pluginterfaces/vst/ivstevents.h"
#include "pluginterfaces/vst/ivstparameterchanges.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <iterator>
#include <thread>
#include <vector>

using namespace Steinberg;
using namespace Steinberg::Vst;

namespace {

enum Kind { GAIN, DELAY, SINE };
constexpr ParamID kGain = 1, kFault = 99;
constexpr int DELAY_FRAMES = 100;

// class ids (fixed: projects store them)
const FUID kGainUID(0x444B5054, 0x47414E31, 0x56535433, 0x00000001);
const FUID kDelayUID(0x444B5054, 0x444C5931, 0x56535433, 0x00000002);
const FUID kSineUID(0x444B5054, 0x53494E31, 0x56535433, 0x00000003);

class TestPlugin : public SingleComponentEffect {
public:
    explicit TestPlugin(Kind k) : kind(k) {}

    tresult PLUGIN_API initialize(FUnknown* context) override {
        const tresult r = SingleComponentEffect::initialize(context);
        if (r != kResultOk) return r;
        if (kind == SINE) addEventInput(STR16("Notes"), 16);
        else addAudioInput(STR16("Input"), SpeakerArr::kStereo);
        addAudioOutput(STR16("Output"), SpeakerArr::kStereo);
        if (kind == GAIN) {
            parameters.addParameter(STR16("Gain"), STR16("x"), 0, 0.25, ParameterInfo::kCanAutomate, kGain);
            parameters.addParameter(STR16("Fault"), nullptr, 2, 0.0, ParameterInfo::kIsHidden, kFault);
        }
        return kResultOk;
    }

    tresult PLUGIN_API setBusArrangements(SpeakerArrangement* in, int32 nin, SpeakerArrangement* out,
                                          int32 nout) override {
        // stereo only (the host asks for stereo)
        if (nout != 1 || out[0] != SpeakerArr::kStereo) return kResultFalse;
        if (kind != SINE && (nin != 1 || in[0] != SpeakerArr::kStereo)) return kResultFalse;
        return SingleComponentEffect::setBusArrangements(in, nin, out, nout);
    }

    tresult PLUGIN_API setupProcessing(ProcessSetup& setup) override {
        sr = setup.sampleRate;
        return SingleComponentEffect::setupProcessing(setup);
    }

    tresult PLUGIN_API setActive(TBool state) override {
        if (state) {
            for (auto& r : ring) std::fill(std::begin(r), std::end(r), 0.0f);
            wp = 0;
            for (auto& v : voices) v.on = false;
        }
        return SingleComponentEffect::setActive(state);
    }

    uint32 PLUGIN_API getLatencySamples() override { return kind == DELAY ? DELAY_FRAMES : 0; }
    tresult PLUGIN_API canProcessSampleSize(int32 size) override {
        return size == kSample32 ? kResultTrue : kResultFalse;
    }

    tresult PLUGIN_API process(ProcessData& d) override {
        // parameter changes: (offset, id, value), applied in sample order
        changes.clear();
        if (IParameterChanges* pc = d.inputParameterChanges) {
            for (int32 i = 0, n = pc->getParameterCount(); i < n; ++i) {
                IParamValueQueue* q = pc->getParameterData(i);
                if (!q) continue;
                for (int32 k = 0, m = q->getPointCount(); k < m; ++k) {
                    int32 off = 0;
                    ParamValue v = 0;
                    if (q->getPoint(k, off, v) == kResultOk) changes.push_back({off, q->getParameterId(), v});
                }
            }
            std::stable_sort(changes.begin(), changes.end(), [](const Change& a, const Change& b) {
                return a.offset < b.offset;
            });
        }
        for (const Change& c : changes)
            if (c.id == kFault) fault = c.value;
        if (fault >= 0.25 && fault < 0.75) std::abort();                                        // test: crash
        if (fault >= 0.75) for (;;) std::this_thread::sleep_for(std::chrono::seconds(1));        // test: hang
        if (d.numOutputs < 1 || d.outputs[0].numChannels < 2) return kResultOk;
        float** out = d.outputs[0].channelBuffers32;
        float** in = (d.numInputs > 0 && d.inputs[0].numChannels >= 2) ? d.inputs[0].channelBuffers32 : nullptr;
        IEventList* events = d.inputEvents;
        const int32 ne = events ? events->getEventCount() : 0;
        int32 ev = 0;
        std::size_t ci = 0;
        for (int32 i = 0; i < d.numSamples; ++i) {
            while (ci < changes.size() && changes[ci].offset <= i) {
                if (changes[ci].id == kGain) gain = changes[ci].value * 4.0;
                ++ci;
            }
            while (ev < ne) {
                Event e{};
                if (events->getEvent(ev, e) != kResultOk) { ++ev; continue; }
                if (e.sampleOffset > i) break;
                note(e);
                ++ev;
            }
            for (int c = 0; c < 2; ++c) {
                const float x = in ? in[c][i] : 0.0f;
                if (kind == GAIN) out[c][i] = (float)(x * gain);
                else if (kind == DELAY) {
                    out[c][i] = ring[c][wp];
                    ring[c][wp] = x;
                }
            }
            if (kind == DELAY) wp = (wp + 1) % DELAY_FRAMES;
            if (kind == SINE) {
                double acc = 0;
                for (auto& v : voices) {
                    if (!v.on) continue;
                    acc += v.amp * std::sin(v.phase);
                    v.phase += 2.0 * 3.14159265358979323846 * 440.0 * std::pow(2.0, (v.key - 69) / 12.0) / sr;
                    if (v.phase > 6.283185307179586) v.phase -= 6.283185307179586;
                }
                out[0][i] = out[1][i] = (float)acc;
            }
        }
        // the edit controller shows the value the audio used last
        if (kind == GAIN)
            if (Parameter* p = parameters.getParameter(kGain)) p->setNormalized(gain / 4.0);
        return kResultOk;
    }

    tresult PLUGIN_API setState(IBStream* state) override {
        if (!state) return kResultFalse;
        IBStreamer s(state, kLittleEndian);
        int32 version = 0;
        double g = 1.0;
        if (!s.readInt32(version) || version != 1 || !s.readDouble(g) || !(g >= 0.0 && g <= 4.0))
            return kResultFalse;
        gain = g;
        if (Parameter* p = parameters.getParameter(kGain)) p->setNormalized(g / 4.0);
        return kResultOk;
    }
    tresult PLUGIN_API getState(IBStream* state) override {
        if (!state) return kResultFalse;
        IBStreamer s(state, kLittleEndian);
        return s.writeInt32(1) && s.writeDouble(gain) ? kResultOk : kResultFalse;
    }
    tresult PLUGIN_API setParamNormalized(ParamID id, ParamValue v) override {
        if (id == kGain) gain = v * 4.0;
        if (id == kFault) fault = v;
        return SingleComponentEffect::setParamNormalized(id, v);
    }

    static FUnknown* gain_instance(void*) { return (IAudioProcessor*)new TestPlugin(GAIN); }
    static FUnknown* delay_instance(void*) { return (IAudioProcessor*)new TestPlugin(DELAY); }
    static FUnknown* sine_instance(void*) { return (IAudioProcessor*)new TestPlugin(SINE); }

private:
    struct Change { int32 offset; ParamID id; ParamValue value; };
    struct Voice { bool on = false; int key = 0; double phase = 0, amp = 0; };

    void note(const Event& e) {
        if (kind != SINE) return;
        if (e.type == Event::kNoteOnEvent && e.noteOn.velocity > 0.f) {
            for (auto& v : voices)
                if (!v.on) { v.on = true; v.key = e.noteOn.pitch; v.phase = 0; v.amp = e.noteOn.velocity; break; }
        } else if (e.type == Event::kNoteOffEvent || e.type == Event::kNoteOnEvent) {
            const int key = e.type == Event::kNoteOffEvent ? e.noteOff.pitch : e.noteOn.pitch;
            for (auto& v : voices) if (v.on && v.key == key) v.on = false;
        }
    }

    Kind kind;
    double sr = 48000.0;
    double gain = 1.0;
    double fault = 0.0;
    float ring[2][DELAY_FRAMES] = {};
    int wp = 0;
    Voice voices[16];
    std::vector<Change> changes;
};

}  // namespace

BEGIN_FACTORY_DEF("DKP OS", "", "")
    DEF_CLASS2(INLINE_UID_FROM_FUID(kGainUID), PClassInfo::kManyInstances, kVstAudioEffectClass, "DKP Test Gain VST3",
               Vst::kSimpleModeSupported, "Fx", "1.0.0", kVstVersionString, TestPlugin::gain_instance)
    DEF_CLASS2(INLINE_UID_FROM_FUID(kDelayUID), PClassInfo::kManyInstances, kVstAudioEffectClass,
               "DKP Test Delay VST3", Vst::kSimpleModeSupported, "Fx|Delay", "1.0.0", kVstVersionString,
               TestPlugin::delay_instance)
    DEF_CLASS2(INLINE_UID_FROM_FUID(kSineUID), PClassInfo::kManyInstances, kVstAudioEffectClass, "DKP Test Sine VST3",
               Vst::kSimpleModeSupported, "Instrument|Synth", "1.0.0", kVstVersionString, TestPlugin::sine_instance)
END_FACTORY
