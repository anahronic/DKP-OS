// native/plugins/vst3/dkpas_gain.cpp — real minimal headless VST3 gain plugin.
// SingleComponentEffect base (processor + controller in one, no VSTGUI).
// MIT-licensed VST3 SDK. Proves real VST3 hosting (PLG-REAL-01).
#include "public.sdk/source/vst/vstsinglecomponenteffect.h"
#include "public.sdk/source/main/pluginfactory.h"
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstparameterchanges.h"
#include "pluginterfaces/base/futils.h"
#include "pluginterfaces/base/ustring.h"
#include "pluginterfaces/base/ibstream.h"
#include "base/source/fstring.h"
#include <cmath>
#include <cstring>

using namespace Steinberg;
using namespace Steinberg::Vst;

#define DKPAS_GAIN_VERSION "0.3.0"
static const FUID kDkpasGainFUID(0xA1B2C3D4, 0xE5F60718, 0x9AAB3CCE, 0x0D1E2F30);
static const ParamID kGainParamId = 100;

//------------------------------------------------------------------------
class DkpasGain : public SingleComponentEffect {
public:
    DkpasGain() = default;
    ~DkpasGain() = default;

    tresult PLUGIN_API initialize(FUnknown* context) override {
        tresult r = SingleComponentEffect::initialize(context);
        if (r != kResultOk) return r;
        addAudioInput(USTRING("Audio Input"), SpeakerArr::kStereo);
        addAudioOutput(USTRING("Audio Output"), SpeakerArr::kStereo);
        auto* p = new RangeParameter(USTRING("Gain"), kGainParamId,
                                     USTRING("dB"), 0.f, 1.f, 1.f, 0,
                                     ParameterInfo::kCanAutomate);
        parameters.addParameter(p);
        return kResultOk;
    }

    tresult PLUGIN_API setActive(TBool state) override {
        if (state) updateGain();
        return SingleComponentEffect::setActive(state);
    }

    tresult PLUGIN_API process(ProcessData& data) override {
        if (data.inputParameterChanges) {
            int32 pc = data.inputParameterChanges->getParameterCount();
            for (int32 i = 0; i < pc; ++i) {
                IParamValueQueue* q = data.inputParameterChanges->getParameterData(i);
                if (q && q->getParameterId() == kGainParamId) {
                    int32 pts = q->getPointCount();
                    int32 of; ParamValue v;
                    if (pts > 0 && q->getPoint(pts - 1, of, v) == kResultOk) {
                        setParamNormalized(kGainParamId, v);
                    }
                }
            }
        }
        if (data.numOutputs < 1) return kResultOk;
        int32 ch = data.outputs[0].numChannels;
        int32 n = data.numSamples;
        for (int32 c = 0; c < ch; ++c) {
            float* out = data.outputs[0].channelBuffers32[c];
            if (data.numInputs > 0 && data.inputs[0].numChannels > c &&
                data.inputs[0].channelBuffers32[c]) {
                const float* in = data.inputs[0].channelBuffers32[c];
                for (int32 i = 0; i < n; ++i) out[i] = in[i] * gainLinear_;
            } else {
                for (int32 i = 0; i < n; ++i) out[i] *= gainLinear_;
            }
        }
        return kResultOk;
    }
    tresult PLUGIN_API canProcessSampleSize(int32) override { return kResultTrue; }

    tresult PLUGIN_API setParamNormalized(ParamID tag, ParamValue value) override {
        if (tag == kGainParamId) { gainNorm_ = (float)value; updateGain(); }
        return SingleComponentEffect::setParamNormalized(tag, value);
    }

    tresult PLUGIN_API setState(IBStream* state) override {
        if (!state) return kResultFalse;
        float v = 1.f; int32 read = 0;
        state->read(&v, sizeof(float), &read);
        gainNorm_ = v; updateGain();
        return kResultOk;
    }
    tresult PLUGIN_API getState(IBStream* state) override {
        if (!state) return kResultFalse;
        state->write(&gainNorm_, sizeof(float));
        return kResultOk;
    }

    static FUnknown* createInstance(void*) {
        return (FUnknown*)(IAudioProcessor*)(new DkpasGain());
    }

private:
    void updateGain() { gainLinear_ = gainNorm_; }  // normalized == linear gain
    float gainNorm_ = 1.f;
    float gainLinear_ = 1.f;
};

//------------------------------------------------------------------------
BEGIN_FACTORY_DEF("DKP-AS", "https://dkp-as.local", "dkp-as@local")
    DEF_CLASS2(INLINE_UID_FROM_FUID(kDkpasGainFUID),
               PClassInfo::kManyInstances,
               kVstAudioEffectClass,
               "DkpasGain VST3",
               0,
               "Fx",
               DKPAS_GAIN_VERSION,
               kVstVersionString,
               DkpasGain::createInstance)
END_FACTORY
