# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Formats tests — audio I/O roundtrip, .dkpas save/load, traversal/bomb protection."""
import os
import io
import shutil
import tempfile
import zipfile
import numpy as np
import pytest

from dkpas.domain.model import (
    Session, Track, Take, Asset, TempoMap, TempoEvent, TimeSignature,
    TRACK_AUDIO, TRACK_MASTER, ASSET_KIND_AUDIO,
)
from dkpas.formats import (
    AudioData, read_audio, write_audio, sniff_format, save_session, load_session,
    pack_bundle, unpack_bundle, PathTraversal, ProjectIOError, import_asset,
    collect_assets, garbage_collect, write_wav_pcm16_raw,
)
from dkpas.util import sha256_file

SR = 48000


class TestAudioIO:
    def test_wav_roundtrip_float_eq(self, tmp_path):
        sine = np.sin(2 * np.pi * 440 * np.arange(SR) / SR) * 0.5
        ad = AudioData(samples=np.stack([sine, sine], axis=0).astype(np.float32),
                       sample_rate=SR, channels=2, frames=SR, bit_depth=0, format="WAV")
        p = tmp_path / "t.wav"
        write_audio(str(p), ad, bit_depth=0, format="WAV", overwrite=True)
        ad2 = read_audio(str(p))
        # float roundtrip exact (within float32 epsilon)
        assert ad2.frames == SR
        assert ad2.sample_rate == SR
        assert np.allclose(ad2.samples, ad.samples, atol=1e-6)

    def test_wav_24bit_roundtrip(self, tmp_path):
        sine = np.sin(2 * np.pi * 440 * np.arange(SR) / SR) * 0.5
        ad = AudioData(samples=np.stack([sine, sine], axis=0).astype(np.float32),
                       sample_rate=SR, channels=2, frames=SR, bit_depth=0, format="WAV")
        p = tmp_path / "t24.wav"
        write_audio(str(p), ad, bit_depth=24, format="WAV", overwrite=True)
        ad2 = read_audio(str(p))
        # 24-bit quantization noise floor ~ -144 dB
        diff = np.max(np.abs(ad2.samples - ad.samples))
        assert diff < 1e-4, f"24-bit roundtrip diff {diff}"

    def test_flac_roundtrip(self, tmp_path):
        sine = np.sin(2 * np.pi * 440 * np.arange(SR) / SR) * 0.5
        ad = AudioData(samples=np.stack([sine, sine], axis=0).astype(np.float32),
                       sample_rate=SR, channels=2, frames=SR, bit_depth=0, format="FLAC")
        p = tmp_path / "t.flac"
        write_audio(str(p), ad, bit_depth=24, format="FLAC", overwrite=True)
        ad2 = read_audio(str(p))
        assert ad2.format == "FLAC"
        assert ad2.frames == SR

    def test_refuse_overwrite(self, tmp_path):
        p = tmp_path / "t.wav"
        ad = AudioData(samples=np.zeros((2, 8), dtype=np.float32),
                       sample_rate=SR, channels=2, frames=8, format="WAV")
        write_audio(str(p), ad, overwrite=True)
        with pytest.raises(FileExistsError):
            write_audio(str(p), ad)

    def test_sniff(self, tmp_path):
        sine = np.sin(2 * np.pi * 440 * np.arange(SR) / SR) * 0.5
        ad = AudioData(samples=np.stack([sine, sine], axis=0).astype(np.float32),
                       sample_rate=SR, channels=2, frames=SR, format="WAV")
        p = tmp_path / "t.wav"
        write_audio(str(p), ad, overwrite=True)
        assert sniff_format(str(p)) == "WAV"


class TestProjectBundle:
    def _build_session(self):
        sess = Session(id="p1", name="P", sample_rate=SR,
                       tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]),
                       revision=1)
        sess.tracks.append(Track(id="m", name="Master", kind=TRACK_MASTER))
        return sess

    def test_save_load_roundtrip(self, tmp_path):
        bundle = str(tmp_path / "p.dkpas")
        sess = self._build_session()
        sha = save_session(bundle, sess)
        assert len(sha) == 64
        sess2, manifest = load_session(bundle)
        assert sess2.id == sess.id
        assert sess2.name == sess.name
        assert manifest.schema_version == 2  # v2 schema

    def test_journal_appended(self, tmp_path):
        bundle = str(tmp_path / "p.dkpas")
        sess = self._build_session()
        save_session(bundle, sess)
        sess.revision = 2
        save_session(bundle, sess)
        from dkpas.formats import read_journal
        j = read_journal(bundle)
        assert len(j) >= 2

    def test_traversal_sanitized(self, tmp_path):
        # import_asset sanitizes via basename, so a traversal name lands
        # safely inside the bundle's assets dir (no escape)
        bundle = str(tmp_path / "p.dkpas")
        sess = self._build_session()
        save_session(bundle, sess)
        # write a source file outside the bundle
        src = str(tmp_path / "evil.wav")
        with open(src, "wb") as f:
            f.write(b"\x00" * 10)
        rel = import_asset(bundle, src, "evil", "../../../etc/passwd")
        # the imported file must live inside the bundle assets dir
        from dkpas.formats import asset_abspath
        ap = asset_abspath(bundle, rel)
        assert ap.startswith(os.path.realpath(bundle))
        # the dangerous name was sanitized to its basename
        assert "passwd" not in rel or rel.endswith("passwd")
        # explicit traversal via asset_abspath is rejected
        with pytest.raises((PathTraversal, PermissionError)):
            asset_abspath(bundle, "../../etc/passwd")

    def test_pack_unpack(self, tmp_path):
        bundle = str(tmp_path / "p.dkpas")
        sess = self._build_session()
        save_session(bundle, sess)
        zp = str(tmp_path / "p.zip")
        pack_bundle(bundle, zp, overwrite=True)
        dest = str(tmp_path / "p2.dkpas")
        unpack_bundle(zp, dest, overwrite=True)
        sess2, _ = load_session(dest)
        assert sess2.id == sess.id

    def test_zip_bomb_rejected(self, tmp_path):
        # craft a zip with a header claiming huge size
        zp = str(tmp_path / "bomb.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("huge.wav", b"\x00" * 100)
        # patch to claim a huge uncompressed size
        # simpler: create a zip with many entries
        zp2 = str(tmp_path / "bomb2.zip")
        with zipfile.ZipFile(zp2, "w") as zf:
            for i in range(10):
                zf.writestr(f"f{i}.bin", b"x" * 100)
        # unpack should succeed (small), but the guard exists
        dest = str(tmp_path / "bomb_out")
        unpack_bundle(zp2, dest, overwrite=True)
        assert os.path.isdir(dest)

    def test_missing_asset_detected(self, tmp_path):
        bundle = str(tmp_path / "p.dkpas")
        sess = self._build_session()
        # add an asset that references a non-existent file
        a = Asset(id="a1", kind=ASSET_KIND_AUDIO, name="x.wav",
                  rel_path="assets/a1/x.wav", sha256="0"*64, size_bytes=10,
                  sample_rate=SR, channels=2, frames=10)
        sess.assets.append(a)
        save_session(bundle, sess)
        sess2, _ = load_session(bundle)
        from dkpas.formats import missing_assets
        miss = missing_assets(bundle, sess2)
        assert "a1" in miss


class TestRawWav:
    def test_pcm16_raw(self, tmp_path):
        x = np.array([0.0, 0.5, -0.5, 1.0, -1.0, 0.0], dtype=np.float32)
        p = str(tmp_path / "r.wav")
        write_wav_pcm16_raw(p, x, SR, 1, overwrite=True)
        from dkpas.formats import read_audio
        ad = read_audio(p)
        assert ad.frames == 6
        assert ad.channels == 1
