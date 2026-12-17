# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""``.dkpas`` native project format — directory bundle + pack/unpack.

Layout::

    myproject.dkpas/
        manifest.json          # session JSON (canonical state)
        journal.jsonl          # append-only revision log with checksums
        assets/                # managed audio/midi/sf2/sfz assets
            <asset_id>/<name>
        backups/               # rolling backups of previous manifest revisions
        LOCK                   # writer lock: an OS file lock held for the save (not its content)

Save protocol (atomic, journal-backed):
  1. Lock LOCK (flock / LockFile, released by the OS when the writer ends). Held -> LockedByOtherWriter.
  2. Serialize session to manifest.json.tmp in the same filesystem.
  3. fsync the tmp file.
  4. Append a journal line ``{rev, sha256, ts}``.
  5. fsync journal.
  6. Atomic replace manifest.json.tmp -> manifest.json.
  7. Release LOCK.

Migration: ``schema_version`` is checked; unknown major version is refused
(``UnknownSchemaVersion``). A backup of the old manifest is taken before
any in-place migration.

Pack/unpack: ZIP archive with per-entry path validation (no absolute paths,
no ``..``, no symlink escape, no entry exceeding MAX_UNPACKED_BYTES, total
size capped to guard against ZIP bombs).
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import stat
import struct
import threading
import time
import zipfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..domain.model import Session
from ..util import (
    SCHEMA_VERSION, ensure_dir, safe_join, sha256_bytes, sha256_file, stable_json_dumpb,
)

BUNDLE_SUFFIX = ".dkpas"
MANIFEST_NAME = "manifest.json"
JOURNAL_NAME = "journal.jsonl"
ASSETS_DIR = "assets"
BACKUPS_DIR = "backups"
LOCK_NAME = "LOCK"

LOCK_STALE_SECONDS = 600
MAX_BACKUPS = 8
MAX_ASSET_BYTES = 1 << 32        # 4 GiB per asset
MAX_BUNDLE_BYTES = 1 << 35       # 32 GiB total
MAX_UNPACKED_BYTES = 1 << 35
MAX_ENTRIES = 100_000


class ProjectIOError(Exception):
    pass


class UnknownSchemaVersion(ProjectIOError):
    pass


class TornWrite(ProjectIOError):
    pass


class PathTraversal(ProjectIOError):
    pass


class LockedByOtherWriter(ProjectIOError):
    pass


class LockUnsupported(LockedByOtherWriter):
    """The file system of the project offers no file locks (some network and FUSE mounts)."""


@dataclass
class ProjectManifest:
    schema_version: int
    revision: int
    session_sha256: str
    saved_iso: str

    def to_dict(self) -> Dict[str, object]:
        return {"schema_version": self.schema_version, "revision": self.revision,
                "session_sha256": self.session_sha256, "saved_iso": self.saved_iso}

    @classmethod
    def from_dict(cls, d: Dict[str, object]) -> "ProjectManifest":
        return cls(int(d["schema_version"]), int(d.get("revision", 0)),
                   str(d["session_sha256"]), str(d.get("saved_iso", "")))


def _fsync(path: str) -> None:
    """fsync a file path; swallow ENOTSUP (some filesystems)."""
    try:
        with open(path, "rb") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def _sharing_retry(fn, *args, seconds: float = 3.0):
    """Windows: a file just written or a process just killed can be held for a moment (an antivirus scan, handles
    being closed) — a sharing violation is retried briefly instead of reporting a valid project as unreadable."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return fn(*args)
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _read_bytes(path: str) -> bytes:
    def rd():
        with open(path, "rb") as f:
            return f.read()
    return _sharing_retry(rd)


def _lock_path(bundle: str) -> str:
    return os.path.join(bundle, LOCK_NAME)


_held: Dict[str, int] = {}
_held_lock = threading.Lock()


_LOCK_UNSUPPORTED = {getattr(errno, n) for n in ("ENOLCK", "ENOTSUP", "EOPNOTSUPP", "ENOSYS") if hasattr(errno, n)}


def _os_lock(fd: int) -> bool:
    """True: locked; False: another writer holds it. A file system without locks is ``LockUnsupported`` (audit 2,
    L6: it looked like "locked by another writer" for ever)."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as e:
        if e.errno in _LOCK_UNSUPPORTED:
            raise LockUnsupported(f"this file system does not support file locks ({e}); the project cannot be "
                                  "saved here safely — save it to a local drive") from None
        return False


def acquire_lock(bundle: str, stale_seconds: int = LOCK_STALE_SECONDS, wait: float = 2.0) -> bool:
    """Take the bundle's writer lock: an exclusive OS lock on ``LOCK`` (``flock`` / ``LockFile``) held until
    ``release_lock``. The OS releases it when the writer ends — a writer killed during a save never blocks the next
    one, whatever PID namespace, machine or PID reuse (audit R1-9: the former PID-in-the-file check misjudged a
    restarted sandbox process with the same in-namespace PID as alive, a writer on another machine as dead, and two
    takers could both win). ``wait``: Windows releases a killed process's locks a moment later. The file itself is
    never removed (removing it would let two writers lock two different files). ``stale_seconds`` is accepted for
    compatibility and not used: a live writer's lock is never taken over."""
    ensure_dir(bundle)
    lp = os.path.abspath(_lock_path(bundle))
    try:
        st = os.lstat(lp)
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:   # Windows: no O_NOFOLLOW
            raise ProjectIOError(f"{lp} is a link, not the project's lock file; remove it")
    except FileNotFoundError:
        pass
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        try:
            fd = os.open(lp, flags, 0o644)
        except OSError:
            # Windows: the file is being opened/closed by the holder right now; POSIX: LOCK is a symbolic link
            # (ELOOP, never followed) — no lock
            fd = None
        if fd is not None:
            try:
                locked = _os_lock(fd)
            except BaseException:
                os.close(fd)
                raise
            if locked:
                with _held_lock:
                    old = _held.pop(lp, None)
                    _held[lp] = fd
                if old is not None:          # not possible while the OS lock works; never leak a handle
                    os.close(old)
                return True
            os.close(fd)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def release_lock(bundle: str) -> None:
    lp = os.path.abspath(_lock_path(bundle))
    with _held_lock:
        fd = _held.pop(lp, None)
    if fd is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, 0)
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        os.close(fd)                        # closing releases flock / LockFile as well


def save_session(bundle: str, session: Session, overwrite: bool = True) -> str:
    """Atomically save a session to a .dkpas bundle. Returns manifest sha256."""
    if not bundle.endswith(BUNDLE_SUFFIX):
        raise ProjectIOError(f"bundle path must end with {BUNDLE_SUFFIX}: {bundle}")
    if os.path.exists(bundle) and not overwrite and os.path.isdir(bundle):
        raise ProjectIOError("bundle exists; pass overwrite=True")
    ensure_dir(bundle)
    ensure_dir(os.path.join(bundle, ASSETS_DIR))
    ensure_dir(os.path.join(bundle, BACKUPS_DIR))
    if not acquire_lock(bundle):
        raise LockedByOtherWriter(bundle)
    try:
        manifest_path = os.path.join(bundle, MANIFEST_NAME)
        # backup existing manifest
        if os.path.exists(manifest_path):
            backup_manifest(bundle)
        # serialize session
        session_dict = session.to_dict()
        payload = stable_json_dumpb({"session": session_dict})
        sha = sha256_bytes(payload)
        tmp = manifest_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        # journal append BEFORE replace (so a torn replace can be detected)
        append_journal(bundle, session.revision + 1, sha)
        _sharing_retry(os.replace, tmp, manifest_path)
        _fsync(os.path.dirname(manifest_path))
        return sha
    finally:
        release_lock(bundle)


def append_journal(bundle: str, revision: int, sha: str) -> None:
    jp = os.path.join(bundle, JOURNAL_NAME)
    line = json.dumps({"rev": revision, "sha256": sha,
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                      sort_keys=True) + "\n"
    with open(jp, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def read_journal(bundle: str) -> List[Dict[str, object]]:
    jp = os.path.join(bundle, JOURNAL_NAME)
    if not os.path.exists(jp):
        return []
    out = []
    for ln in _read_bytes(jp).decode("utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except ValueError:
            continue                        # an append cut off by a crash: not a committed revision
        if isinstance(rec, dict) and isinstance(rec.get("sha256"), str):
            out.append(rec)
    return out


def backup_manifest(bundle: str) -> None:
    mp = os.path.join(bundle, MANIFEST_NAME)
    if not os.path.exists(mp):
        return
    bd = os.path.join(bundle, BACKUPS_DIR)
    name = f"manifest.r{time.time_ns()}.json"
    shutil.copy2(mp, os.path.join(bd, name))
    # rolling cleanup
    backs = sorted([f for f in os.listdir(bd) if f.startswith("manifest.r")],
                   key=lambda n: os.path.getmtime(os.path.join(bd, n)))
    for old in backs[:-MAX_BACKUPS]:
        try:
            os.remove(os.path.join(bd, old))
        except OSError:
            pass


def _session_doc(payload: bytes, allow_migrate: bool) -> Tuple[Dict[str, object], int]:
    """The session object of a manifest and its schema version; ``ProjectIOError`` for anything else (audit R1-11:
    explicit checks instead of a caller catching every exception)."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except RecursionError:
        raise ProjectIOError("manifest: nested too deeply") from None
    except ValueError as e:                     # not UTF-8 / not JSON
        raise ProjectIOError(f"manifest: not JSON: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("session"), dict):
        raise ProjectIOError("manifest: no session object")
    session_dict = data["session"]
    schema = session_dict.get("schema_version", SCHEMA_VERSION)
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise ProjectIOError("manifest: schema_version is not an integer")
    if schema != SCHEMA_VERSION:
        if allow_migrate and schema < SCHEMA_VERSION:
            session_dict = migrate_session_dict(session_dict, schema, SCHEMA_VERSION)
        else:
            raise UnknownSchemaVersion(f"schema {schema} != supported {SCHEMA_VERSION}")
    return session_dict, schema


def load_session(bundle: str, allow_migrate: bool = True) -> Tuple[Session, ProjectManifest]:
    """Load a session, verifying checksum and schema version. Recover from
    torn writes by restoring the latest valid backup if the manifest fails
    checksum verification."""
    if not os.path.isdir(bundle):
        raise ProjectIOError(f"not a bundle: {bundle}")
    mp = os.path.join(bundle, MANIFEST_NAME)
    if not os.path.exists(mp):
        raise ProjectIOError("manifest missing")
    payload = _read_bytes(mp)
    actual_sha = sha256_bytes(payload)
    session_dict, schema = _session_doc(payload, allow_migrate)
    # verify journal last entry matches sha
    journal = read_journal(bundle)
    expected_sha = journal[-1]["sha256"] if journal else actual_sha
    if expected_sha != actual_sha:
        # A save interrupted between its journal line and the manifest replace (R1-G, AT-12 kill test):
        # roll forward when the fsynced temporary manifest is the journalled one; otherwise the manifest on disk
        # is an earlier committed revision (in the journal) — the previous valid project, kept.
        recovered = _roll_forward(bundle, expected_sha)
        if recovered is None and actual_sha in {str(j.get("sha256")) for j in journal}:
            _journal_rollback(bundle, journal, actual_sha)
            recovered = payload
        if recovered is None:
            recovered = _recover_from_backup(bundle, expected_sha)
        if recovered is None:
            raise TornWrite(f"manifest sha mismatch: expected={expected_sha} actual={actual_sha}")
        payload = recovered
        actual_sha = sha256_bytes(payload)
        session_dict, schema = _session_doc(payload, allow_migrate)
    session = Session.from_dict(session_dict)
    # manifest reports the (possibly migrated) schema version actually loaded
    manifest = ProjectManifest(session.schema_version, session.revision, actual_sha,
                               time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    manifest.migrated_from = schema if schema != session.schema_version else None
    return session, manifest


def _roll_forward(bundle: str, expected_sha: str) -> Optional[bytes]:
    """The temporary manifest of an interrupted save, when it is exactly the journalled revision: replace."""
    tmp = os.path.join(bundle, MANIFEST_NAME + ".tmp")
    if not os.path.isfile(tmp):
        return None
    payload = _read_bytes(tmp)
    if sha256_bytes(payload) != expected_sha:
        return None
    _sharing_retry(os.replace, tmp, os.path.join(bundle, MANIFEST_NAME))
    _fsync(bundle)
    return payload


def _journal_rollback(bundle: str, journal: List[Dict[str, object]], sha: str) -> None:
    """The journal says which revision the manifest is again (the interrupted one never became current)."""
    rev = next((int(j.get("rev", 0)) for j in reversed(journal) if j.get("sha256") == sha), 0)
    try:
        append_journal(bundle, rev, sha)
    except OSError:
        pass                                 # a read-only project still opens; the check repeats next time


def _recover_from_backup(bundle: str, expected_sha: str) -> Optional[bytes]:
    bd = os.path.join(bundle, BACKUPS_DIR)
    if not os.path.isdir(bd):
        return None
    backs = sorted([f for f in os.listdir(bd) if f.startswith("manifest.r")],
                   key=lambda n: os.path.getmtime(os.path.join(bd, n)), reverse=True)
    for b in backs:
        with open(os.path.join(bd, b), "rb") as f:
            payload = f.read()
        if sha256_bytes(payload) == expected_sha:
            # restore it as the manifest
            with open(os.path.join(bundle, MANIFEST_NAME), "wb") as f:
                f.write(payload)
            return payload
    return None


def migrate_session_dict(d: Dict[str, object], old: int, new: int) -> Dict[str, object]:
    """Versioned migration. Each step transforms the dict in place.

    v1 -> v2: add clip.timebase (default 'beat'), ensure scenes list exists,
    add clip stretch/pitch defaults, render_spec stem_policy. Additive only.
    """
    d = dict(d)
    cur = old
    while cur < new:
        if cur == 1:
            clips = d.get("clips", [])
            for c in clips:
                if "timebase" not in c:
                    c["timebase"] = "beat"
                if "stretch_ratio" not in c:
                    c["stretch_ratio"] = 1.0
                if "pitch_semitones" not in c:
                    c["pitch_semitones"] = 0.0
            if "scenes" not in d:
                d["scenes"] = []
            rs = d.get("render_spec", {})
            if "stem_policy" not in rs:
                rs["stem_policy"] = "post_fader"
            d["render_spec"] = rs
            cur = 2
        else:
            break
    d["schema_version"] = new
    return d


# --------------------------------------------------------------------------
# Asset management
# --------------------------------------------------------------------------

def asset_path(bundle: str, asset_id: str, name: str) -> str:
    """Return the safe managed path for an asset. Validates traversal."""
    if not asset_id.replace("-", "").replace("_", "").isalnum():
        raise PathTraversal(f"bad asset id: {asset_id}")
    base = os.path.join(bundle, ASSETS_DIR, asset_id)
    ensure_dir(base)
    # safe basename only
    bn = os.path.basename(name)
    if not bn or bn in (".", ".."):
        raise PathTraversal(f"bad asset name: {name}")
    return safe_join(base, bn)


def import_asset(bundle: str, src_path: str, asset_id: str, name: Optional[str] = None) -> str:
    """Copy an external file into the bundle's assets dir. Returns rel_path."""
    bn = name or os.path.basename(src_path)
    dst = asset_path(bundle, asset_id, bn)
    size = os.path.getsize(src_path)
    if size > MAX_ASSET_BYTES:
        raise ProjectIOError(f"asset too large: {size}")
    shutil.copyfile(src_path, dst)
    return os.path.relpath(dst, bundle).replace(os.sep, "/")


def asset_abspath(bundle: str, rel_path: str) -> str:
    """Resolve a managed rel_path inside the bundle, guarding traversal."""
    if os.path.isabs(rel_path):
        raise PathTraversal(f"absolute asset path: {rel_path}")
    norm = os.path.normpath(rel_path)
    if norm.startswith("..") or ".." in norm.split(os.sep):
        raise PathTraversal(f"traversal in rel_path: {rel_path}")
    return safe_join(bundle, norm)


# --------------------------------------------------------------------------
# Pack / unpack — ZIP with traversal + bomb protection
# --------------------------------------------------------------------------

def pack_bundle(bundle: str, zip_path: str, overwrite: bool = False) -> str:
    """Pack a .dkpas directory bundle into a ZIP. Skips LOCK/backups/tmp."""
    if os.path.exists(zip_path) and not overwrite:
        raise ProjectIOError(f"refuse overwrite: {zip_path}")
    if not os.path.isdir(bundle):
        raise ProjectIOError(f"not a bundle dir: {bundle}")
    total = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED,
                         allowZip64=True) as zf:
        for root, dirs, files in os.walk(bundle):
            # skip lock, backups, tmp
            dirs[:] = [d for d in dirs if d not in (BACKUPS_DIR,)]
            for fn in files:
                if fn == LOCK_NAME or fn.endswith(".tmp"):
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, bundle)
                # normalize separators
                rel_zip = rel.replace(os.sep, "/")
                if rel_zip.startswith("/") or ".." in rel_zip.split("/"):
                    raise PathTraversal(f"bad entry: {rel_zip}")
                size = os.path.getsize(full)
                total += size
                if total > MAX_BUNDLE_BYTES:
                    raise ProjectIOError("bundle too large to pack")
                zf.write(full, rel_zip)
    return zip_path


def unpack_bundle(zip_path: str, dest_bundle: str, overwrite: bool = False) -> str:
    """Extract a packed .dkpas ZIP into dest_bundle with traversal/bomb guard."""
    if os.path.exists(dest_bundle) and not overwrite:
        raise ProjectIOError(f"refuse overwrite: {dest_bundle}")
    if not zipfile.is_zipfile(zip_path):
        raise ProjectIOError("not a zip")
    with zipfile.ZipFile(zip_path, "r") as zf:
        entries = zf.infolist()
        if len(entries) > MAX_ENTRIES:
            raise ProjectIOError(f"too many entries: {len(entries)}")
        total = 0
        ensure_dir(dest_bundle)
        for info in entries:
            name = info.filename
            if name.startswith("/") or "\\" in name or ".." in name.replace("\\", "/").split("/"):
                raise PathTraversal(f"unsafe entry: {name}")
            target = os.path.normpath(os.path.join(dest_bundle, name))
            if not target.startswith(os.path.normpath(dest_bundle) + os.sep) and target != os.path.normpath(dest_bundle):
                raise PathTraversal(f"escapes bundle: {name}")
            if info.is_dir():
                ensure_dir(target)
                continue
            total += info.file_size
            if total > MAX_UNPACKED_BYTES:
                raise ProjectIOError("zip bomb: exceeds MAX_UNPACKED_BYTES")
            ensure_dir(os.path.dirname(target))
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
    return dest_bundle


def collect_assets(bundle: str) -> List[str]:
    """Return rel_paths of all assets present in the bundle."""
    base = os.path.join(bundle, ASSETS_DIR)
    if not os.path.isdir(base):
        return []
    out = []
    for root, _, files in os.walk(base):
        for fn in files:
            full = os.path.join(root, fn)
            out.append(os.path.relpath(full, bundle).replace(os.sep, "/"))
    return sorted(out)


def missing_assets(bundle: str, session: Session) -> List[str]:
    """Compare session.assets against files actually present."""
    present = set(collect_assets(bundle))
    missing = []
    for a in session.assets:
        if a.rel_path not in present:
            missing.append(a.id)
    return missing


def garbage_collect(bundle: str, session: Session, dry_run: bool = True) -> List[str]:
    """Find asset files not referenced by the session. Returns rel_paths.
    With dry_run=False, removes them (originals in source are never touched)."""
    referenced = {a.rel_path for a in session.assets}
    present = collect_assets(bundle)
    orphans = [p for p in present if p not in referenced]
    if not dry_run:
        for p in orphans:
            try:
                os.remove(asset_abspath(bundle, p))
            except OSError:
                pass
    return orphans


__all__ = [
    "BUNDLE_SUFFIX", "MANIFEST_NAME", "JOURNAL_NAME", "ASSETS_DIR", "BACKUPS_DIR",
    "LOCK_NAME", "ProjectIOError", "UnknownSchemaVersion", "TornWrite",
    "PathTraversal", "LockedByOtherWriter", "ProjectManifest",
    "acquire_lock", "release_lock", "save_session", "load_session",
    "append_journal", "read_journal", "backup_manifest",
    "asset_path", "import_asset", "asset_abspath",
    "pack_bundle", "unpack_bundle", "collect_assets", "missing_assets", "garbage_collect",
]
