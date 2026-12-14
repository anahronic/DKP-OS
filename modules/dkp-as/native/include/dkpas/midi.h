// dkpas/midi.h — MIDI event + scheduler (sample-accurate)
#pragma once
#include <cstdint>
#include <vector>
#include <algorithm>

namespace dkpas {

enum class MidiKind { NoteOn, NoteOff, CC, PitchBend, Sustain, AllNotesOff };

struct MidiEvent {
    std::uint32_t sample = 0;     // absolute sample position
    MidiKind kind = MidiKind::NoteOn;
    std::uint8_t channel = 0;
    std::uint8_t data1 = 0;       // note / cc
    std::uint8_t data2 = 0;       // velocity / value
};

struct ScheduledMidi {
    std::uint32_t sample = 0;
    MidiEvent ev;
};

// A sorted schedule of MIDI events. The engine pulls events for [start, end).
struct MidiSchedule {
    std::vector<ScheduledMidi> events;
    void sort() {
        std::sort(events.begin(), events.end(),
                  [](const ScheduledMidi& a, const ScheduledMidi& b) { return a.sample < b.sample; });
    }
    void add(std::uint32_t sample, MidiEvent ev) {
        events.push_back({sample, ev});
    }
    std::size_t count_in_range(std::uint32_t start, std::uint32_t end,
                               std::vector<ScheduledMidi>& out) const {
        out.clear();
        for (const auto& e : events) {
            if (e.sample >= end) break;
            if (e.sample >= start) out.push_back(e);
        }
        return out.size();
    }
};

} // namespace dkpas
