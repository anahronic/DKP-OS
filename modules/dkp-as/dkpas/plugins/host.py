# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLAP / VST 3 plugins in their own processes (DKP-DEV-011-R1, stage D).

* ``scan(path)`` runs ``dkpas_plugin_host --scan`` in a separate process with a timeout: a plugin that crashes or
  hangs while being scanned is put in quarantine (``PluginRegistry``), never loaded into Audio Studio itself.
* ``PluginHostProcess`` is one running plugin instance: the audio stream is a mapped file (plugin_shm.h) that the
  engine's ``plugin`` graph node attaches to; control (parameters, state, editor, latency) is JSON lines over the
  process pipes with request ids and timeouts.
* ``PluginManager`` keeps one host per plugin device of the session across graph rebuilds, restores the saved
  state, reports crashes (the device becomes a silent "crashed" placeholder until restarted) and clones instances
  for offline export. A hung plugin (its audio thread stops: the host heartbeat in the mapped file stands still for
  ``HANG_SECONDS``) is stopped and reported the same way; the engine never waits for it (silence, counted misses).
* Control IPC is bounded: at most ``MAX_EVENTS`` plugin events are kept, a reply that arrives after its call timed
  out is dropped.

Security: a plugin is third-party native code. Inside DKP OS the host process inherits the module's isolated
sandbox (AppContainer / bubblewrap: no network, no access outside granted folders). Outside DKP OS (the standalone
window) a plugin runs only when the user explicitly trusts its file (``trusted``), because a process boundary is
crash isolation, not security (DEV-001 §12)."""
from __future__ import annotations

import atexit
import base64
import collections
import hashlib
import json
import mmap
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

MODULE = Path(__file__).resolve().parents[2]
SCAN_TIMEOUT = 60.0
READY_TIMEOUT = 60.0
CALL_TIMEOUT = 20.0
MAX_LINE = 96 << 20
HANG_SECONDS = 2.0          # host heartbeat standing still this long = the plugin hung
MAX_EVENTS = 256            # plugin events kept per instance (latency changes, parameter gestures)
BEAT_OFFSET = 56            # plugin_shm.h Header: magic[8], 7 x u32, (pad), req_seq, done_seq, host_beat


class PluginError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def host_exe() -> Optional[str]:
    explicit = os.environ.get("DKPAS_PLUGIN_HOST")
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    names = ("dkpas_plugin_host.exe",) if sys.platform == "win32" else ("dkpas_plugin_host",)
    for sub in ("", "Release", "RelWithDebInfo"):
        for n in names:
            p = MODULE / "native" / "build" / sub / n
            if p.is_file():
                return str(p)
    return None


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def sandboxed() -> bool:
    """True inside the DKP OS module sandbox (the plugin host inherits it)."""
    return bool(os.environ.get("DKP_MODULE_ID"))


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    p = Path(path)
    files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())   # .vst3 bundles are folders
    for f in files:
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def plugin_format(path: str) -> Optional[str]:
    low = path.lower().rstrip("/\\")
    if low.endswith(".clap"):
        return "clap"
    if low.endswith(".vst3"):
        return "vst3"
    return None


def scan(path: str, timeout: float = SCAN_TIMEOUT) -> Dict[str, Any]:
    """{"ok": bool, "plugins": [...], "error": str|None, "sha256": str} — in a separate process with a timeout."""
    exe = host_exe()
    if exe is None:
        raise PluginError("unavailable", "the plugin host is not built (modules/dkp-as/tools/build_native.py)")
    fmt = plugin_format(path)
    if fmt is None:
        return {"ok": False, "plugins": [], "error": "not a .clap or .vst3 plugin", "sha256": ""}
    sha = file_sha256(path)
    try:
        r = subprocess.run([exe, "--scan", path, "--format", fmt], capture_output=True, timeout=timeout,
                           creationflags=_flags())
    except subprocess.TimeoutExpired:
        return {"ok": False, "plugins": [], "error": f"scan timed out after {timeout:.0f} s (plugin hangs)", "sha256": sha}
    plugins, err = [], None
    for line in r.stdout.decode("utf-8", "replace").splitlines()[:4096]:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if "error" in d:
            err = str(d["error"])[:500]
        elif isinstance(d.get("id"), str):
            d["path"] = path
            plugins.append(d)
    if r.returncode not in (0, 3):
        err = f"the plugin crashed while being scanned (exit code {r.returncode})"
    return {"ok": bool(plugins) and r.returncode == 0, "plugins": plugins, "error": err, "sha256": sha}


class PluginRegistry:
    """Scanned plugins and quarantine, persisted as JSON. A changed file (other SHA-256) is rescanned; a plugin that
    crashed or hung during the scan stays in quarantine until the user rescans it explicitly."""

    def __init__(self, path: str):
        self.path = path
        self.data = {"plugins": {}, "quarantine": {}}
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                # only well-formed entries (fuzzing, audit 2 L2: "plugins": 5 failed every plugin command); a damaged
                # file is an empty registry — the plugins are found again by the next scan
                for key in ("plugins", "quarantine"):
                    part = d.get(key, {})
                    self.data[key] = {k: v for k, v in part.items() if isinstance(k, str) and isinstance(v, dict)} \
                        if isinstance(part, dict) else {}
        except (OSError, ValueError, RecursionError):
            pass

    def save(self) -> None:
        tmp = self.path + ".tmp"
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def scan_paths(self, paths: List[str], force: bool = False) -> Dict[str, Any]:
        found, failed = [], []
        for p in paths:
            if os.path.isdir(p) and plugin_format(p) is None:
                cands = [os.path.join(dp, d) for dp, dirs, files in os.walk(p) for d in dirs if d.lower().endswith(".vst3")]
                cands += [os.path.join(dp, f) for dp, dirs, files in os.walk(p) for f in files if f.lower().endswith(".clap")]
            else:
                cands = [p]
            for c in cands:
                q = self.data["quarantine"].get(c)
                if q and not force:
                    failed.append({"path": c, "error": "quarantined: " + q.get("error", "")})
                    continue
                res = scan(c)
                if res["ok"]:
                    self.data["quarantine"].pop(c, None)
                    for pl in res["plugins"]:
                        key = f"{pl['format']}:{pl['id']}"
                        self.data["plugins"][key] = {**pl, "sha256": res["sha256"]}
                        found.append(key)
                else:
                    self.data["quarantine"][c] = {"error": res["error"], "sha256": res["sha256"]}
                    failed.append({"path": c, "error": res["error"]})
        self.save()
        return {"found": found, "failed": failed}

    def find(self, uid: str) -> Optional[Dict[str, Any]]:
        return self.data["plugins"].get(uid)


class PluginHostProcess:
    """One running plugin instance (its own process)."""

    def __init__(self, fmt: str, path: str, plugin_id: str, sample_rate: int, block: int, workdir: str,
                 trusted: bool = False):
        if not sandboxed() and not trusted:
            raise PluginError("permission_denied", "plugins run outside the DKP OS sandbox only when the user "
                                                   "trusts the plugin file")
        exe = host_exe()
        if exe is None:
            raise PluginError("unavailable", "the plugin host is not built")
        os.makedirs(workdir, exist_ok=True)
        self.shm = os.path.join(workdir, f"plugin-{uuid.uuid4().hex}.shm")
        self.fmt, self.path, self.plugin_id = fmt, path, plugin_id
        self.sample_rate, self.block = int(sample_rate), int(block)
        self._next = 1
        self._replies: Dict[int, Dict[str, Any]] = {}
        self._waiting: set = set()          # request ids still waited for; a late reply is dropped
        self._cv = threading.Condition()
        self.events: collections.deque = collections.deque(maxlen=MAX_EVENTS)
        self._beat_map: Optional[mmap.mmap] = None
        self._beat_lock = threading.Lock()
        self.on_event: Optional[Callable[[Dict[str, Any]], None]] = None
        self.proc = subprocess.Popen([exe, "--run", "--format", fmt, "--path", path, "--id", plugin_id, "--shm", self.shm,
                                      "--sr", str(self.sample_rate), "--block", str(self.block)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=_flags())
        self.info: Dict[str, Any] = {}
        ready = self._read_ready()
        if not ready or not ready.get("ready"):
            self.kill()
            raise PluginError("failed", f"the plugin did not start: {(ready or {}).get('error', 'no answer')}")
        self.info = ready
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_ready(self) -> Optional[Dict[str, Any]]:
        box: Dict[str, Any] = {}

        def rd():
            box["line"] = self.proc.stdout.readline(MAX_LINE)
        t = threading.Thread(target=rd, daemon=True)
        t.start()
        t.join(READY_TIMEOUT)
        try:
            return json.loads(box.get("line") or b"null")
        except ValueError:
            return None

    def _read_loop(self) -> None:
        for raw in iter(lambda: self.proc.stdout.readline(MAX_LINE), b""):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "event" in msg:
                self.events.append(msg)
                if msg.get("event") == "latency":
                    self.info["latency"] = int(msg.get("latency", 0))
                if self.on_event:
                    try:
                        self.on_event(msg)
                    except Exception:
                        pass
                continue
            rid = msg.get("id")
            if isinstance(rid, int):
                with self._cv:
                    if rid in self._waiting:
                        self._replies[rid] = msg
                        self._cv.notify_all()
        with self._cv:
            self._cv.notify_all()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def call(self, cmd: str, timeout: float = CALL_TIMEOUT, **params) -> Dict[str, Any]:
        if not self.alive:
            raise PluginError("crashed", f"the plugin process is not running (exit code {self.proc.poll()})")
        with self._cv:
            rid = self._next
            self._next += 1
            self._waiting.add(rid)
        line = json.dumps({"id": rid, "cmd": cmd, **params}, separators=(",", ":")) + "\n"
        try:
            try:
                self.proc.stdin.write(line.encode())
                self.proc.stdin.flush()
            except OSError:
                raise PluginError("crashed", "the plugin process closed its input") from None
            deadline = time.monotonic() + timeout
            with self._cv:
                while rid not in self._replies:
                    left = deadline - time.monotonic()
                    if left <= 0 or not self.alive:
                        raise PluginError("crashed" if not self.alive else "timeout",
                                          f"no answer from the plugin to {cmd!r}")
                    self._cv.wait(min(left, 0.2))
                msg = self._replies.pop(rid)
        finally:
            with self._cv:
                self._waiting.discard(rid)
                self._replies.pop(rid, None)
        if not msg.get("ok"):
            raise PluginError("refused", str(msg.get("error", "refused")))
        return msg

    def params(self) -> List[Dict[str, Any]]:
        return list(self.call("params").get("params", []))

    def set_param(self, pid: int, value: float) -> None:
        self.call("set_param", param=int(pid), value=float(value))

    def get_state(self) -> Optional[str]:
        try:
            return str(self.call("get_state").get("data", ""))
        except PluginError as e:
            if e.code == "refused":
                return None
            raise

    def set_state(self, b64: str) -> None:
        base64.b64decode(b64, validate=True)
        self.call("set_state", data=b64)

    def gui_show(self) -> Dict[str, Any]:
        return self.call("gui_show")

    def gui_hide(self) -> None:
        self.call("gui_hide")

    def stop(self, timeout: float = 5.0) -> None:
        if self.alive:
            try:
                self.proc.stdin.write(b'{"cmd":"stop"}\n')
                self.proc.stdin.flush()
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.kill()
        self._unlink()

    def kill(self) -> None:
        try:
            self.proc.kill()
            self.proc.wait(timeout=5.0)
        except Exception:
            pass
        self._unlink()

    def beat(self) -> Optional[int]:
        """The host heartbeat (its audio thread counts every loop), read from the mapped file; None when the
        file cannot be read."""
        with self._beat_lock:
            if self._beat_map is None:
                try:
                    with open(self.shm, "rb") as f:
                        self._beat_map = mmap.mmap(f.fileno(), BEAT_OFFSET + 8, access=mmap.ACCESS_READ)
                except (OSError, ValueError):
                    return None
            return struct.unpack_from("<Q", self._beat_map, BEAT_OFFSET)[0]

    def _unlink(self) -> None:
        with self._beat_lock:
            if self._beat_map is not None:
                self._beat_map.close()
                self._beat_map = None
        _remove_shm(self.shm)


# Windows: the mapped file of a stopped instance cannot be deleted while a graph of the engine still maps it (the
# graph is released after the next swap); such files are removed by the next watchdog pass or ``close``.
_PENDING: set = set()
_PENDING_LOCK = threading.Lock()


def _remove_shm(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except OSError:
        with _PENDING_LOCK:
            _PENDING.add(path)
        return
    with _PENDING_LOCK:
        _PENDING.discard(path)


def _at_exit() -> None:
    remove_pending_files()


atexit.register(_at_exit)


def sweep_stale_streams(workdir: str) -> int:
    """Shared-memory files of plugin instances of an earlier module process (killed: its files stay; audit R1-13).
    Called once per module process before its first plugin starts, only for the module's own folder. Only regular
    files named like ours are removed (never followed links); a file still mapped elsewhere stays (Windows)."""
    import re
    import stat as _stat
    n = 0
    try:
        names = os.listdir(workdir)
    except OSError:
        return 0
    for name in names:
        if not re.fullmatch(r"plugin-[0-9a-f]{32}\.shm", name):
            continue
        path = os.path.join(workdir, name)
        try:
            if not _stat.S_ISREG(os.lstat(path).st_mode):
                continue
            os.remove(path)
            n += 1
        except OSError:
            continue
    return n


def remove_pending_files() -> int:
    """Retry deleting mapped files of stopped instances; returns how many are still in use."""
    with _PENDING_LOCK:
        paths = list(_PENDING)
    for p in paths:
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
        except OSError:
            continue
        with _PENDING_LOCK:
            _PENDING.discard(p)
    with _PENDING_LOCK:
        return len(_PENDING)


@dataclass
class ManagedPlugin:
    device_id: str
    fmt: str
    path: str
    plugin_id: str
    host: Optional[PluginHostProcess] = None
    crashed: Optional[str] = None
    params: List[Dict[str, Any]] = field(default_factory=list)


class PluginManager:
    """Plugin hosts of one session (one per plugin device), kept across graph rebuilds."""

    def __init__(self, workdir: Optional[str] = None, trusted: Optional[set] = None,
                 on_crash: Optional[Callable[[str, str], None]] = None, hang_seconds: float = HANG_SECONDS):
        self.workdir = workdir or tempfile.mkdtemp(prefix="dkpas-plugins-")
        self.trusted = set(trusted or ())
        self.on_crash = on_crash
        self.hang_seconds = float(hang_seconds)
        self.instances: Dict[str, ManagedPlugin] = {}
        self._beats: Dict[int, tuple] = {}          # id(host) -> (last beat, when it last moved)
        self._lock = threading.Lock()
        self._watch = threading.Thread(target=self._watchdog, daemon=True)
        self._stop = threading.Event()
        self._watch.start()

    def _is_trusted(self, path: str) -> bool:
        return sandboxed() or os.path.realpath(path) in {os.path.realpath(t) for t in self.trusted}

    def ensure(self, device_id: str, fmt: str, path: str, plugin_id: str, sample_rate: int, block: int,
               state_b64: Optional[str] = None) -> ManagedPlugin:
        with self._lock:
            m = self.instances.get(device_id)
            if m and m.host and m.host.alive and (m.fmt, m.path, m.plugin_id) == (fmt, path, plugin_id) and \
                    (m.host.sample_rate, m.host.block) == (int(sample_rate), int(block)):
                return m
            if m and m.host:
                m.host.stop()
            m = ManagedPlugin(device_id, fmt, path, plugin_id)
            self.instances[device_id] = m
        host = PluginHostProcess(fmt, path, plugin_id, sample_rate, block, self.workdir,
                                 trusted=self._is_trusted(path))
        if state_b64:
            try:
                host.set_state(state_b64)
            except PluginError as e:
                host.kill()
                raise PluginError("state", f"the plugin refused its saved state: {e}") from None
        m.host = host
        m.crashed = None
        try:
            m.params = host.params()
        except PluginError:
            m.params = []
        return m

    def clone(self, device_id: str) -> PluginHostProcess:
        """A separate instance with the same state (offline export never shares a live instance)."""
        m = self.instances[device_id]
        if not m.host or not m.host.alive:
            raise PluginError("crashed", f"plugin {device_id} is not running")
        state = m.host.get_state()
        h = PluginHostProcess(m.fmt, m.path, m.plugin_id, m.host.sample_rate, m.host.block, self.workdir,
                              trusted=self._is_trusted(m.path))
        if state:
            h.set_state(state)
        return h

    def state(self, device_id: str) -> Optional[str]:
        m = self.instances.get(device_id)
        if not m or not m.host or not m.host.alive:
            return None
        return m.host.get_state()

    def release_unused(self, keep: set) -> None:
        with self._lock:
            gone = [k for k in self.instances if k not in keep]
            items = [self.instances.pop(k) for k in gone]
        for m in items:
            if m.host:
                m.host.stop()

    def close(self) -> None:
        self._stop.set()
        self.release_unused(set())
        remove_pending_files()

    def _watchdog(self) -> None:
        while not self._stop.wait(0.1):
            self.check()
            if _PENDING:
                remove_pending_files()

    def check(self) -> None:
        """One watchdog pass: an ended host process is a crash; a running one whose heartbeat stands still for
        ``hang_seconds`` is hung — it is stopped and reported as a crash (silent until restarted)."""
        with self._lock:
            items = list(self.instances.values())
        now = time.monotonic()
        live = set()
        for m in items:
            h = m.host
            if h is None or m.crashed is not None:
                continue
            live.add(id(h))
            if not h.alive:
                why = f"the plugin process ended (exit code {h.proc.poll()})"
            else:
                b = h.beat()
                last = self._beats.get(id(h))
                if b is None or last is None or b != last[0]:
                    self._beats[id(h)] = (b, now)
                    continue
                if now - last[1] < self.hang_seconds:
                    continue
                why = f"the plugin stopped responding for {now - last[1]:.1f} s and was stopped"
                h.kill()
            m.crashed = why
            self._beats.pop(id(h), None)
            if self.on_crash:
                try:
                    self.on_crash(m.device_id, why)
                except Exception:
                    pass
        for k in [k for k in self._beats if k not in live]:
            self._beats.pop(k, None)


__all__ = ["ManagedPlugin", "PluginError", "PluginHostProcess", "PluginManager", "PluginRegistry", "file_sha256",
           "host_exe", "plugin_format", "remove_pending_files", "sandboxed", "scan", "sweep_stale_streams"]
