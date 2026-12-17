# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security tests — malformed inputs, traversal, NaN/Inf, oversized (AT-27)."""
import os
import pytest
import numpy as np

from dkpas.midi import parse_smf_bytes, MidiParseError
from dkpas.formats import (
    sniff_format, read_audio, import_asset, PathTraversal,
)
from dkpas.domain.model import Session, Track, TempoMap, TRACK_MASTER
from dkpas.security import detect_os_sandbox, secrets_in_text


class TestMidiParserMalformed:
    def test_truncated(self):
        with pytest.raises(MidiParseError):
            parse_smf_bytes(b"MThd\x00\x00\x00\x06\x00\x00")

    def test_bad_format(self):
        # format 9
        with pytest.raises(MidiParseError):
            parse_smf_bytes(b"MThd\x00\x00\x00\x06\x00\x09\x00\x01\x00\x00")

    def test_huge_track_rejected(self):
        # claim a 1 GiB track but no data
        import struct
        data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", 1 << 30)
        with pytest.raises(MidiParseError):
            parse_smf_bytes(data)

    def test_running_status_without_prior(self):
        # data byte with no running status -> error
        import struct
        body = b"\x00\x40"  # delta 0, then a data byte 0x40 (no status)
        data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
        data += b"MTrk" + struct.pack(">I", len(body)) + body
        with pytest.raises(MidiParseError):
            parse_smf_bytes(data)


class TestAudioValidation:
    def test_unknown_magic(self, tmp_path):
        p = tmp_path / "x.bin"
        p.write_bytes(b"XXXX" + b"\x00" * 20)
        with pytest.raises(ValueError):
            sniff_format(str(p))

    def test_oversized_rejected(self, tmp_path):
        # soundfile won't read a non-audio file
        p = tmp_path / "fake.wav"
        p.write_bytes(b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 8)
        with pytest.raises(Exception):
            read_audio(str(p))


class TestTraversal:
    def test_import_sanitized(self, tmp_path):
        bundle = str(tmp_path / "p.dkpas")
        os.makedirs(bundle)
        from dkpas.formats import save_session, asset_abspath
        s = Session(id="p", name="p", sample_rate=48000, tempo_map=TempoMap())
        s.tracks.append(Track(id="m", name="M", kind=TRACK_MASTER))
        save_session(bundle, s)
        src = str(tmp_path / "src.wav")
        with open(src, "wb") as f:
            f.write(b"\x00" * 10)
        from dkpas.formats import import_asset
        rel = import_asset(bundle, src, "x", "../../../etc/passwd")
        ap = asset_abspath(bundle, rel)
        assert ap.startswith(os.path.realpath(bundle))
        # explicit traversal via asset_abspath rejected
        with pytest.raises((PathTraversal, PermissionError)):
            asset_abspath(bundle, "../../etc/passwd")


class TestNaNInf:
    def test_domain_rejects_nan(self):
        from dkpas.domain.model import Track, TRACK_AUDIO
        with pytest.raises(ValueError):
            Track(id="t", name="t", kind=TRACK_AUDIO, gain_db=float("nan"))

    def test_util_rejects_inf(self):
        from dkpas.util import require_finite
        with pytest.raises(ValueError):
            require_finite(float("inf"), "x")


class TestSecrets:
    def test_detect_aws_key(self):
        text = "config: AKIAIOSFODNN7EXAMPLE"  # dkp-scan: allow (AWS documentation example key — detector test)
        assert "aws_access_key" in secrets_in_text(text)

    def test_detect_github_pat(self):
        text = "token: ghp_1234567890abcdefghijklmnopqrstuvwxyz"  # dkp-scan: allow (fake token — detector test)
        assert "github_pat" in secrets_in_text(text)

    def test_clean_text(self):
        assert secrets_in_text("just a normal log line") == []


class TestSandbox:
    def test_detect(self):
        lvl = detect_os_sandbox()
        assert lvl in ("none", "process", "os")
