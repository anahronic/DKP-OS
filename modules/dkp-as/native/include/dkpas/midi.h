// dkpas/midi.h — MIDI event types shared by the graph, the instruments and the live input queue.
// DKP-DEV-011-R1: 64-bit sample positions (no wrap after 24.8 h at 48 kHz), full channel-voice set.
#pragma once
#include <algorithm>
#include <cstdint>
#include <vector>

namespace dkpas {

// Values 0..2 are the C ABI kinds (0 NoteOff, 1 NoteOn, 2 CC); the rest follow in the same numbering.
enum class MidiKind : std::uint8_t {
    NoteOff = 0, NoteOn = 1, CC = 2, PitchBend = 3, ProgramChange = 4, ChannelPressure = 5, PolyPressure = 6,
    AllNotesOff = 7, Sustain = 8
};
constexpr std::uint8_t MIDI_KIND_MAX = 6;   // highest kind accepted from callers (AllNotesOff is internal)

struct MidiEvent {
    std::int64_t sample = 0;      // absolute sample position (schedules) or offset (block delivery)
    MidiKind kind = MidiKind::NoteOn;
    std::uint8_t channel = 0;
    std::uint8_t data1 = 0;       // note / cc / program / pressure / bend LSB
    std::uint8_t data2 = 0;       // velocity / value / bend MSB
};

struct ScheduledMidi {
    std::int64_t sample = 0;
    MidiEvent ev;
};

struct MidiSchedule {
    std::vector<ScheduledMidi> events;
    void sort() {
        std::stable_sort(events.begin(), events.end(),
                         [](const ScheduledMidi& a, const ScheduledMidi& b) { return a.sample < b.sample; });
    }
    void add(std::int64_t sample, MidiEvent ev) { events.push_back({sample, ev}); }
};

} // namespace dkpas
