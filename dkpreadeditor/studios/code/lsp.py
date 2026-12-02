# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Language Server Protocol (2D): клиент LSP и менеджер серверов Code Studio.

* ``LspClient`` — сервер как отдельный процесс (``QProcess``, stdio, кадры ``Content-Length``):
  ``initialize``/``initialized``, синхронизация документов (полный текст), диагностика
  (``textDocument/publishDiagnostics``), подсказка (``hover``), переход к определению
  (``definition``), дополнение (``completion``), завершение (``shutdown``/``exit``).
* ``LspManager`` — один сервер на язык и папку проекта. Python — ``python-lsp-server`` (pylsp,
  MIT; Jedi — дополнение, определения, подсказки; pyflakes — ошибки) из окружения DKP OS: сервер
  ставится вместе с программой из PyPI с закреплённой версией. Окружение проекта для Jedi —
  ``.venv``/``venv`` папки проекта, если есть. Серверы других языков DKP OS не ставит: их можно
  указать в настройке ``lsp/server/<язык>`` (командная строка уже установленного сервера).

Позиции LSP — строки и колонки в единицах UTF-16; так же считает Qt (``QTextBlock``).
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import sys

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, QUrl, Signal

from ...i18n import _t
from ...utils import settings

SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
# идентификаторы языков LSP, где они отличаются от идентификаторов Code Studio
LSP_LANGUAGE_ID = {"bash": "shellscript", "batch": "bat", "docker": "dockerfile", "make": "makefile",
                   "tex": "latex"}
PYLSP_SETTINGS = {"pylsp": {"plugins": {
    "pyflakes": {"enabled": True}, "pycodestyle": {"enabled": False}, "mccabe": {"enabled": False},
    "pydocstyle": {"enabled": False}, "autopep8": {"enabled": False}, "yapf": {"enabled": False},
    "flake8": {"enabled": False}, "pylint": {"enabled": False}, "rope_autoimport": {"enabled": False},
    "rope_completion": {"enabled": False}, "black": {"enabled": False}}}}
CHANGE_DELAY_MS = 400


def path_to_uri(path):
    return QUrl.fromLocalFile(os.path.abspath(path)).toString()


def uri_to_path(uri):
    return os.path.abspath(QUrl(uri).toLocalFile())


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def console_python():
    exe = sys.executable
    base = os.path.basename(exe).lower()
    if base.startswith("pythonw"):
        cand = os.path.join(os.path.dirname(exe), base.replace("pythonw", "python"))
        if os.path.exists(cand):
            return cand
    return exe


def project_python(root):
    """Интерпретатор окружения проекта (для Jedi): .venv или venv в папке проекта."""
    for name in (".venv", "venv", "env"):
        for rel in (("Scripts", "python.exe"), ("bin", "python")):
            p = os.path.join(root, name, *rel)
            if os.path.exists(p):
                return p
    return None


def split_command(line):
    """Командная строка → argv. В Windows кавычки вокруг пути с пробелами снимаются."""
    if os.name != "nt":
        return shlex.split(line)
    parts = shlex.split(line, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in parts]


def server_argv(language_id):
    """Команда сервера языка или None (сервер не настроен или не установлен)."""
    custom = settings().value(f"lsp/server/{language_id}", "")
    if custom:
        return split_command(custom)
    if language_id == "python" and importlib.util.find_spec("pylsp") is not None:
        return [console_python(), "-m", "pylsp"]
    return None


class LspClient(QObject):
    diagnostics = Signal(str, list)     # путь файла, диагностика
    ready = Signal()
    stopped = Signal(str)               # причина (пусто — штатное завершение)

    def __init__(self, argv, root, language_id, parent=None):
        super().__init__(parent)
        self.argv = list(argv)
        self.root = os.path.abspath(root)
        self.language_id = language_id
        self.proc = None
        self.initialized = False
        self.capabilities = {}
        self._next = 0
        self._callbacks = {}
        self._queue = []
        self._buf = b""
        self.stderr = b""
        self.closing = False

    @property
    def running(self):
        try:
            return self.proc is not None and self.proc.state() != QProcess.NotRunning
        except RuntimeError:
            return False

    def trigger_characters(self):
        prov = self.capabilities.get("completionProvider") or {}
        return tuple(prov.get("triggerCharacters") or ())

    # ------------------------------------------------------------------ процесс и кадры
    def start(self):
        p = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.remove("PYTHONPATH")
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(self.root)
        p.readyReadStandardOutput.connect(self._read)
        p.readyReadStandardError.connect(self._stderr)
        p.finished.connect(self._finished)
        self.proc = p
        p.start(self.argv[0], self.argv[1:])
        if not p.waitForStarted(15000):
            self.closing = True
            return False
        root_uri = path_to_uri(self.root)
        self._send({"jsonrpc": "2.0", "id": self._new_id(self._on_initialized), "method": "initialize", "params": {
            "processId": os.getpid(), "rootUri": root_uri, "rootPath": self.root,
            "workspaceFolders": [{"uri": root_uri, "name": os.path.basename(self.root)}],
            "clientInfo": {"name": "DKP OS"},
            "capabilities": {
                "textDocument": {
                    "synchronization": {"didSave": True, "dynamicRegistration": False},
                    "completion": {"completionItem": {"snippetSupport": False, "documentationFormat": ["plaintext"]}},
                    "hover": {"contentFormat": ["plaintext", "markdown"]},
                    "definition": {"linkSupport": False},
                    "publishDiagnostics": {"relatedInformation": False}},
                "workspace": {"configuration": True, "workspaceFolders": True},
                "general": {"positionEncodings": ["utf-16"]}}}})
        return True

    def _new_id(self, callback):
        self._next += 1
        self._callbacks[self._next] = callback
        return self._next

    def _send(self, msg):
        if not self.running:
            return
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        self.proc.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)

    def _stderr(self):
        if self.proc is not None:
            self.stderr = (self.stderr + bytes(self.proc.readAllStandardError()))[-65536:]

    def _read(self):
        self.feed(bytes(self.proc.readAllStandardOutput()))

    def feed(self, data):
        """Разобрать поток сервера: кадры ``Content-Length`` могут приходить частями и по нескольку."""
        self._buf += data
        while True:
            head_end = self._buf.find(b"\r\n\r\n")
            if head_end < 0:
                return
            length = None
            for line in self._buf[:head_end].split(b"\r\n"):
                name, _, value = line.partition(b":")
                if name.strip().lower() == b"content-length":
                    try:
                        length = int(value.strip())
                    except ValueError:
                        length = None
            if length is None or length < 0:   # повреждённый заголовок — отбросить
                self._buf = self._buf[head_end + 4:]
                continue
            start = head_end + 4
            if len(self._buf) < start + length:
                return
            body, self._buf = self._buf[start:start + length], self._buf[start + length:]
            try:
                msg = json.loads(body.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                self._dispatch(msg)

    def _dispatch(self, msg):
        if "method" in msg and "id" in msg:            # запрос сервера
            self._server_request(msg)
        elif "method" in msg:                          # уведомление
            if msg["method"] == "textDocument/publishDiagnostics":
                p = msg.get("params") or {}
                self.diagnostics.emit(uri_to_path(p.get("uri", "")), list(p.get("diagnostics") or []))
        elif "id" in msg:                              # ответ
            cb = self._callbacks.pop(msg["id"], None)
            if cb is not None:
                cb(msg.get("result"), msg.get("error"))

    def _server_request(self, msg):
        method, rid = msg["method"], msg["id"]
        result = None
        if method == "workspace/configuration":
            items = (msg.get("params") or {}).get("items") or []
            result = [self.config_for(it.get("section")) for it in items]
        elif method == "workspace/workspaceFolders":
            result = [{"uri": path_to_uri(self.root), "name": os.path.basename(self.root)}]
        self._send({"jsonrpc": "2.0", "id": rid, "result": result})

    def config(self):
        cfg = json.loads(json.dumps(PYLSP_SETTINGS))
        env = project_python(self.root)
        if env:
            cfg["pylsp"]["plugins"]["jedi"] = {"environment": env}
        return cfg

    def config_for(self, section):
        cfg = self.config()
        if not section:
            return cfg
        cur = cfg
        for part in section.split("."):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        return cur

    def _on_initialized(self, result, error):
        if error:
            self.stderr += str(error.get("message") or error).encode("utf-8")
            self.stop()
            return
        self.capabilities = (result or {}).get("capabilities") or {}
        self.initialized = True
        self._send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        self._send({"jsonrpc": "2.0", "method": "workspace/didChangeConfiguration", "params": {"settings": self.config()}})
        queue, self._queue = self._queue, []
        for msg in queue:
            self._send(msg)
        self.ready.emit()

    def _post(self, msg):
        if self.initialized:
            self._send(msg)
        else:
            self._queue.append(msg)

    # ------------------------------------------------------------------ API
    def notify(self, method, params):
        self._post({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method, params, callback):
        self._post({"jsonrpc": "2.0", "id": self._new_id(callback), "method": method, "params": params})

    def did_open(self, path, text, version=1):
        lang = LSP_LANGUAGE_ID.get(self.language_id, self.language_id)
        self.notify("textDocument/didOpen", {"textDocument": {"uri": path_to_uri(path), "languageId": lang,
                                                              "version": version, "text": text}})

    def did_change(self, path, text, version):
        self.notify("textDocument/didChange", {"textDocument": {"uri": path_to_uri(path), "version": version},
                                               "contentChanges": [{"text": text}]})

    def did_save(self, path, text=None):
        params = {"textDocument": {"uri": path_to_uri(path)}}
        if text is not None:
            params["text"] = text
        self.notify("textDocument/didSave", params)

    def did_close(self, path):
        self.notify("textDocument/didClose", {"textDocument": {"uri": path_to_uri(path)}})

    def position_request(self, method, path, line, character, callback):
        self.request(method, {"textDocument": {"uri": path_to_uri(path)},
                              "position": {"line": line, "character": character}}, callback)

    def stop(self, wait_ms=2000):
        """Штатное завершение (``shutdown`` и ``exit``); процесс, не завершившийся за ``wait_ms``,
        принудительно останавливается. Ожидающие ответы отбрасываются."""
        if self.closing:
            return
        self.closing = True
        self._callbacks.clear()
        self._queue.clear()
        if not self.running:
            return
        if self.initialized:
            self._send({"jsonrpc": "2.0", "id": self._new_id(lambda _r, _e: None), "method": "shutdown"})
            self._send({"jsonrpc": "2.0", "method": "exit"})
            self.proc.closeWriteChannel()
            if self.proc.waitForFinished(wait_ms):
                return
        self._kill()

    def _kill(self):
        if self.running:
            self.proc.kill()
            self.proc.waitForFinished(2000)

    def _finished(self, code, _status):
        reason = "" if self.closing else (self.stderr.decode("utf-8", "replace").strip()[-500:]
                                          or _t(f"код завершения {code}"))
        self.closing = True
        self.stopped.emit(reason)


def hover_text(result):
    """Текст подсказки из ответа ``hover`` (MarkupContent, MarkedString или их список)."""
    if not result:
        return ""
    contents = result.get("contents") if isinstance(result, dict) else result
    parts = contents if isinstance(contents, list) else [contents]
    out = []
    for c in parts:
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, dict):
            out.append(c.get("value") or "")
    return "\n\n".join(p.strip() for p in out if p and p.strip())


def locations(result):
    """[(путь, строка, колонка)] из ответа ``definition`` (Location, Location[] или LocationLink[])."""
    if not result:
        return []
    items = result if isinstance(result, list) else [result]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        uri = it.get("uri") or it.get("targetUri")
        rng = it.get("range") or it.get("targetSelectionRange") or it.get("targetRange") or {}
        start = rng.get("start") or {}
        if uri:
            out.append((uri_to_path(uri), int(start.get("line", 0)), int(start.get("character", 0))))
    return out


def completion_labels(result):
    items = result.get("items") if isinstance(result, dict) else (result or [])
    seen, out = set(), []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        label = (it.get("insertText") or it.get("label") or "").strip()
        if label and label not in seen:
            seen.add(label)
            out.append(label)
    return out


class LspManager(QObject):
    """Серверы языков для открытых вкладок Code Studio."""
    problems_changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.clients = {}       # (язык, корень) -> LspClient
        self.docs = {}          # ключ пути -> {"tab", "client", "version", "timer", "path"}
        self.problems = {}      # ключ пути -> (путь, [диагностика])
        self.status = {}        # (язык, корень) -> сообщение об ошибке сервера

    @property
    def enabled(self):
        return settings().value("lsp/enabled", True, type=bool)

    def set_enabled(self, on):
        settings().setValue("lsp/enabled", bool(on))
        if on:
            for tab in self.code_tabs():
                self.attach(tab)
        else:
            self.shutdown()
        return bool(on)

    def code_tabs(self):
        tabs = getattr(self.win, "tabs", None)
        if tabs is None:
            return []
        out = []
        for k in range(tabs.count()):
            t = tabs.widget(k)
            if getattr(t, "tab_kind", "") == "code":
                out.append(t)
        return out

    def root_for(self, path):
        code = getattr(self.win, "code", None)
        root = getattr(code, "project_root", None)
        if root and _key(path).startswith(_key(root) + os.sep):
            return root
        return os.path.dirname(os.path.abspath(path))

    def client_for(self, language_id, root):
        key = (language_id, _key(root))
        client = self.clients.get(key)
        if client is not None and client.running and not client.closing:
            return client
        argv = server_argv(language_id)
        if not argv:
            return None
        client = LspClient(argv, root, language_id, self)
        client.diagnostics.connect(self._on_diagnostics)
        client.stopped.connect(lambda reason, c=client, k=key: self._on_stopped(k, c, reason))
        if not client.start():
            self.status[key] = _t(f"не удалось запустить {argv[0]}")
            self._message(_t(f"Языковой сервер не запущен: {argv[0]}"))
            return None
        self.status.pop(key, None)
        self.clients[key] = client
        return client

    def client_of(self, tab):
        doc = self.docs.get(_key(tab.path)) if getattr(tab, "path", None) else None
        return doc["client"] if doc else None

    # ------------------------------------------------------------------ документы
    def attach(self, tab):
        """Подключить вкладку кода к серверу её языка (если он есть)."""
        path = getattr(tab, "path", None)
        lang = getattr(getattr(tab, "language", None), "id", None)
        if not self.enabled or not path or not lang:
            return None
        key = _key(path)
        if key in self.docs:
            return self.docs[key]["client"]
        client = self.client_for(lang, self.root_for(path))
        if client is None:
            return None
        timer = QTimer(tab)
        timer.setSingleShot(True)
        timer.setInterval(CHANGE_DELAY_MS)
        timer.timeout.connect(lambda t=tab: self._send_change(t))
        self.docs[key] = {"tab": tab, "client": client, "version": 1, "timer": timer, "path": path}
        client.did_open(path, tab.editor.toPlainText(), 1)
        tab.editor.document().contentsChanged.connect(timer.start)
        tab.editor.lsp = self
        return client

    def detach(self, tab):
        path = getattr(tab, "path", None)
        if path:
            self._detach_key(_key(path))

    def _detach_key(self, key, notify_server=True):
        doc = self.docs.pop(key, None)
        if doc is None:
            return
        tab = doc["tab"]
        try:
            doc["timer"].stop()
            tab.editor.document().contentsChanged.disconnect(doc["timer"].start)
        except (RuntimeError, TypeError):
            pass
        try:
            tab.editor.lsp = None
            tab.editor.set_diagnostics([])
        except RuntimeError:
            pass
        if notify_server:
            doc["client"].did_close(doc["path"])
        if self.problems.pop(key, None) is not None:
            self.problems_changed.emit()

    def saved(self, tab, old_path=None):
        """Вкладка сохранена (``old_path`` — прежний путь при «Сохранить как»)."""
        if old_path and _key(old_path) != _key(tab.path or ""):
            self._detach_key(_key(old_path))
        doc = self.docs.get(_key(tab.path)) if tab.path else None
        if doc is None:
            self.attach(tab)
            return
        self._send_change(tab)
        doc["client"].did_save(tab.path, tab.editor.toPlainText())

    def language_changed(self, tab):
        self.detach(tab)
        self.attach(tab)

    def _send_change(self, tab):
        doc = self.docs.get(_key(tab.path)) if getattr(tab, "path", None) else None
        if doc is None:
            return
        doc["timer"].stop()
        doc["version"] += 1
        doc["client"].did_change(tab.path, tab.editor.toPlainText(), doc["version"])

    def _doc(self, tab):
        doc = self.docs.get(_key(tab.path)) if getattr(tab, "path", None) else None
        if doc is not None and doc["timer"].isActive():
            self._send_change(tab)      # запрос должен видеть текущий текст
        return doc

    # ------------------------------------------------------------------ запросы
    def hover(self, tab, line, col, callback):
        doc = self._doc(tab)
        if doc is None:
            return False
        doc["client"].position_request("textDocument/hover", tab.path, line, col,
                                       lambda r, e: callback(hover_text(r) if not e else ""))
        return True

    def definition(self, tab, line, col, callback):
        doc = self._doc(tab)
        if doc is None:
            return False
        doc["client"].position_request("textDocument/definition", tab.path, line, col,
                                       lambda r, e: callback(locations(r) if not e else []))
        return True

    def complete(self, tab, line, col, callback):
        doc = self._doc(tab)
        if doc is None:
            return False
        doc["client"].position_request("textDocument/completion", tab.path, line, col,
                                       lambda r, e: callback(completion_labels(r) if not e else []))
        return True

    # ------------------------------------------------------------------ диагностика
    def _on_diagnostics(self, path, diags):
        key = _key(path)
        doc = self.docs.get(key)
        if doc is None:
            return                      # документ уже закрыт: устаревшее сообщение сервера
        if diags:
            self.problems[key] = (doc["path"], diags)
        else:
            self.problems.pop(key, None)
        try:
            doc["tab"].editor.set_diagnostics(diags)
        except RuntimeError:
            pass
        self.problems_changed.emit()

    def all_problems(self, path=None):
        """Проблемы открытых файлов: [{path, line, column, severity, message, source}], строки и
        колонки — с 1."""
        out = []
        want = _key(path) if path else None
        for key, (p, diags) in self.problems.items():
            if want and key != want:
                continue
            for d in diags:
                start = (d.get("range") or {}).get("start") or {}
                out.append({"path": p, "line": int(start.get("line", 0)) + 1,
                            "column": int(start.get("character", 0)) + 1,
                            "severity": SEVERITY.get(d.get("severity", 1), "error"),
                            "message": str(d.get("message", "")), "source": str(d.get("source", ""))})
        out.sort(key=lambda p: (p["path"], p["line"], p["column"]))
        return out

    def _on_stopped(self, key, client, reason):
        if self.clients.get(key) is client:
            self.clients.pop(key, None)
        if reason:
            self.status[key] = reason
            self._message(_t(f"Языковой сервер остановлен: {reason.splitlines()[-1] if reason else ''}"))
        for k, doc in list(self.docs.items()):
            if doc["client"] is client:
                self._detach_key(k, notify_server=False)

    def _message(self, text):
        bar = getattr(self.win, "status", None)
        if bar is not None:
            bar.showMessage(text, 8000)

    def restart(self):
        """Перезапустить серверы и заново открыть в них документы открытых вкладок кода."""
        self.shutdown()
        self.status.clear()
        return [t for t in self.code_tabs() if self.attach(t) is not None]

    def shutdown(self):
        for key in list(self.docs):
            self._detach_key(key, notify_server=False)
        for client in list(self.clients.values()):
            client.stop()
        self.clients.clear()
