# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Autosave and crash recovery of a project (DKP-DEV-011-R1, stage G; AT-12).

Autosave. A changed (dirty) project is written at least every ``AUTOSAVE_SECONDS`` into ``<bundle>/autosave/`` —
never over the project's own manifest: one JSON file with the session (and the bytes of in-memory MIDI), written to
a temporary name, flushed and replaced atomically. The snapshot is taken under the controller lock and written by a
background thread; the audio thread is never involved. An explicit Save removes the autosave (it is then older than
the project). On open, a remaining autosave (the last session before a crash) is reported; the user restores it (the
project becomes that session, unsaved) or discards it.

Interrupted recording. ``start_recording`` writes ``<take>.wav.rec.json`` next to the take (track, rate, channels,
the timeline frame where the capture started). A successful stop commits the take and removes it. After a crash the
take and its note remain: on open they are reported with the exact number of complete frames present in the file
(the header of an interrupted WAV is not final); restoring repairs the header and adds the take as a clip, undoable."""
from __future__ import annotations

import base64
import json
import os
import struct
import tempfile
import time
from typing import Any, Dict, List, Optional

AUTOSAVE_DIR = "autosave"
AUTOSAVE_FILE = "autosave.json"
AUTOSAVE_SECONDS = 60.0
REC_NOTE = ".rec.json"
MAX_AUTOSAVE_BYTES = 256 << 20


def _atomic_write(path: str, data: bytes) -> None:
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".as-", suffix=".part", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def autosave_path(root: str) -> str:
    return os.path.join(root, AUTOSAVE_DIR, AUTOSAVE_FILE)


def write_autosave(root: str, session, saved_revision: int) -> Dict[str, Any]:
    from .project_store import in_memory_bytes
    mem = {}
    for a in session.assets:
        data = in_memory_bytes(a)
        if data is not None:
            mem[a.id] = base64.b64encode(data).decode("ascii")
    payload = {"format": "dkpas-autosave", "version": 1, "saved_at": time.time(),
               "revision": int(session.revision), "base_revision": int(saved_revision),
               "session": session.to_dict(), "in_memory": mem}
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write(autosave_path(root), data)
    return {"revision": payload["revision"], "saved_at": payload["saved_at"], "bytes": len(data)}


def read_autosave(root: str) -> Optional[Dict[str, Any]]:
    """The autosave of a project, or None. A damaged autosave is reported as such, never loaded."""
    from ..domain.model import Session
    path = autosave_path(root)
    if not os.path.isfile(path):
        return None
    try:
        if os.path.getsize(path) > MAX_AUTOSAVE_BYTES:
            raise ValueError("too large")
        with open(path, "rb") as f:
            payload = json.loads(f.read().decode("utf-8"))
        if payload.get("format") != "dkpas-autosave" or payload.get("version") != 1:
            raise ValueError("not an autosave")
        session = Session.from_dict(payload["session"])
        mem = {str(k): base64.b64decode(str(v), validate=True) for k, v in (payload.get("in_memory") or {}).items()}
        return {"revision": int(payload["revision"]), "saved_at": float(payload["saved_at"]),
                "base_revision": int(payload.get("base_revision", -1)), "session": session, "in_memory": mem,
                "damaged": False}
    except Exception as e:                       # noqa: BLE001 — an untrusted file: reported, not loaded
        return {"damaged": True, "error": f"{type(e).__name__}: {e}"[:300]}


def discard_autosave(root: Optional[str]) -> None:
    if not root:
        return
    try:
        os.remove(autosave_path(root))
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------------------------
# interrupted recordings
# ---------------------------------------------------------------------------------------------------------------
def write_rec_note(wav_path: str, note: Dict[str, Any]) -> None:
    _atomic_write(wav_path + REC_NOTE, json.dumps(note).encode("utf-8"))


def remove_rec_note(wav_path: str) -> None:
    try:
        os.remove(wav_path + REC_NOTE)
    except OSError:
        pass


def find_interrupted_takes(root: str, session) -> List[Dict[str, Any]]:
    """Takes whose recording did not end (a note next to the file, no asset in the session)."""
    from .project_store import resolve
    out = []
    rec_dir = os.path.join(root, "assets", "rec")
    if not os.path.isdir(rec_dir):
        return out
    used = {a.rel_path for a in session.assets}
    for name in sorted(os.listdir(rec_dir)):
        if not name.endswith(".wav" + REC_NOTE):
            continue
        rel = "assets/rec/" + name[:-len(REC_NOTE)]
        if rel in used:                              # the project already holds the take: the note is stale
            try:
                os.remove(os.path.join(rec_dir, name))
            except OSError:
                pass
            continue
        try:
            wav = resolve(root, rel)
            with open(os.path.join(rec_dir, name), "rb") as f:
                note = json.loads(f.read(1 << 16).decode("utf-8"))
            ch = int(note["channels"])
            # the capture writes <take>.wav.tmp and renames it when it ends: an interrupted take is the .tmp
            data = wav if os.path.isfile(wav) else (wav + ".tmp" if os.path.isfile(wav + ".tmp") else None)
            size = os.path.getsize(data) if data else 0
            frames = max(0, (size - 44) // (ch * 3)) if ch > 0 else 0
            out.append({"rel_path": rel, "file": (rel + ".tmp") if data and data != wav else rel,
                        "track_id": str(note["track_id"]), "sample_rate": int(note["sample_rate"]),
                        "channels": ch, "start_frame": int(note.get("start_frame", -1)),
                        "position": int(note.get("position", 0)), "frames": int(frames),
                        "bytes": int(size), "complete_bytes": 44 + int(frames) * ch * 3})
        except Exception as e:                   # noqa: BLE001
            out.append({"rel_path": rel, "error": f"{type(e).__name__}: {e}"[:200]})
    return out


def repair_wav_header(path: str, frames: int, channels: int, rate: int) -> None:
    """Make an interrupted 24-bit PCM WAV consistent: a canonical 44-byte header for exactly ``frames`` complete
    frames; a trailing incomplete frame is cut."""
    block = channels * 3
    data_bytes = frames * block
    hdr = b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE" + b"fmt " + struct.pack(
        "<IHHIIHH", 16, 1, channels, rate, rate * block, block, 24) + b"data" + struct.pack("<I", data_bytes)
    with open(path, "r+b") as f:
        f.seek(0)
        f.write(hdr)
        f.truncate(44 + data_bytes)
        f.flush()
        os.fsync(f.fileno())
