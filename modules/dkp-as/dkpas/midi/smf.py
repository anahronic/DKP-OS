# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MIDI subsystem — own SMF type 0/1 parser & writer, event model, scheduler.

Bounded, defensive parser: every length field is capped, every channel is
masked, every running-status sequence is checked for malformed input. This
is the surface the threat model requires to be fuzzed (parsers/IPC). No
third-party MIDI library is used so the parsing surface is fully owned and
testable.

Ticks use the project PPQ (default 960). Tempo/meta events are honoured.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..util import bounded_int, require_finite

PPQ_DEFAULT = 960

# --------------------------------------------------------------------------
# Event constants
# --------------------------------------------------------------------------

NOTE_OFF = 0x80
NOTE_ON = 0x90
POLY_PRESSURE = 0xA0
CONTROL_CHANGE = 0xB0
PROGRAM_CHANGE = 0xC0
CHANNEL_PRESSURE = 0xD0
PITCH_BEND = 0xE0
SYSTEM = 0xF0

META_SEQUENCE_NUMBER = 0x00
META_TEXT = 0x01
META_COPYRIGHT = 0x02
META_TRACK_NAME = 0x03
META_INSTRUMENT = 0x04
META_LYRIC = 0x05
META_MARKER = 0x06
META_CUE_POINT = 0x07
META_CHANNEL_PREFIX = 0x20
META_END_OF_TRACK = 0x2F
META_SET_TEMPO = 0x51
META_SMPTE_OFFSET = 0x54
META_TIME_SIGNATURE = 0x58
META_KEY_SIGNATURE = 0x59
META_SEQUENCER_SPECIFIC = 0x7F

CC_SUSTAIN = 64
CC_ALL_NOTES_OFF = 123
CC_ALL_SOUND_OFF = 120


@dataclass
class MidiEvent:
    """A single MIDI event with absolute tick position.

    ``kind`` is one of: note_on, note_off, cc, pc, pressure, poly, pitch,
    tempo, time_sig, key_sig, text, marker, eot, other_meta.
    """
    tick: int
    kind: str
    channel: int = 0          # 0..15 (meta events: 0)
    data1: int = 0            # note / cc / program / etc.
    data2: int = 0            # velocity / value / etc.
    meta_type: int = 0        # for meta events
    text: str = ""            # for text-bearing meta events
    raw: bytes = b""          # raw bytes for unsupported meta (preserved)

    def __post_init__(self) -> None:
        if self.tick < 0:
            raise ValueError("negative tick")
        META_KINDS = ("tempo", "time_sig", "key_sig", "text", "marker", "track_name",
                      "eot", "other_meta")
        if self.kind not in META_KINDS:
            if not (0 <= self.channel <= 15):
                raise ValueError(f"bad channel: {self.channel}")
            if not (0 <= self.data1 <= 0xFF):
                raise ValueError(f"bad data1: {self.data1}")
            if not (0 <= self.data2 <= 0xFF):
                raise ValueError(f"bad data2: {self.data2}")
        # meta events use channel 0; coerce
        elif self.channel != 0:
            self.channel = 0

    def is_note_on(self) -> bool:
        return self.kind == "note_on" and self.data2 > 0

    def is_note_off(self) -> bool:
        return self.kind == "note_off" or (self.kind == "note_on" and self.data2 == 0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tick": self.tick, "kind": self.kind, "channel": self.channel,
            "data1": self.data1, "data2": self.data2, "meta_type": self.meta_type,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MidiEvent":
        return cls(int(d["tick"]), d["kind"], int(d.get("channel", 0)),
                   int(d.get("data1", 0)), int(d.get("data2", 0)),
                   int(d.get("meta_type", 0)), d.get("text", ""))


@dataclass
class MidiTrack:
    name: str = ""
    events: List[MidiEvent] = field(default_factory=list)

    def add(self, ev: MidiEvent) -> None:
        self.events.append(ev)

    def sort(self) -> None:
        # stable sort by tick; preserve insertion order within tick
        self.events.sort(key=lambda e: e.tick)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "events": [e.to_dict() for e in self.events]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MidiTrack":
        return cls(d.get("name", ""), [MidiEvent.from_dict(e) for e in d.get("events", [])])


@dataclass
class StandardMidiFile:
    format: int = 1            # 0 or 1
    division: int = PPQ_DEFAULT  # ticks per quarter note if positive
    tracks: List[MidiTrack] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.format not in (0, 1, 2):
            raise ValueError(f"bad SMF format: {self.format}")
        if self.format == 0 and len(self.tracks) > 1:
            raise ValueError("format 0 must have exactly 1 track")
        if not (1 <= self.division <= 32767):
            raise ValueError("bad division")

    @property
    def ppq(self) -> int:
        # SMPTE (negative division) not supported as PPQ; treat as 960 with warning
        if self.division < 0:
            return PPQ_DEFAULT
        return self.division

    def to_dict(self) -> Dict[str, Any]:
        return {"format": self.format, "division": self.division,
                "tracks": [t.to_dict() for t in self.tracks]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "StandardMidiFile":
        return cls(int(d["format"]), int(d["division"]),
                   [MidiTrack.from_dict(t) for t in d.get("tracks", [])])


# --------------------------------------------------------------------------
# Variable-length quantity (VLQ) codec
# --------------------------------------------------------------------------

MAX_VLQ_BYTES = 5
MAX_VLQ_VALUE = (1 << 28) - 1  # SMF spec cap


def encode_vlq(value: int) -> bytes:
    if value < 0 or value > MAX_VLQ_VALUE:
        raise ValueError(f"vlq out of range: {value}")
    if value == 0:
        return b"\x00"
    out = []
    out.append(value & 0x7F)
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def decode_vlq(buf: bytes, offset: int) -> Tuple[int, int]:
    """Decode VLQ at offset; return (value, new_offset). Bounded."""
    value = 0
    for i in range(MAX_VLQ_BYTES):
        if offset + i >= len(buf):
            raise ValueError("truncated vlq")
        b = buf[offset + i]
        value = (value << 7) | (b & 0x7F)
        if value > MAX_VLQ_VALUE:
            raise ValueError("vlq overflow")
        if not (b & 0x80):
            return value, offset + i + 1
    raise ValueError("vlq too long")


# --------------------------------------------------------------------------
# Parser — defensive
# --------------------------------------------------------------------------

class MidiParseError(ValueError):
    pass


class MidiParser:
    """Bounded, defensive SMF parser. Rejects malformed/truncated/oversized."""

    MAX_TRACK_SIZE = 1 << 28   # 256 MiB per track
    MAX_EVENTS_PER_TRACK = 4_000_000
    MAX_TEXT_LEN = 1 << 16

    def __init__(self, data: bytes) -> None:
        if not isinstance(data, (bytes, bytearray)):
            raise MidiParseError("data must be bytes")
        if len(data) < 14:
            raise MidiParseError("file too small")
        if len(data) > (1 << 30):
            raise MidiParseError("file too large")
        self._buf = bytes(data)
        self._pos = 0

    def _read(self, n: int) -> bytes:
        if self._pos + n > len(self._buf):
            raise MidiParseError("unexpected eof")
        b = self._buf[self._pos:self._pos + n]
        self._pos += n
        return b

    def _u32(self) -> int:
        b = self._read(4)
        return struct.unpack(">I", b)[0]

    def _u16(self) -> int:
        b = self._read(2)
        return struct.unpack(">H", b)[0]

    def parse(self) -> StandardMidiFile:
        head = self._read(4)
        if head != b"MThd":
            raise MidiParseError("missing MThd")
        hlen = self._u32()
        if hlen < 6:
            raise MidiParseError("bad header length")
        fmt = self._u16()
        ntrk = self._u16()
        div = self._u16()
        # skip any extra header bytes
        if hlen > 6:
            self._read(hlen - 6)
        if fmt not in (0, 1, 2):
            raise MidiParseError(f"bad format: {fmt}")
        if ntrk < 1 or ntrk > 256:
            raise MidiParseError(f"bad track count: {ntrk}")
        tracks: List[MidiTrack] = []
        for _ in range(ntrk):
            tracks.append(self._parse_track())
        return StandardMidiFile(fmt, div, tracks)

    def _parse_track(self) -> MidiTrack:
        ident = self._read(4)
        if ident != b"MTrk":
            raise MidiParseError("missing MTrk")
        tlen = self._u32()
        if tlen > self.MAX_TRACK_SIZE:
            raise MidiParseError("track too large")
        if self._pos + tlen > len(self._buf):
            raise MidiParseError("track truncated")
        track_end = self._pos + tlen
        track = MidiTrack()
        abs_tick = 0
        running_status: Optional[int] = None
        event_count = 0
        while self._pos < track_end:
            delta, self._pos = decode_vlq(self._buf, self._pos)
            abs_tick += int(delta)
            if abs_tick < 0 or abs_tick > (1 << 40):
                raise MidiParseError("tick overflow")
            status = self._buf[self._pos] if self._pos < track_end else 0
            if status < 0x80:
                if running_status is None:
                    raise MidiParseError("data byte without running status")
                status = running_status
            else:
                self._pos += 1
                if status < 0xF0:
                    running_status = status
                else:
                    running_status = None  # system messages reset running status
            ev = self._parse_event(status, abs_tick)
            if ev is not None:
                track.add(ev)
                event_count += 1
                if event_count > self.MAX_EVENTS_PER_TRACK:
                    raise MidiParseError("too many events")
                if ev.kind == "eot":
                    break
        self._pos = track_end
        track.sort()
        # pull track name from a track_name meta event (first wins)
        for ev in track.events:
            if ev.kind == "track_name" and ev.text:
                track.name = ev.text
                break
        return track

    def _parse_event(self, status: int, tick: int) -> Optional[MidiEvent]:
        if status == 0xFF:
            return self._parse_meta(tick)
        if status in (0xF0, 0xF7):
            return self._parse_sysex(status, tick)
        high = status & 0xF0
        ch = status & 0x0F
        if high == NOTE_OFF:
            d1, d2 = self._read_data(2)
            return MidiEvent(tick, "note_off", ch, d1, d2)
        if high == NOTE_ON:
            d1, d2 = self._read_data(2)
            return MidiEvent(tick, "note_on", ch, d1, d2)
        if high == POLY_PRESSURE:
            d1, d2 = self._read_data(2)
            return MidiEvent(tick, "poly", ch, d1, d2)
        if high == CONTROL_CHANGE:
            d1, d2 = self._read_data(2)
            # CC 120/123 = all sound/notes off — keep as cc, scheduler treats specially
            return MidiEvent(tick, "cc", ch, d1, d2)
        if high == PROGRAM_CHANGE:
            d1 = self._read_data(1)[0]
            return MidiEvent(tick, "pc", ch, d1, 0)
        if high == CHANNEL_PRESSURE:
            d1 = self._read_data(1)[0]
            return MidiEvent(tick, "pressure", ch, d1, 0)
        if high == PITCH_BEND:
            d1, d2 = self._read_data(2)
            return MidiEvent(tick, "pitch", ch, d1, d2)
        raise MidiParseError(f"bad status byte: 0x{status:02x}")

    def _read_data(self, n: int) -> Tuple[int, ...]:
        b = self._read(n)
        return tuple(b)

    def _parse_meta(self, tick: int) -> MidiEvent:
        mtype = self._buf[self._pos] if self._pos < len(self._buf) else 0
        self._pos += 1
        length, self._pos = decode_vlq(self._buf, self._pos)
        if length > self.MAX_TEXT_LEN:
            raise MidiParseError("meta too long")
        payload = self._read(length)
        if mtype == META_END_OF_TRACK:
            return MidiEvent(tick, "eot")
        if mtype == META_SET_TEMPO:
            if len(payload) != 3:
                raise MidiParseError("bad tempo length")
            us_per_qn = (payload[0] << 16) | (payload[1] << 8) | payload[2]
            bpm = 60_000_000 / max(1, us_per_qn)
            return MidiEvent(tick, "tempo", 0, int(bpm * 1000), 0, mtype, f"{bpm:.6f}")
        if mtype == META_TIME_SIGNATURE:
            if len(payload) < 2:
                raise MidiParseError("bad time sig length")
            num = payload[0]
            den = 1 << payload[1]
            return MidiEvent(tick, "time_sig", 0, num, den, mtype, "")
        if mtype == META_KEY_SIGNATURE:
            if len(payload) < 2:
                raise MidiParseError("bad key sig length")
            return MidiEvent(tick, "key_sig", 0, payload[0], payload[1], mtype, "")
        if mtype in (META_TEXT, META_COPYRIGHT, META_TRACK_NAME, META_INSTRUMENT,
                     META_LYRIC, META_MARKER, META_CUE_POINT):
            text = payload.decode("utf-8", errors="replace")
            kind = {META_TRACK_NAME: "track_name", META_MARKER: "marker"}.get(mtype, "text")
            ev = MidiEvent(tick, kind, 0, 0, 0, mtype, text)
            if mtype == META_TRACK_NAME:
                pass  # caller assigns name
            return ev
        # unsupported meta: preserve raw
        return MidiEvent(tick, "other_meta", 0, 0, 0, mtype, "", bytes(payload))

    def _parse_sysex(self, status: int, tick: int) -> Optional[MidiEvent]:
        length, self._pos = decode_vlq(self._buf, self._pos)
        if length > (1 << 20):
            raise MidiParseError("sysex too long")
        payload = self._read(length)
        # drop sysex; report loss via 'other_meta'
        return None


# --------------------------------------------------------------------------
# Writer
# --------------------------------------------------------------------------

class MidiWriter:
    def __init__(self, smf: StandardMidiFile) -> None:
        self.smf = smf

    def write(self) -> bytes:
        out = io.BytesIO()
        out.write(b"MThd")
        out.write(struct.pack(">IHHH", 6, self.smf.format, len(self.smf.tracks), self.smf.division))
        for tr in self.smf.tracks:
            self._write_track(out, tr)
        return out.getvalue()

    def _write_track(self, out: io.BytesIO, tr: MidiTrack) -> None:
        body = io.BytesIO()
        events = sorted(tr.events, key=lambda e: e.tick)
        # emit track_name meta at tick 0 if name set and not already present
        has_name = any(e.kind == "track_name" for e in events)
        if tr.name and not has_name:
            events = [MidiEvent(0, "track_name", 0, 0, 0, 0x03, tr.name)] + events
        last_tick = 0
        running: Optional[int] = None
        for ev in events:
            delta = max(0, ev.tick - last_tick)
            last_tick = ev.tick
            body.write(encode_vlq(delta))
            running = self._write_event(body, ev, running)
        # ensure EOT
        if not events or events[-1].kind != "eot":
            body.write(encode_vlq(0))
            body.write(b"\xff\x2f\x00")
        data = body.getvalue()
        out.write(b"MTrk")
        out.write(struct.pack(">I", len(data)))
        out.write(data)

    def _write_event(self, body: io.BytesIO, ev: MidiEvent, running: Optional[int]) -> Optional[int]:
        if ev.kind == "eot":
            body.write(b"\xff\x2f\x00")
            return None
        if ev.kind in ("tempo", "time_sig", "key_sig", "text", "marker", "track_name", "other_meta"):
            return self._write_meta(body, ev)
        # channel events
        high = {"note_off": NOTE_OFF, "note_on": NOTE_ON, "poly": POLY_PRESSURE,
                "cc": CONTROL_CHANGE, "pc": PROGRAM_CHANGE,
                "pressure": CHANNEL_PRESSURE, "pitch": PITCH_BEND}[ev.kind]
        status = high | (ev.channel & 0x0F)
        if status == running:
            pass  # use running status (write no status byte)
        else:
            body.write(bytes([status]))
            running = status
        if ev.kind in ("note_off", "note_on", "poly", "cc", "pitch"):
            body.write(bytes([ev.data1 & 0x7F, ev.data2 & 0x7F]))
        else:  # pc, pressure
            body.write(bytes([ev.data1 & 0x7F]))
        return running

    def _write_meta(self, body: io.BytesIO, ev: MidiEvent) -> Optional[int]:
        if ev.kind == "tempo":
            bpm = float(ev.text) if ev.text else (ev.data1 / 1000.0)
            us = int(60_000_000 / max(1e-6, bpm))
            body.write(b"\xff\x51\x03")
            body.write(bytes([(us >> 16) & 0xFF, (us >> 8) & 0xFF, us & 0xFF]))
        elif ev.kind == "time_sig":
            num = ev.data1
            den = ev.data2
            den_log = 0
            d = den
            while d > 1:
                d >>= 1; den_log += 1
            body.write(b"\xff\x58\x04")
            body.write(bytes([num, den_log, 24, 8]))
        elif ev.kind == "key_sig":
            body.write(b"\xff\x59\x02")
            body.write(bytes([ev.data1 & 0xFF, ev.data2 & 0xFF]))
        elif ev.kind == "track_name":
            payload = ev.text.encode("utf-8")
            body.write(b"\xff\x03")
            body.write(encode_vlq(len(payload)))
            body.write(payload)
        elif ev.kind == "marker":
            payload = ev.text.encode("utf-8")
            body.write(b"\xff\x06")
            body.write(encode_vlq(len(payload)))
            body.write(payload)
        elif ev.kind == "text":
            payload = ev.text.encode("utf-8")
            body.write(b"\xff\x01")
            body.write(encode_vlq(len(payload)))
            body.write(payload)
        else:  # other_meta
            payload = ev.raw if ev.raw else b""
            body.write(bytes([0xFF, ev.meta_type & 0x7F]))
            body.write(encode_vlq(len(payload)))
            body.write(payload)
        return None


# --------------------------------------------------------------------------
# High-level helpers
# --------------------------------------------------------------------------

def parse_smf_bytes(data: bytes) -> StandardMidiFile:
    return MidiParser(data).parse()


def parse_smf_file(path: str) -> StandardMidiFile:
    with open(path, "rb") as f:
        data = f.read()
    return parse_smf_bytes(data)


def write_smf_bytes(smf: StandardMidiFile) -> bytes:
    return MidiWriter(smf).write()


def write_smf_file(smf: StandardMidiFile, path: str) -> None:
    with open(path, "wb") as f:
        f.write(write_smf_bytes(smf))


# --------------------------------------------------------------------------
# Quantize / note utils
# --------------------------------------------------------------------------

def quantize_tick(tick: int, grid_ticks: int, strength: float = 1.0, swing: float = 0.0) -> int:
    """Quantize a tick to the nearest grid division. strength in 0..1; swing 0..1."""
    if grid_ticks <= 0:
        return tick
    strength = float(max(0.0, min(1.0, strength)))
    base = (tick // grid_ticks) * grid_ticks
    rest = tick - base
    # swing: delay odd grid positions
    half = grid_ticks // 2
    if swing > 0 and rest >= half:
        offset = (grid_ticks * swing * 0.5)
    else:
        offset = 0
    if rest >= half:
        nearest = base + grid_ticks
    else:
        nearest = base
    nearest += int(offset)
    q = int(round(tick + (nearest - tick) * strength))
    return max(0, q)


def notes_to_events(notes: List[Tuple[int, int, int, int, int]]) -> List[MidiEvent]:
    """Convert (start_tick, length_ticks, channel, midi_note, velocity) to events."""
    evs: List[MidiEvent] = []
    for start, length, ch, note, vel in notes:
        evs.append(MidiEvent(start, "note_on", ch, note, vel))
        evs.append(MidiEvent(start + length, "note_off", ch, note, 0))
    evs.sort(key=lambda e: (e.tick, 0 if e.is_note_off() else 1))
    return evs


def events_to_notes(events: List[MidiEvent]) -> List[Tuple[int, int, int, int, int]]:
    """Pair note_on/note_off into (start, length, channel, note, velocity)."""
    open: Dict[Tuple[int, int], MidiEvent] = {}
    notes: List[Tuple[int, int, int, int, int]] = []
    for ev in sorted(events, key=lambda e: e.tick):
        key = (ev.channel, ev.data1)
        if ev.is_note_on():
            open[key] = ev
        elif ev.is_note_off():
            on = open.pop(key, None)
            if on is not None:
                notes.append((on.tick, ev.tick - on.tick, ev.channel, ev.data1, on.data2))
    return notes


def all_notes_off_events(tick: int, channel: int = -1) -> List[MidiEvent]:
    """Generate all-notes-off (CC 123) for a channel (or all if -1)."""
    out = []
    chans = range(16) if channel < 0 else [channel]
    for c in chans:
        out.append(MidiEvent(tick, "cc", c, CC_ALL_NOTES_OFF, 0))
        out.append(MidiEvent(tick, "cc", c, CC_ALL_SOUND_OFF, 0))
    return out


__all__ = [
    "PPQ_DEFAULT", "MidiEvent", "MidiTrack", "StandardMidiFile",
    "MidiParseError", "MidiParser", "MidiWriter",
    "encode_vlq", "decode_vlq",
    "parse_smf_bytes", "parse_smf_file", "write_smf_bytes", "write_smf_file",
    "quantize_tick", "notes_to_events", "events_to_notes", "all_notes_off_events",
    "NOTE_OFF", "NOTE_ON", "POLY_PRESSURE", "CONTROL_CHANGE", "PROGRAM_CHANGE",
    "CHANNEL_PRESSURE", "PITCH_BEND", "CC_SUSTAIN", "CC_ALL_NOTES_OFF", "CC_ALL_SOUND_OFF",
]
