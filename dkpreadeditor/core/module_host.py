# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Хост модулей в отдельном процессе (S-25 §11, KL-042; манифест ``"isolation": "out-of-process"``).

Модуль запускается в длительном сеансе песочницы уровня **isolated** (AppContainer, bubblewrap; без сети,
понижения уровня нет) через загрузчик ``module_boot.py``:

* код модуля — только на чтение; на запись — только его постоянный каталог данных (``storage`` модуля),
  право снимается при завершении сеанса; среда — интерпретатор DKP OS, окружение с нуля;
* команды модуля из ``dkp.hello`` регистрируются в реестре команд DKP OS **через порт модуля**
  (``ScopedCommands``: только в его пространстве имён) и исполняются вызовом в сеанс; команда, не объявленная
  модулем общей (``"shared": true``), выполняется только по действию пользователя — данные модуля агентам и
  другим подсистемам автоматически не открываются;
* события модуля (``dkp.event``) публикуются через его порт ``events`` (только в его пространстве);
  журнал модуля (``dkp.log``) — кольцевой буфер для диагностики;
* сети у модуля нет; служба хоста ``net.fetch`` загружает по HTTPS только с хостов, одобренных пользователем в
  правах ``net.connect:<хост>`` (``NetFetch``), — с аудитом и пределом объёма;
* секреты модуля (``secret.get``/``secret.set``) — в хранилище DKP OS (порт ``identity``, только ключи модуля)
  при одобренных правах ``secret.read``/``secret.write``; в каталоге модуля секреты не хранятся;
* звуковые устройства (``audio.devices``/``audio.open``/``audio.close``/``audio.status``, DKP-DEV-011-R1) — только
  через доверенный брокер DKP OS вне песочницы и только при одобренных правах ``audio.playback`` (вывод) и
  ``audio.record`` (микрофон, входы); звук идёт через кольцевой файл в каталоге данных модуля, открытие и
  закрытие — в аудите; при отключении или падении модуля брокер останавливается (``audio_broker``);
* ИИ (``ai.generate``, S-25 §8.4) — только через DKP OS: запрос идёт к локальному инференсу DKP-ACE (команда
  ``ace.generate``) при одобренном праве ``ai.generate``; материалы по умолчанию конфиденциальны и внешнему
  поставщику без отдельного права ``ai.external`` не передаются; ответ — с происхождением (поставщик, модель,
  seed); текст запроса и ответа в журнал не пишется;
* падение процесса или нарушение протокола — модуль снимается (команды, права), менеджер модулей переводит
  его в ``failed`` с диагностикой; DKP OS продолжает работу.

Код модуля в процесс DKP OS не загружается никогда.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import os
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from . import redaction
from .api import ContractError
from .audio_broker import AudioService
from .commands import Command, CommandError, Work
from .sandbox import ISOLATED, Limits, Profile, python_executable, python_runtime
from .sandbox_service import PROTOCOL

BOOT = Path(__file__).with_name("module_boot.py")
HELLO_TIMEOUT = 120.0
SHUTDOWN_TIMEOUT = 120.0    # модуль завершает запись и пишет автосохранение до ответа (аудит DKP-DEV-011-R1-2, L1)
CALL_TIMEOUT = 300.0
USER_CALLERS = frozenset({"ui", "shortcut", "palette", "system", "test"})   # доверенные контексты DKP OS
MODULE_COMMAND_PERMISSIONS = frozenset({"read", "write", "net"})
MAX_COMMANDS = 200
LOG_LINES = 200
DEFAULT_LIMITS = dict(wall_seconds=30 * 24 * 3600.0, memory_mb=4096, processes=64, output_bytes=32 * 1024 * 1024)


FETCH_MAX = 512 * 1024 * 1024       # предел одного ответа
FETCH_INLINE = 8 * 1024 * 1024      # до этого размера данные — сразу в ответе, иначе — по частям (net.read)
READ_CHUNK = 8 * 1024 * 1024
FETCH_TIMEOUT = 120.0
FETCH_UA = "DKP-OS-module-fetch/1"  # без сведений о пользователе и его проекте
AI_COMMAND = "ace.generate"         # локальный инференс DKP-ACE
AI_PROMPT_MAX = 200_000
AI_SYSTEM_MAX = 20_000


def allowed_hosts(granted) -> tuple:
    """Хосты из одобренных пользователем прав ``net.connect:<хост>`` (``*.домен`` — поддомены)."""
    out = []
    for p in granted:
        if isinstance(p, str) and p.startswith("net.connect:"):
            h = p.split(":", 1)[1].strip().lower().rstrip(".")
            if h:
                out.append(h)
    return tuple(out)


def host_allowed(host: str, allowed) -> bool:
    host = (host or "").lower().rstrip(".")
    return bool(host) and any(host == a or (a.startswith("*.") and host.endswith(a[1:])) for a in allowed)


class _RedirectGuard(urllib.request.HTTPRedirectHandler):
    """Перенаправление проверяется так же, как исходный адрес: на неодобренный хост оно не ведёт."""

    def __init__(self, check):
        super().__init__()
        self.check = check

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.check(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urllib_transport(url: str, headers: dict, timeout: float, check):
    opener = urllib.request.build_opener(_RedirectGuard(check))
    return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)  # noqa: S310 — check()


class NetFetch:
    """Служба хоста ``net.fetch`` для модуля без сети: DKP OS загружает по HTTPS только с хостов, одобренных
    пользователем (``net.connect:<хост>`` в правах модуля), с пределом объёма, проверкой перенаправлений и
    записью в аудит. Данные не кладутся в каталог модуля (там модуль мог бы подложить ссылку): они хранятся в
    личном временном каталоге DKP OS и передаются по каналу — сразу (до ``FETCH_INLINE``) или по частям
    (``net.read``/``net.close``)."""

    def __init__(self, module_id: str, principal: str, granted, *, audit=None, log=None, transport=None,
                 max_bytes: int = FETCH_MAX):
        self.module_id, self.principal = module_id, principal
        self.allowed = allowed_hosts(granted)
        self.audit, self.log = audit, log
        self.transport = transport or urllib_transport
        self.max_bytes = max_bytes
        self._files: dict[str, str] = {}
        self._dir: str | None = None
        self._lock = threading.Lock()

    def check(self, url: str) -> str:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ContractError("permission_denied", "модулю разрешена загрузка только по HTTPS")
        if parts.username or parts.password:
            raise ContractError("invalid_params", "учётные данные в адресе не передаются")
        if not host_allowed(parts.hostname, self.allowed):
            raise ContractError("permission_denied", f"хост {parts.hostname} не одобрен пользователем "
                                                     f"(право net.connect:{parts.hostname})")
        return parts.hostname

    def _private_dir(self) -> str:
        with self._lock:
            if self._dir is None or not os.path.isdir(self._dir):
                self._dir = tempfile.mkdtemp(prefix="dkp-modnet-")
            return self._dir

    def _record(self, host: str, url: str):
        if self.audit is None:
            return
        try:
            self.audit.record(self.principal, "module.net.fetch", f"net:{host}", "allow", url=url[:300])
        except Exception:
            raise ContractError("unavailable", "журнал аудита недоступен — загрузка отклонена") from None

    def fetch(self, params: dict) -> dict:
        url = params.get("url")
        if not isinstance(url, str) or len(url) > 4096:
            raise ContractError("invalid_params", "net.fetch: адрес")
        host = self.check(url)
        self._record(host, url)
        fd, path = tempfile.mkstemp(dir=self._private_dir(), suffix=".part")
        size, digest, final, status, ctype = 0, hashlib.sha256(), url, 200, ""
        try:
            with os.fdopen(fd, "wb") as f, self.transport(url, {"User-Agent": FETCH_UA, "Accept": "*/*"},
                                                          FETCH_TIMEOUT, self.check) as r:
                final = r.geturl() if hasattr(r, "geturl") else url
                self.check(final)
                status = int(getattr(r, "status", 200) or 200)
                headers = getattr(r, "headers", None)
                ctype = str(headers.get("Content-Type", "")) if headers is not None else ""
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise ContractError("budget_exceeded", f"ответ больше {self.max_bytes} байт")
                    digest.update(chunk)
                    f.write(chunk)
        except ContractError:
            _unlink(path)
            raise
        except urllib.error.HTTPError as e:
            _unlink(path)
            raise ContractError("failed", f"HTTP {e.code} от {host}") from None
        except (OSError, ValueError) as e:
            _unlink(path)
            raise ContractError("unavailable", f"{host}: {type(e).__name__}: {e}") from None
        result = {"size": size, "sha256": digest.hexdigest(), "status": status, "content_type": ctype[:200],
                  "url": final}
        if size <= FETCH_INLINE:
            with open(path, "rb") as f:
                result["data"] = base64.b64encode(f.read()).decode("ascii")
            _unlink(path)
        else:
            handle = uuid.uuid4().hex
            with self._lock:
                self._files[handle] = path
            result["handle"] = handle
        if self.log is not None:
            self.log.append(f"net: {host} {size} байт")
        return result

    def read(self, params: dict) -> dict:
        with self._lock:
            path = self._files.get(str(params.get("handle", "")))
        if path is None:
            raise ContractError("not_found", "net.read: неизвестный дескриптор")
        offset, length = params.get("offset", 0), params.get("length", READ_CHUNK)
        if not isinstance(offset, int) or not isinstance(length, int) or offset < 0 or not 0 < length <= READ_CHUNK:
            raise ContractError("invalid_params", "net.read: смещение и длина")
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read(length)
        return {"data": base64.b64encode(data).decode("ascii"), "eof": offset + len(data) >= os.path.getsize(path)}

    def close(self, params: dict) -> bool:
        with self._lock:
            path = self._files.pop(str(params.get("handle", "")), None)
        if path is not None:
            _unlink(path)
        return path is not None

    def close_all(self):
        with self._lock:
            paths, self._files = list(self._files.values()), {}
            d, self._dir = self._dir, None
        for p in paths:
            _unlink(p)
        if d:
            shutil.rmtree(d, ignore_errors=True)


def standard_plugin_dirs() -> tuple:
    """Существующие стандартные папки CLAP и VST3 этой системы."""
    import sys
    if sys.platform == "win32":
        common = os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")
        local = os.environ.get("LOCALAPPDATA", "")
        cands = [os.path.join(common, "CLAP"), os.path.join(common, "VST3")]
        if local:
            cands += [os.path.join(local, "Programs", "Common", "CLAP"),
                      os.path.join(local, "Programs", "Common", "VST3")]
    else:
        home = os.path.expanduser("~")
        cands = [os.path.join(home, ".clap"), "/usr/lib/clap", "/usr/local/lib/clap", os.path.join(home, ".vst3"),
                 "/usr/lib/vst3", "/usr/local/lib/vst3"]
    return tuple(p for p in cands if os.path.isdir(p))


def _unlink(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


class ProcessModule:
    """Запущенный модуль: сеанс песочницы, зарегистрированные команды, журнал. ``deactivate`` — штатная
    остановка (``PluginHandle`` снимает команды и права отдельно)."""

    def __init__(self, info, plugin, sandbox, *, state_dir: Path, on_exit=None, limits: dict | None = None):
        self.info, self.plugin, self.sandbox = info, plugin, sandbox
        self.id = info.id
        self.state_dir = Path(state_dir)
        self.on_exit = on_exit
        self.limits = dict(DEFAULT_LIMITS, **(limits or {}))
        self.service = None
        self.commands: list[str] = []
        self.log = collections.deque(maxlen=LOG_LINES)
        self.net = NetFetch(self.id, plugin.principal, info.granted, audit=getattr(sandbox, "audit", None),
                            log=self.log)
        # R1 (этап B): звуковые устройства — через брокер DKP OS, по правам audio.playback / audio.record
        self.audio = AudioService(self.id, plugin.principal, info.granted, self.state_dir,
                                  audit=getattr(sandbox, "audit", None), log=self.log)
        self._stopping = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ запуск
    def plugin_dirs(self) -> tuple:
        """R1 (этап D): с правом ``plugins.read`` модулю открыты на чтение стандартные папки звуковых плагинов
        CLAP и VST3 (системные и пользовательские); плагины исполняются в его же песочнице."""
        if not any(p.split(":", 1)[0] == "plugins.read" for p in self.info.granted):
            return ()
        return standard_plugin_dirs()

    def profile(self) -> Profile:
        env = (("DKP_MODULE_ID", self.id), ("DKP_MODULE_STATE", str(self.state_dir)),
               ("DKP_MODULE_PROTOCOL", PROTOCOL))
        dirs = self.plugin_dirs()
        if dirs:
            env += (("DKPAS_PLUGIN_DIRS", os.pathsep.join(dirs)),)
        return Profile(f"module:{self.id}", ISOLATED, Limits(**self.limits), runtime=python_runtime(),
                       read_only=(str(Path(self.info.path)),) + dirs, writable=(str(self.state_dir),),
                       inputs=((str(BOOT), BOOT.name),), env=env)

    def start(self) -> "ProcessModule":
        self.state_dir.mkdir(parents=True, exist_ok=True)
        entry = self.info.manifest["entry"]
        argv = [python_executable(), BOOT.name, str(Path(self.info.path)), entry]
        self.service = self.sandbox.start_service(
            self.profile(), argv, owner=self.plugin.principal, title=f"модуль {self.info.manifest.get('name', self.id)}",
            on_event=self._on_event, on_request=self._on_request, on_exit=self._exited)
        try:
            hello = self.service.call("dkp.hello", {"protocol": PROTOCOL, "module": self.id,
                                                    "granted": list(self.info.granted)}, timeout=HELLO_TIMEOUT)
            self._register(hello)
        except ContractError as e:
            self._stopping = True
            self.service.stop(grace=2.0)
            tail = self.service.stderr_tail(3000).strip()
            raise ContractError("failed", f"модуль не ответил на dkp.hello: {e.message or e.code}"
                                + (f"\n{tail}" if tail else "")) from None
        return self

    def _register(self, hello):
        if not isinstance(hello, dict) or hello.get("protocol") != PROTOCOL:
            raise ContractError("unsupported_contract", f"модуль не поддерживает протокол {PROTOCOL}")
        cmds = hello.get("commands") or []
        if not isinstance(cmds, list) or len(cmds) > MAX_COMMANDS:
            raise ContractError("invalid_params", "список команд модуля")
        port = self.plugin.services.commands
        if cmds and port is None:
            raise ContractError("permission_denied", "модулю не выдан порт commands")
        for spec in cmds:
            if not isinstance(spec, dict):
                raise ContractError("invalid_params", "описание команды модуля — не объект")
            cid = str(spec.get("id", ""))
            timeout = spec.get("timeout", CALL_TIMEOUT)
            timeout = float(timeout) if isinstance(timeout, (int, float)) and 0 < timeout <= 24 * 3600 else CALL_TIMEOUT
            shared = spec.get("shared") is True
            perms = spec.get("permissions") or ["read"]
            if not isinstance(perms, list) or not set(perms) <= MODULE_COMMAND_PERMISSIONS:
                raise ContractError("invalid_params", f"команда модуля {cid!r}: права — из "
                                                      f"{sorted(MODULE_COMMAND_PERMISSIONS)}")
            try:
                cmd = Command(id=cid, title=str(spec.get("title") or cid)[:200],
                              handler=self._handler(cid, timeout, shared),
                              description=str(spec.get("description") or "")[:2000],
                              params=spec.get("params") or {"type": "object"}, permissions=frozenset(perms),
                              category=str(spec.get("category") or self.info.manifest.get("name", self.id))[:100],
                              cancellable=True, side_effects=f"модуль {self.id} (песочница isolated)"
                              + ("" if shared else "; только по действию пользователя"))
            except (ValueError, TypeError) as e:
                raise ContractError("invalid_params", f"команда модуля {cid!r}: {e}") from None
            port.register(cmd)           # только в пространстве имён модуля
            self.commands.append(cid)

    def _handler(self, cid: str, timeout: float, shared: bool = False):
        """Команда модуля — длительная часть (``Work``): вызов в сеанс идёт в фоновом потоке планировщика, не
        в потоке интерфейса. Код ошибки модуля сохраняется там, где он есть у ошибок команд.

        Данные модуля другим подсистемам автоматически не открываются (S-25 §8.1): команда, которую модуль не
        объявил общей (``"shared": true``), выполняется только по действию пользователя (интерфейс, клавиши,
        палитра, служебные действия DKP OS); агентам, другим модулям и сценариям — отказ."""
        def call(tctx, params):
            if self.service is None or not self.service.alive:
                raise CommandError("failed", f"модуль {self.id} не запущен", cid)
            try:
                return self.service.call(cid, params, timeout=timeout, token=getattr(tctx, "token", None))
            except ContractError as e:
                d = e.details if isinstance(e.details, dict) else {}
                if not d.get("remote"):
                    # тайм-аут, закрытый канал, процесс завершился — решение DKP OS, не отказ модуля (аудит R1-2, L5)
                    code = e.code if e.code in CommandError.CODES else "failed"
                    raise CommandError(code, e.message or e.code, cid, details={"dkp_code": e.code}) from None
                # модуль сообщил код уровня команд (контекст недоступен, бюджет) — он и передаётся; иначе код контракта
                remote = d.get("command_code")
                code = remote if remote in CommandError.CODES else (e.code if e.code in CommandError.CODES else "failed")
                raise CommandError(code, e.message or e.code, cid, details={"module_code": remote or e.code}) from None

        def run(ctx, params):
            caller = getattr(ctx, "caller", None)
            if not shared and getattr(caller, "kind", None) not in USER_CALLERS:
                raise CommandError("permission_denied", f"команда модуля {self.id} выполняется только по действию "
                                                        "пользователя", cid)
            p = dict(params or {})
            return Work(run=lambda tctx: call(tctx, p), title=cid)
        return run

    # ------------------------------------------------------------------ сообщения модуля
    def _on_event(self, method: str, params: dict):
        if method == "dkp.log":
            level = str(params.get("level", "info"))[:10]
            self.log.append(f"{level}: " + redaction.scrub(str(params.get("text", "")))[:4000])
        elif method == "dkp.event":
            events = self.plugin.services.events
            ns = self.info.manifest.get("namespaces", {}).get("events")
            name = str(params.get("name", ""))
            data = params.get("data")
            if events is None or not ns or not isinstance(data, dict):
                return
            try:
                events.publish(name if name.startswith(ns + ".") else f"{ns}.{name}", data)
            except ContractError:
                self.log.append(f"warning: событие {name!r} отклонено")

    def _on_request(self, method: str, params: dict):
        if method == "net.fetch":
            return self.net.fetch(params)
        if method == "net.read":
            return self.net.read(params)
        if method == "net.close":
            return self.net.close(params)
        if method in ("secret.get", "secret.set"):
            return self._secret(method, params)
        if method == "ai.generate":
            return self._ai(params)
        if method.startswith("audio."):
            return self.audio.handle(method, params if isinstance(params, dict) else {})
        raise ContractError("unavailable", f"служба хоста {method} модулю не предоставляется")

    def _granted(self, need: str) -> bool:
        return any(p.split(":", 1)[0] == need for p in self.info.granted)

    def _ai(self, params: dict) -> dict:
        """ИИ через DKP OS (S-25 §8.4, COURT-F15). Только при одобренном праве ``ai.generate``; поставщик —
        локальный инференс DKP-ACE (``ace.generate``, движки на этом компьютере). ``confidential`` по умолчанию
        истинно: внешнему поставщику такие материалы передаются только при отдельном праве ``ai.external``
        (поставщик проверяет это до отправки). В журнал — поставщик, модель и объём, без текста."""
        if not self._granted("ai.generate"):
            raise ContractError("permission_denied", "модулю не одобрено право ai.generate")
        port = self.plugin.services.commands
        if port is None or port.get(AI_COMMAND) is None:
            raise ContractError("unavailable", "локальный ИИ DKP OS недоступен: подсистема DKP-ACE не включена")
        prompt, system = params.get("prompt"), params.get("system", "")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > AI_PROMPT_MAX:
            raise ContractError("invalid_params", f"ai.generate: prompt — непустая строка до {AI_PROMPT_MAX}")
        if not isinstance(system, str) or len(system) > AI_SYSTEM_MAX:
            raise ContractError("invalid_params", f"ai.generate: system — строка до {AI_SYSTEM_MAX}")
        request = {"prompt": prompt, "system": system}
        for key, kind in (("max_tokens", int), ("temperature", (int, float)), ("seed", int)):
            value = params.get(key)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, kind):
                raise ContractError("invalid_params", f"ai.generate: {key}")
            request[key] = value
        confidential = params.get("confidential", True) is not False
        request["allow_external"] = (not confidential) or self._granted("ai.external")
        try:
            result = port.execute(AI_COMMAND, request)
        except CommandError as e:
            code = e.code if e.code in ("permission_denied", "invalid_params", "cancelled") else "unavailable"
            raise ContractError(code, f"локальный ИИ: {e.message}"[:300]) from None
        if not isinstance(result, dict) or not isinstance(result.get("answer"), str):
            raise ContractError("failed", "локальный ИИ вернул ответ в неизвестном виде")
        provenance = result.get("provenance") if isinstance(result.get("provenance"), dict) else {}
        provenance = {k: v for k, v in provenance.items() if isinstance(v, (str, int, float, bool, type(None)))}
        audit = getattr(self.sandbox, "audit", None)
        if audit is not None:
            try:
                audit.record(self.plugin.principal, "module.ai.generate", f"ai:{provenance.get('provider', '?')}",
                             "allow", model=str(provenance.get("model", ""))[:100],
                             external=bool(provenance.get("external")), confidential=confidential,
                             prompt_chars=len(prompt), answer_chars=len(result["answer"]))
            except Exception:
                raise ContractError("unavailable", "журнал аудита недоступен — ответ ИИ не выдан") from None
        return {"answer": result["answer"], "provenance": provenance, "cancelled": bool(result.get("cancelled"))}

    def _secret(self, method: str, params: dict):
        """Секреты модуля в хранилище DKP OS (порт ``identity``): только ключи его пространства и только при
        одобренном пользователем праве ``secret.read`` (чтение) или ``secret.write`` (запись). Неизвестное
        состояние хранилища — ``unavailable``, не «нет значения» (QA-002-002-R1)."""
        need = "secret.read" if method == "secret.get" else "secret.write"
        port = self.plugin.services.identity
        if port is None or not self._granted(need):
            raise ContractError("permission_denied", f"модулю не одобрено право {need}")
        name = params.get("name")
        if not isinstance(name, str) or not name or len(name) > 200:
            raise ContractError("invalid_params", f"{method}: имя секрета")
        if method == "secret.get":
            return {"value": port.get(name)}
        value = params.get("value")
        if not isinstance(value, str) or not value:
            raise ContractError("invalid_params", "secret.set: значение — непустая строка")
        port.set(name, value)
        return True

    def _exited(self, status: str, reason: str):
        self.net.close_all()
        self.audio.close_all()                  # падение модуля освобождает его звуковые устройства
        if self._stopping:
            return
        tail = self.service.stderr_tail(3000).strip() if self.service is not None else ""
        if self.on_exit is not None:
            self.on_exit(status, (reason or f"процесс модуля завершился ({status})") + (f"\n{tail}" if tail else ""))

    # ------------------------------------------------------------------ остановка и диагностика
    def deactivate(self):
        with self._lock:
            if self._stopping and (self.service is None or not self.service.alive):
                return
            self._stopping = True
        if self.service is not None and self.service.alive:
            try:
                self.service.call("dkp.shutdown", timeout=SHUTDOWN_TIMEOUT)
            except ContractError:
                pass
            self.service.stop(grace=5.0, reason="модуль отключён")
        self.net.close_all()
        self.audio.close_all()

    def diagnostics(self) -> dict:
        svc = self.service
        return {"session": svc.describe() if svc is not None else None, "commands": list(self.commands),
                "log": list(self.log), "stderr": svc.stderr_tail(4000) if svc is not None else "",
                "state_dir": str(self.state_dir)}


class ProcessModuleHost:
    """Фабрика модулей в отдельном процессе для ``ModuleManager`` (``process_host=``)."""

    def __init__(self, sandbox, *, limits: dict | None = None):
        self.sandbox = sandbox
        self.limits = limits

    def start(self, info, plugin, on_exit=None) -> ProcessModule:
        if self.sandbox is None:
            raise ContractError("unavailable", "Sandbox Manager не подключён")
        storage = plugin.services.storage
        if storage is None:
            raise ContractError("unsupported_contract", "модулю в отдельном процессе нужен порт storage "
                                                        "(постоянный каталог данных)")
        state = Path(storage.data_dir())
        if state_dir_inside(info.path, str(state)) or state_dir_inside(str(state), info.path):
            raise ContractError("invalid_params", "каталог данных модуля пересекается с каталогом его кода")
        return ProcessModule(info, plugin, self.sandbox, state_dir=state, on_exit=on_exit, limits=self.limits).start()


def state_dir_inside(module_path: str, state: str) -> bool:
    """Постоянный каталог не должен лежать внутри каталога кода модуля (код — только на чтение)."""
    a, b = os.path.realpath(module_path), os.path.realpath(state)
    return b == a or b.startswith(a + os.sep)
