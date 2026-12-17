# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpas.application.project_store — one transactional store for ``.dkpas`` projects (DKP OS, D2 / AS8R-02).

Every open, Save and Save As of the controller, GUI, CLI and host goes through this module.

Paths. An asset ``rel_path`` is a relative POSIX path inside the bundle: no absolute paths, drive letters, URLs,
``..``/``.``/empty segments, NTFS streams (``:``), Windows device names or reserved bundle entries (manifest,
journal, backups, LOCK). Resolution walks every component and refuses symbolic links and Windows reparse points,
then checks the real path is still inside the bundle (no TOCTOU-prone ``realpath`` trust alone).

Integrity. Assets are verified by size and SHA-256 when a project is opened, before Save/Save As writes anything,
and again when the engine loads them (``load_asset``): a file changed after the snapshot is a typed error, not a
different sound. A missing or modified asset is a typed error before play, render and save, never silence.

Save (same bundle). New in-memory assets (piano-roll MIDI) are written atomically; the manifest is replaced
atomically by ``save_session`` (journal + rolling backup). Nothing is deleted.

Save As. A sibling staging directory on the same filesystem receives verified copies of all assets and the
manifest. Commit: an intent file is written, an existing destination (only a valid project, only when the caller
confirmed replacement) is renamed aside, the staging directory is renamed to the destination. Any failure before
the commit leaves the destination untouched; a failure during the commit renames the old project back. After a
crash ``recover()`` (run by every open and save) completes or rolls back the transaction from the file system
state. The replaced project is kept as ``<name>.replaced-<time>.dkpas`` — user data is never deleted.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..util import ensure_dir
from ..domain.model import ASSET_KIND_AUDIO, ASSET_KIND_MIDI, Asset, Session
from ..formats.project_io import (BACKUPS_DIR, BUNDLE_SUFFIX, JOURNAL_NAME, LOCK_NAME, MANIFEST_NAME, ProjectIOError,
                                  load_session, save_session)

RESERVED_TOP = frozenset({MANIFEST_NAME, MANIFEST_NAME + ".tmp", JOURNAL_NAME, BACKUPS_DIR, LOCK_NAME,
                          "autosave"})       # R1-G: autosave folder (application/autosave.py)
_WIN_DEVICE = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.I)
_DRIVE = re.compile(r"^[A-Za-z]:")
TXN_SUFFIX = ".dkpas-txn.json"
_CHUNK = 1 << 20
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class StoreError(Exception):
    """Typed failure: ``code`` is one of unsafe_path, not_found, exists, not_a_project, invalid_project,
    missing_asset, hash_mismatch, io."""

    def __init__(self, code: str, message: str, issues: Optional[List["AssetIssue"]] = None):
        super().__init__(message)
        self.code = code
        self.issues = list(issues or [])


@dataclass(frozen=True)
class AssetIssue:
    asset_id: str
    rel_path: str
    problem: str            # unsafe_path | missing | not_file | size | hash
    detail: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {"asset_id": self.asset_id, "rel_path": self.rel_path, "problem": self.problem, "detail": self.detail}


@dataclass
class SaveResult:
    path: str
    mode: str                               # "save" | "save_as"
    manifest_sha256: str
    assets: int
    replaced_backup: Optional[str] = None   # the previous project kept aside (Save As over a project)
    updated_assets: List[str] = field(default_factory=list)


# ------------------------------------------------------------------ paths
def check_rel_path(rel: Any) -> str:
    """Validated relative POSIX path of an asset inside a bundle (raises ``StoreError('unsafe_path')``)."""
    if not isinstance(rel, str) or not rel or len(rel) > 1024 or "\x00" in rel:
        raise StoreError("unsafe_path", f"invalid asset path {rel!r}")
    p = rel.replace("\\", "/")
    if p.startswith("/") or _DRIVE.match(p) or "://" in p:
        raise StoreError("unsafe_path", f"absolute or external asset path {rel!r}")
    parts = p.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise StoreError("unsafe_path", f"asset path leaves the project or is not normalised: {rel!r}")
        if ":" in part or _WIN_DEVICE.match(part) or part.endswith((" ", ".")) or len(part) > 255:
            raise StoreError("unsafe_path", f"asset path segment not allowed: {part!r}")
    if parts[0] in RESERVED_TOP:
        raise StoreError("unsafe_path", f"asset path targets a reserved project entry: {rel!r}")
    return p


def _is_link(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def real_path(path: str) -> str:
    """``realpath`` of the deepest existing ancestor + the not-yet-existing rest. A plain ``realpath`` of a file
    that does not exist walks up to the drive root, which an isolated (AppContainer) process may not read
    (WinError 5 on the drive root); existing components are still fully resolved (links followed)."""
    p = os.path.abspath(path)
    rest = []
    while not os.path.exists(p):
        parent, name = os.path.split(p)
        if parent == p:
            break
        rest.append(name)
        p = parent
    out = os.path.realpath(p)
    for name in reversed(rest):
        out = os.path.join(out, name)
    return out


def resolve(root: str, rel: Any) -> str:
    """Absolute path of ``rel`` inside ``root``; refuses links/reparse points on the way and escapes."""
    p = check_rel_path(rel)
    root_abs = os.path.abspath(root)
    if _is_link(root_abs):
        raise StoreError("unsafe_path", f"project folder is a link: {root_abs}")
    cur = root_abs
    for part in p.split("/"):
        cur = os.path.join(cur, part)
        if _is_link(cur):
            raise StoreError("unsafe_path", f"asset path goes through a link: {rel!r}")
    real_root = os.path.normcase(real_path(root_abs))
    real = os.path.normcase(real_path(cur))
    if os.path.commonpath([real, real_root]) != real_root:
        raise StoreError("unsafe_path", f"asset path escapes the project: {rel!r}")
    return cur


def file_digest(path: str) -> Tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def bundle_dir(path: str) -> str:
    """Project directory from a path to the bundle or to its manifest.json."""
    p = os.path.abspath(path)
    if os.path.isfile(p) and os.path.basename(p) == MANIFEST_NAME:
        p = os.path.dirname(p)
    return p


def same_path(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


# ------------------------------------------------------------------ assets
def in_memory_bytes(asset: Asset) -> Optional[bytes]:
    data = getattr(asset, "_smf_bytes", None)
    return bytes(data) if data is not None else None


def verify_assets(root: Optional[str], session: Session) -> List[AssetIssue]:
    """Size and SHA-256 of every file-backed asset (in-memory MIDI is checked at save)."""
    issues: List[AssetIssue] = []
    for a in session.assets:
        if in_memory_bytes(a) is not None:
            continue
        try:
            path = resolve(root, a.rel_path) if root else None
        except StoreError as e:
            issues.append(AssetIssue(a.id, str(a.rel_path), "unsafe_path", str(e)))
            continue
        if path is None or not os.path.exists(path):
            issues.append(AssetIssue(a.id, a.rel_path, "missing", "file not found in the project"))
            continue
        if not os.path.isfile(path):
            issues.append(AssetIssue(a.id, a.rel_path, "not_file", "not a regular file"))
            continue
        size = os.path.getsize(path)
        if size != a.size_bytes:
            issues.append(AssetIssue(a.id, a.rel_path, "size", f"{size} bytes, expected {a.size_bytes}"))
            continue
        sha, _n = file_digest(path)
        if sha != a.sha256:
            issues.append(AssetIssue(a.id, a.rel_path, "hash", f"sha256 {sha[:12]}…, expected {a.sha256[:12]}…"))
    return issues


def load_asset(root: Optional[str], asset: Asset, verify: bool = True):
    """Decoded asset for the engine: audio (AudioData) or MIDI (StandardMidiFile). The bytes read are the bytes
    verified (no second open), so a file replaced after the snapshot cannot slip in."""
    from ..formats import read_audio_bytes
    from ..midi import parse_smf_bytes
    data = in_memory_bytes(asset)
    if data is None:
        if not root:
            raise StoreError("missing_asset", f"asset {asset.id} has no project folder (project not saved)")
        path = resolve(root, asset.rel_path)
        try:
            with open(path, "rb") as f:
                data = f.read(asset.size_bytes + 1)
        except FileNotFoundError:
            raise StoreError("missing_asset", f"asset {asset.id} is missing: {asset.rel_path}") from None
        except OSError as e:
            raise StoreError("io", f"asset {asset.id} cannot be read: {e}") from None
        if verify and (len(data) != asset.size_bytes or hashlib.sha256(data).hexdigest() != asset.sha256):
            raise StoreError("hash_mismatch", f"asset {asset.id} changed on disk: {asset.rel_path}")
    try:
        if asset.kind == ASSET_KIND_AUDIO:
            return read_audio_bytes(data)
        if asset.kind == ASSET_KIND_MIDI:
            return parse_smf_bytes(data)
    except (ValueError, RuntimeError, EOFError) as e:      # MidiParseError, libsndfile: a damaged file, typed
        raise StoreError("invalid_asset", f"asset {asset.id} cannot be decoded: {e}") from None
    return None


def _copy_verified(src: str, dst: str, want_sha: str, want_size: int) -> None:
    """Stream copy with SHA-256 of the bytes actually written; fsync; mismatch -> StoreError (dst removed)."""
    h = hashlib.sha256()
    n = 0
    ensure_dir(os.path.dirname(dst))
    try:
        with open(src, "rb") as fi, open(dst, "xb") as fo:
            for chunk in iter(lambda: fi.read(_CHUNK), b""):
                h.update(chunk)
                n += len(chunk)
                fo.write(chunk)
            fo.flush()
            os.fsync(fo.fileno())
    except FileNotFoundError:
        raise StoreError("missing_asset", f"asset source missing: {src}") from None
    if n != want_size or h.hexdigest() != want_sha:
        os.remove(dst)
        raise StoreError("hash_mismatch", f"asset changed or corrupted: {src} ({n} bytes, sha256 "
                                          f"{h.hexdigest()[:12]}…; expected {want_size} bytes, {want_sha[:12]}…)")


def _write_new(dst: str, data: bytes) -> None:
    ensure_dir(os.path.dirname(dst))
    with open(dst, "xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _write_atomic(dst: str, data: bytes) -> None:
    ensure_dir(os.path.dirname(dst))
    tmp = f"{dst}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        _write_new(tmp, data)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _fsync_dir(path: str) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# ------------------------------------------------------------------ store
def _txn_path(dest: str) -> str:
    parent, name = os.path.split(dest)
    return os.path.join(parent, "." + name + TXN_SUFFIX)


def _is_valid_project(path: str) -> bool:
    if not os.path.isdir(path) or _is_link(path) or not os.path.isfile(os.path.join(path, MANIFEST_NAME)):
        return False
    try:
        load_session(path)
    except Exception:       # noqa: BLE001 — any parse failure means "not a valid project"
        return False
    return True


def _replaced_name(dest: str) -> str:
    stem = dest[: -len(BUNDLE_SUFFIX)] if dest.endswith(BUNDLE_SUFFIX) else dest
    out = f"{stem}.replaced-{time.strftime('%Y%m%dT%H%M%S')}{BUNDLE_SUFFIX}"
    k = 1
    while os.path.exists(out):
        out = f"{stem}.replaced-{time.strftime('%Y%m%dT%H%M%S')}-{k}{BUNDLE_SUFFIX}"
        k += 1
    return out


def recover(dest: str) -> Optional[str]:
    """Finish or roll back an interrupted Save As of ``dest`` (crash between the renames). Returns
    ``"none" | "rolled_forward" | "rolled_back" | "cleaned"`` or None when there was no transaction."""
    dest = os.path.abspath(dest)
    marker = _txn_path(dest)
    if not os.path.isfile(marker):
        return None
    parent = os.path.dirname(dest)
    name = os.path.basename(dest)
    stem = re.escape(name[: -len(BUNDLE_SUFFIX)] if name.endswith(BUNDLE_SUFFIX) else name)
    try:
        if _is_link(marker):
            raise ValueError("the record is a link")
        with open(marker, encoding="utf-8") as f:
            info = json.load(f)
        if not isinstance(info, dict) or info.get("dest", name) != name:
            raise ValueError("not a record of this project")
        names = {}
        for kind in ("staging", "backup"):
            v = info[kind]
            # exactly the names _save_as makes (audit 2, H1: a crafted record named "." — the studio folder — or a
            # sibling project, and recovery deleted or renamed it)
            if not isinstance(v, str) or not re.fullmatch(rf"\.{stem}\.{kind}-[0-9a-f]{{8}}{re.escape(BUNDLE_SUFFIX)}", v):
                raise ValueError(f"{kind}: not a name this studio makes")
            names[kind] = os.path.join(parent, v)
        staging, backup = names["staging"], names["backup"]
        if _is_link(staging) or _is_link(backup):
            raise ValueError("a link in place of a working folder")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise StoreError("invalid_project", f"damaged Save As record {marker} ({e}); nothing was changed — remove the "
                                            f"record if this project was not being saved") from None
    outcome = "cleaned"
    if not os.path.exists(dest):
        if _is_valid_project(staging):
            os.replace(staging, dest)
            outcome = "rolled_forward"
        elif os.path.isdir(backup):
            os.replace(backup, dest)
            outcome = "rolled_back"
    if os.path.isdir(staging) and not same_path(staging, dest):
        shutil.rmtree(staging, ignore_errors=True)       # our own unfinished copy, never user data
    if os.path.isdir(backup):
        os.replace(backup, _replaced_name(dest))         # the replaced project is kept, not deleted
    os.remove(marker)
    _fsync_dir(parent)
    return outcome


class ProjectStore:
    """Open / Save / Save As of ``.dkpas`` bundles (see module docstring)."""

    # ---- open
    @staticmethod
    def open(path: str) -> Tuple[Session, str, List[AssetIssue]]:
        root = bundle_dir(path)
        if not os.path.exists(root) and os.path.isfile(_txn_path(root)):
            recover(root)
        if not os.path.exists(root):
            raise StoreError("not_found", f"project not found: {root}")
        if _is_link(root):
            raise StoreError("unsafe_path", f"project folder is a link: {root}")
        if not os.path.isdir(root) or not os.path.isfile(os.path.join(root, MANIFEST_NAME)):
            raise StoreError("not_a_project", f"no manifest.json in {root}")
        recover(root)
        try:
            session, _manifest = load_session(root)
        except RecursionError:
            raise StoreError("invalid_project", "project cannot be read: nested too deeply") from None
        except (ProjectIOError, KeyError, TypeError, ValueError, OSError) as e:
            # the documented refusals of the parser and the session schema (audit R1-11: anything else is a defect —
            # it is not dressed up as an invalid project, so the fuzzer and the user see it)
            raise StoreError("invalid_project", f"project cannot be read: {type(e).__name__}: {e}") from None
        bad = []
        for a in session.assets:
            try:
                check_rel_path(a.rel_path)
            except StoreError as e:
                bad.append(AssetIssue(a.id, str(a.rel_path), "unsafe_path", str(e)))
        if bad:
            raise StoreError("unsafe_path", "project refers to files outside the project", bad)
        return session, root, verify_assets(root, session)

    # ---- save
    @staticmethod
    def save(session: Session, current_root: Optional[str], dest: Optional[str] = None, *,
             replace: bool = False) -> SaveResult:
        """Save into ``dest`` (default: the current bundle). Same bundle -> in-place save; otherwise Save As.
        ``replace`` — the user confirmed replacing an existing *project* at ``dest``."""
        target = os.path.abspath(dest) if dest else (os.path.abspath(current_root) if current_root else None)
        if not target:
            raise StoreError("not_found", "project has no file yet: choose Save As")
        if not target.endswith(BUNDLE_SUFFIX):
            raise StoreError("unsafe_path", f"project folder must end with {BUNDLE_SUFFIX}: {target}")
        for a in session.assets:
            check_rel_path(a.rel_path)
        if current_root and same_path(current_root, target):
            return ProjectStore._save_in_place(session, target)
        return ProjectStore._save_as(session, current_root, target, replace)

    @staticmethod
    def _materialise_in_memory(session: Session, root: str, atomic: bool) -> List[str]:
        updated = []
        for a in session.assets:
            data = in_memory_bytes(a)
            if data is None:
                continue
            path = resolve(root, a.rel_path)
            (_write_atomic if atomic else _write_new)(path, data)
            a.sha256 = hashlib.sha256(data).hexdigest()
            a.size_bytes = len(data)
            updated.append(a.id)
        return updated

    @staticmethod
    def _save_in_place(session: Session, root: str) -> SaveResult:
        recover(root)
        if not os.path.isdir(root):
            raise StoreError("not_found", f"project folder is gone: {root}")
        issues = verify_assets(root, session)
        if issues:
            raise StoreError("missing_asset" if any(i.problem == "missing" for i in issues) else "hash_mismatch",
                             "project assets are missing or changed; nothing was saved", issues)
        try:
            updated = ProjectStore._materialise_in_memory(session, root, atomic=True)
            sha = save_session(root, session, overwrite=True)
        except OSError as e:
            raise StoreError("io", f"project not saved (previous version kept): {e}") from e
        return SaveResult(root, "save", sha, len(session.assets), None, updated)

    @staticmethod
    def _save_as(session: Session, src_root: Optional[str], dest: str, replace: bool) -> SaveResult:
        parent, name = os.path.split(dest)
        if os.path.lexists(parent) and not os.path.isdir(parent):
            raise StoreError("not_found", f"not a folder: {parent}")
        try:
            ensure_dir(parent)          # new folders only; nothing existing is touched
        except OSError as e:
            raise StoreError("io", f"folder cannot be created: {parent}: {e}") from None
        recover(dest)
        existed = os.path.lexists(dest)
        if existed:
            if not replace:
                raise StoreError("exists", f"destination exists: {dest}")
            if not _is_valid_project(dest):
                raise StoreError("not_a_project", f"destination is not a DKP Audio Studio project; it is not "
                                                  f"replaced: {dest}")
        if src_root and os.path.commonpath([os.path.normcase(os.path.realpath(src_root)),
                                            os.path.normcase(os.path.realpath(dest))]) == \
                os.path.normcase(os.path.realpath(dest)):
            raise StoreError("unsafe_path", "the current project is inside the destination folder")
        work = copy.deepcopy(session)
        stem = name[: -len(BUNDLE_SUFFIX)]
        staging = os.path.join(parent, f".{stem}.staging-{uuid.uuid4().hex[:8]}{BUNDLE_SUFFIX}")
        backup = os.path.join(parent, f".{stem}.backup-{uuid.uuid4().hex[:8]}{BUNDLE_SUFFIX}")
        os.mkdir(staging)
        try:
            for a, orig in zip(work.assets, session.assets):
                data = in_memory_bytes(orig)
                target = resolve(staging, a.rel_path)
                if data is not None:
                    _write_new(target, data)
                    a.sha256, a.size_bytes = hashlib.sha256(data).hexdigest(), len(data)
                    continue
                if not src_root:
                    raise StoreError("missing_asset", f"asset {a.id} has no source (project never saved)")
                _copy_verified(resolve(src_root, a.rel_path), target, a.sha256, a.size_bytes)
            sha = save_session(staging, work, overwrite=True)
            _fsync_dir(staging)
            with open(_txn_path(dest), "w", encoding="utf-8") as f:
                json.dump({"dest": name, "staging": os.path.basename(staging), "backup": os.path.basename(backup),
                           "started": time.time()}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:                              # disk full, permissions… — destination untouched
            shutil.rmtree(staging, ignore_errors=True)
            raise StoreError("io", f"project not saved (destination unchanged): {e}") from e
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        try:
            if existed:
                os.replace(dest, backup)
            try:
                os.replace(staging, dest)
            except BaseException:
                if existed and not os.path.exists(dest) and os.path.isdir(backup):
                    os.replace(backup, dest)                    # roll back: the old project is back in place
                raise
        except OSError as e:
            shutil.rmtree(staging, ignore_errors=True)
            if os.path.isfile(_txn_path(dest)):
                os.remove(_txn_path(dest))
            raise StoreError("io", f"project not saved (destination unchanged): {e}") from e
        kept = None
        if existed:
            kept = _replaced_name(dest)
            os.replace(backup, kept)
        os.remove(_txn_path(dest))
        _fsync_dir(parent)
        # the live session now refers to the written bytes (in-memory MIDI got real hashes)
        for a, w in zip(session.assets, work.assets):
            a.sha256, a.size_bytes = w.sha256, w.size_bytes
        return SaveResult(dest, "save_as", sha, len(work.assets), kept,
                          [a.id for a in session.assets if in_memory_bytes(a) is not None])


__all__ = ["AssetIssue", "ProjectStore", "SaveResult", "StoreError", "check_rel_path", "file_digest", "load_asset",
           "recover", "resolve", "same_path", "verify_assets"]
