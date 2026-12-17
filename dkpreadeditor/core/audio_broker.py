# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Служба звуковых устройств DKP OS для модулей в песочнице (DKP-DEV-011-R1, этап B).

Модуль в песочнице isolated не открывает звуковую карту сам. По запросу ``audio.open`` DKP OS запускает
доверенный брокер ``dkp_audio_broker`` (нативный процесс DKP OS вне песочницы: только ввод-вывод звука, без
загрузки кода модуля и плагинов, без сети) и отдаёт модулю путь к кольцевому файлу в его каталоге данных;
движок модуля обменивается с брокером звуком через этот файл. Правила:

* воспроизведение — только при одобренном пользователем праве ``audio.playback``, запись (микрофон, входы,
  loopback) — только при ``audio.record``; каждое открытие и закрытие — запись в журнал аудита DKP OS
  (без звука); ошибка журнала — отказ (fail closed);
* не больше ``MAX_STREAMS`` потоков на модуль; брокер останавливается по ``audio.close``, при отключении или
  падении модуля и при выходе DKP OS (брокер завершается, когда закрывается его stdin);
* брокер — файл из дерева DKP OS, недоступного модулю на запись; перед запуском его SHA-256 записывается в
  аудит, чтобы было видно, какой именно бинарный файл получил доступ к устройству.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from . import safefile

from .api import ContractError

MAX_STREAMS = 2
READY_TIMEOUT = 15.0
LIST_TIMEOUT = 20.0
ID_RE_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789:+-")
REPO = Path(__file__).resolve().parents[2]


def test_clock() -> bool:
    """Испытательный такт брокера вместо звуковой карты: только по переменной окружения процесса DKP OS (её
    задают тесты DKP OS; модуль в песочнице не может её изменить). Устройство в этом режиме — "test-clock"."""
    return os.environ.get("DKP_AUDIO_TEST_CLOCK") == "1"


def broker_path() -> Path | None:
    """Бинарный файл брокера: DKP_AUDIO_BROKER (только для тестов DKP OS) или сборка в дереве DKP OS."""
    explicit = os.environ.get("DKP_AUDIO_BROKER")
    if explicit:
        return Path(explicit) if Path(explicit).is_file() else None
    names = ("dkp_audio_broker.exe", "dkp_audio_broker") if sys.platform == "win32" else ("dkp_audio_broker",)
    base = REPO / "modules" / "dkp-as" / "native" / "build" / "audio_broker"
    for sub in ("", "Release", "RelWithDebInfo"):
        for n in names:
            p = base / sub / n
            if p.is_file():
                return p
    return None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _valid_id(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 200 and set(value) <= ID_RE_CHARS


class AudioService:
    """Потоки звука одного модуля (``ProcessModule``)."""

    def __init__(self, module_id: str, principal: str, granted, state_dir: Path, *, audit=None, log=None):
        self.module_id, self.principal = module_id, principal
        self.granted = list(granted or [])
        self.state_dir = Path(state_dir)
        self.audit, self.log = audit, log
        self._streams: dict[str, tuple[subprocess.Popen, Path, dict]] = {}
        self._lock = threading.Lock()
        self.swept = self.sweep_stale()

    def stream_folder(self) -> Path:
        """``state_dir/audio`` as a real folder. The module can write there: a link it put in place of the folder goes
        (its target is not touched) and a real folder takes its place; the broker then creates the ring inside it
        exclusively and without following links (audit 2, L4)."""
        folder = self.state_dir / "audio"
        if safefile.is_link(folder):
            try:
                os.rmdir(folder)            # a junction or a link to a folder: removed without its target
            except OSError:
                os.unlink(folder)
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def sweep_stale(self) -> int:
        """Кольцевые файлы потоков, оставшиеся после аварийного завершения DKP OS (до ~49 МБ каждый; аудит R1-13):
        при запуске модуля потоков у него ещё нет, поэтому всё ``audio/<id>.ring`` — остатки. Удаляются только
        обычные файлы с именем потока (ссылки и прочее, что мог положить модуль, не трогаются; по ссылкам не
        переходим); файл, который ещё держит процесс, Windows удалить не даст — он остаётся до следующего раза."""
        import re
        import stat as _stat
        folder = self.state_dir / "audio"
        n = 0
        if safefile.is_link(folder):                 # never into a link the module put there (audit 2, L4)
            return 0
        try:
            names = os.listdir(folder)
        except OSError:
            return 0
        for name in names:
            if not re.fullmatch(r"[0-9a-f]{32}\.ring", name):
                continue
            p = folder / name
            try:
                if not _stat.S_ISREG(os.lstat(p).st_mode):
                    continue
                os.remove(p)
                n += 1
            except OSError:
                continue
        return n

    def _has(self, need: str) -> bool:
        return any(p.split(":", 1)[0] == need for p in self.granted)

    def _record(self, action: str, resource: str, **extra) -> None:
        if self.audit is None:
            return
        try:
            self.audit.record(self.principal, action, resource, "allow", **extra)
        except Exception:
            raise ContractError("unavailable", "журнал аудита недоступен — устройство не открыто") from None

    # ------------------------------------------------------------------ запросы модуля
    def handle(self, method: str, params: dict):
        if method == "audio.devices":
            return self.devices()
        if method == "audio.open":
            return self.open(params)
        if method == "audio.close":
            return self.close(params)
        if method == "audio.status":
            return self.status(params)
        raise ContractError("unavailable", f"служба хоста {method} модулю не предоставляется")

    def devices(self) -> dict:
        if not (self._has("audio.playback") or self._has("audio.record")):
            raise ContractError("permission_denied", "модулю не одобрены права audio.playback / audio.record")
        exe = broker_path()
        if exe is None:
            raise ContractError("unavailable", "брокер звуковых устройств DKP OS не собран "
                                               "(modules/dkp-as/tools/build_native.py)")
        if test_clock():
            out = []
            if self._has("audio.playback"):
                out.append({"id": "test-clock", "name": "DKP test clock (not a sound card)", "input": False,
                            "output": True, "default": True, "backend": "test"})
            if self._has("audio.record"):
                out.append({"id": "test-clock", "name": "DKP test clock (not a sound card)", "input": True,
                            "output": False, "default": True, "backend": "test"})
            return {"devices": out}
        try:
            r = subprocess.run([str(exe), "--list"], capture_output=True, timeout=LIST_TIMEOUT, creationflags=_flags())
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ContractError("unavailable", f"брокер не ответил: {type(e).__name__}") from None
        out = []
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict) or not _valid_id(d.get("id")):
                continue
            if d.get("input") and not self._has("audio.record"):
                continue                               # входы видит только модуль с правом записи
            if d.get("output") and not self._has("audio.playback"):
                continue
            out.append({k: d.get(k) for k in ("id", "name", "input", "output", "default", "backend")})
        return {"devices": out}

    def open(self, params: dict) -> dict:
        play, rec = params.get("playback") or "", params.get("record") or ""
        if not play and not rec:
            raise ContractError("invalid_params", "audio.open: нужен playback и/или record")
        for v in (play, rec):
            if v and not _valid_id(v):
                raise ContractError("invalid_params", "audio.open: идентификатор устройства")
        if play and not self._has("audio.playback"):
            raise ContractError("permission_denied", "модулю не одобрено право audio.playback")
        if rec and not self._has("audio.record"):
            raise ContractError("permission_denied", "модулю не одобрено право audio.record")
        sr, ch, period = params.get("sample_rate", 48000), params.get("channels", 2), params.get("period", 256)
        for name, v, lo, hi in (("sample_rate", sr, 8000, 384000), ("channels", ch, 1, 8), ("period", period, 16, 8192)):
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ContractError("invalid_params", f"audio.open: {name}")
        exe = broker_path()
        if exe is None:
            raise ContractError("unavailable", "брокер звуковых устройств DKP OS не собран")
        with self._lock:
            if len(self._streams) >= MAX_STREAMS:
                raise ContractError("busy", f"у модуля уже {MAX_STREAMS} потока звука")
            sid = uuid.uuid4().hex
            ring = self.stream_folder() / f"{sid}.ring"
            capacity = max(2 * sr, 8 * period)          # 2 s: a recording survives load spikes of the engine
            self._record("module.audio.open", f"audio:{play or '-'}|{rec or '-'}", module=self.module_id,
                         playback=play, record=rec, sample_rate=sr, channels=ch, broker_sha256=_sha256(exe))
            argv = [str(exe), "--ring", str(ring), "--sr", str(sr), "--ch", str(ch), "--period", str(period),
                    "--capacity", str(capacity)]
            if play:
                argv += ["--play", play]
            if rec:
                argv += ["--rec", rec]
            if test_clock():
                if (play and play != "test-clock") or (rec and rec != "test-clock"):
                    raise ContractError("not_found", "в режиме испытательного такта устройство — только test-clock")
                argv.append("--test-null")
            try:
                p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=_flags())
            except OSError as e:
                raise ContractError("unavailable", f"брокер не запустился: {e}") from None
            line = self._read_ready(p)
            if line is None:
                rc = p.poll()
                self._kill(p)
                _unlink(ring)
                code = "not_found" if rc == 3 else "unavailable"
                raise ContractError(code, "устройство недоступно" if rc == 3 else "брокер не ответил")
            info = {"stream": sid, "ring": str(ring), "ring_rel": f"audio/{sid}.ring", "sample_rate": sr,
                    "channels": ch, "period": period, "playback": play, "record": rec}
            self._streams[sid] = (p, ring, info)
        if self.log is not None:
            self.log.append(f"info: звук открыт ({'вывод' if play else ''}{' и ' if play and rec else ''}"
                            f"{'запись' if rec else ''})")
        return dict(info)

    @staticmethod
    def _read_ready(p: subprocess.Popen):
        box = {}

        def rd():
            box["line"] = p.stdout.readline()
        t = threading.Thread(target=rd, daemon=True)
        t.start()
        t.join(READY_TIMEOUT)
        line = box.get("line")
        if not line or b'"ready":true' not in line:
            return None
        return line

    def close(self, params: dict) -> bool:
        sid = params.get("stream")
        with self._lock:
            entry = self._streams.pop(sid, None) if isinstance(sid, str) else None
        if entry is None:
            raise ContractError("not_found", "audio.close: нет такого потока")
        self._stop(*entry)
        return True

    def status(self, params: dict) -> dict:
        sid = params.get("stream")
        with self._lock:
            entry = self._streams.get(sid) if isinstance(sid, str) else None
        if entry is None:
            raise ContractError("not_found", "audio.status: нет такого потока")
        p, _ring, info = entry
        return {**info, "alive": p.poll() is None, "returncode": p.poll()}

    def close_all(self) -> None:
        with self._lock:
            entries, self._streams = list(self._streams.values()), {}
        for e in entries:
            self._stop(*e)

    def _stop(self, p: subprocess.Popen, ring: Path, info: dict) -> None:
        try:
            p.stdin.write(b"stop\n")
            p.stdin.flush()
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            self._kill(p)
        _unlink(ring)
        try:
            self._record("module.audio.close", f"audio:{info.get('playback') or '-'}|{info.get('record') or '-'}",
                         module=self.module_id)
        except ContractError:
            pass                                   # закрытие не отменяется из-за журнала

    @staticmethod
    def _kill(p: subprocess.Popen) -> None:
        try:
            p.kill()
            p.wait(timeout=5.0)
        except Exception:
            pass


def _unlink(path: Path) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
