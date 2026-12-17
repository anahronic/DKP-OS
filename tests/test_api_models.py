# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Внешние модели в панели агента (S-28 §3, D-090, приёмка AI-01…AI-11).

Протоколы проверяются на локальном поддельном сервере (``fake_model_server.py``) по формам официальной
документации — это контрактные проверки, а не реальная интеграция. Испытание с настоящим поставщиком —
``tests/real/test_real_api_models.py`` (по явному запросу, с ключом владельца в хранилище секретов)."""
import dataclasses
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from dkpreadeditor.agents import apimodels
from dkpreadeditor.agents.apimodels import adapters as A
from dkpreadeditor.agents.apimodels import profiles
from dkpreadeditor.agents.apimodels.run import SESSIONS
from dkpreadeditor.core import egress, redaction
from dkpreadeditor.core.secrets import ABSENT, UNKNOWN, MemoryBackend, SecretStore
from dkpreadeditor.utils import settings

sys.path.insert(0, str(Path(__file__).parent))
import fake_model_server as F  # noqa: E402

PREFIX = {"openai-chat": "/oai/v1", "openai-responses": "/oai/v1", "anthropic-messages": "/ant/v1",
          "gemini": "/gem/v1beta"}
MODEL = {"openai-chat": "custom-model-x9", "openai-responses": "gpt-test", "anthropic-messages": "claude-a",
         "gemini": "gemini-test"}


@pytest.fixture
def server():
    s = F.start()
    yield s
    s.close()


def profile_for(server, adapter, **kw):
    a = A.ADAPTERS[adapter]
    base = dict(id=kw.pop("id", adapter.replace("-", "")), name=kw.pop("name", f"Test {adapter}"), adapter=adapter,
                base_url=server.base + PREFIX[adapter], model=MODEL[adapter], auth=a.DEFAULT_AUTH, allow_private=True,
                timeout=20.0)
    base.update(kw)
    return profiles.ModelProfile(**base)


def collect(adapter, p, key, messages=None, tools=(), system=""):
    out = {"text": "", "calls": [], "usage": {}, "model": "", "raw": {}, "stop": ""}
    for kind, value in A.ADAPTERS[adapter].stream(p, key, system, messages or [{"role": "user", "text": "hi"}],
                                                  list(tools)):
        if kind == "text":
            out["text"] += value
        elif kind == "tool_call":
            out["calls"].append(value)
        elif kind == "usage":
            out["usage"] = value
        elif kind == "model":
            out["model"] = value
        elif kind == "raw":
            out["raw"].update(value)
        elif kind == "stop":
            out["stop"] = value
    return out


TOOL = {"name": "read_file", "description": "Read a file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}


# ---------------------------------------------------------------------- AI-03: протоколы
@pytest.mark.parametrize("adapter", list(PREFIX))
def test_ai03_every_adapter_streams_text_and_tool_calls(server, adapter):
    p = profile_for(server, adapter)
    server.script = [{"text": "Привет, мир"}, {"tool": {"name": "read_file", "arguments": {"path": "a.py"}}}]
    r = collect(adapter, p, F.GOOD_KEY)
    assert r["text"] == "Привет, мир" and r["model"] == p.model
    assert r["usage"] == {"input_tokens": 11, "output_tokens": 7}
    r2 = collect(adapter, p, F.GOOD_KEY, tools=[TOOL])
    assert r2["calls"][0]["name"] == "read_file" and r2["calls"][0]["arguments"] == {"path": "a.py"}
    req = server.generation_requests()[-1]
    body = req["body"]
    if adapter == "openai-chat":
        assert body["stream"] and body["tools"][0]["function"]["name"] == "read_file"
    elif adapter == "openai-responses":
        assert body["store"] is False and body["tools"][0]["name"] == "read_file"
    elif adapter == "anthropic-messages":
        assert req["headers"]["anthropic-version"] == "2026-10-21" and "temperature" not in body
        assert body["tools"][0]["input_schema"]["required"] == ["path"]
    else:
        assert req["query"] == {"alt": "sse"} and "key" not in req["query"]
        assert body["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"]["type"] == "object"


@pytest.mark.parametrize("adapter", list(PREFIX))
def test_ai03_tool_results_are_sent_back_in_the_protocols_form(server, adapter):
    p = profile_for(server, adapter)
    server.script = [{"tool": {"name": "read_file", "arguments": {"path": "a.py"}}}, {"text": "done"}]
    first = collect(adapter, p, F.GOOD_KEY, tools=[TOOL])
    call = first["calls"][0]
    messages = [{"role": "user", "text": "hi"},
                {"role": "assistant", "text": "", "tool_calls": first["calls"], "raw": first["raw"]},
                {"role": "tool", "tool_call_id": call["id"], "name": "read_file", "content": "print(1)",
                 "is_error": False}]
    assert collect(adapter, p, F.GOOD_KEY, messages=messages, tools=[TOOL])["text"] == "done"
    body = server.generation_requests()[-1]["body"]
    text = json.dumps(body, ensure_ascii=False)
    assert "print(1)" in text
    if adapter == "openai-chat":
        assert body["messages"][-1] == {"role": "tool", "tool_call_id": "call_1", "content": "print(1)"}
    elif adapter == "openai-responses":
        assert body["input"][-1] == {"type": "function_call_output", "call_id": "call_r1", "output": "print(1)"}
    elif adapter == "anthropic-messages":
        assert body["messages"][-1]["content"][0]["type"] == "tool_result"
        assert body["messages"][-2]["content"][0]["type"] == "tool_use"
    else:
        assert body["contents"][-2]["parts"][0]["thoughtSignature"] == "sig-1"     # подпись мысли возвращается
        assert body["contents"][-1]["parts"][0]["functionResponse"]["name"] == "read_file"


# ---------------------------------------------------------------------- AI-02: список моделей
def test_ai02_model_lists_follow_pages_and_manual_id_works_without_listing(server):
    assert [m["id"] for m in A.ADAPTERS["anthropic-messages"].list_models(
        profile_for(server, "anthropic-messages"), F.GOOD_KEY)] == ["claude-a", "claude-b", "claude-c"]
    gem = A.ADAPTERS["gemini"].list_models(profile_for(server, "gemini"), F.GOOD_KEY)
    assert [m["id"] for m in gem] == ["gemini-test", "gemini-other"]       # только модели генерации
    assert "custom-model-x9" in [m["id"] for m in A.ADAPTERS["openai-chat"].list_models(
        profile_for(server, "openai-chat"), F.GOOD_KEY)]
    nolist = profile_for(server, "openai-chat", base_url=server.base + "/nolist/v1")
    with pytest.raises(A.ListingUnsupported):
        A.ADAPTERS["openai-chat"].list_models(nolist, F.GOOD_KEY)
    server.script = [{"text": "без списка"}]
    assert collect("openai-chat", nolist, F.GOOD_KEY)["text"] == "без списка"   # генерация с ручным ID работает


# ---------------------------------------------------------------------- AI-04: отказ без подмены
@pytest.mark.parametrize("adapter", list(PREFIX))
def test_ai04_wrong_key_or_unknown_model_fail_without_fallback(server, adapter):
    p = profile_for(server, adapter)
    with pytest.raises(A.ApiError) as e:
        collect(adapter, p, "wrong-key")
    assert e.value.code == "auth"
    missing = dataclasses.replace(p, model="no-such-model-777")
    with pytest.raises(A.ApiError) as e:
        collect(adapter, missing, F.GOOD_KEY)
    assert e.value.code == "model_not_found" and "no-such-model-777" in e.value.message
    models = [r["body"].get("model") if r["body"] else r["path"] for r in server.generation_requests()]
    assert len(models) == 2 and not any("custom" in str(m) or "claude-b" in str(m) for m in models[1:])


# ---------------------------------------------------------------------- AI-07: сеть
def test_ai07_remote_profile_cannot_reach_local_or_private_addresses(server, monkeypatch):
    for url in ("https://127.0.0.1/v1", "https://localhost/v1", "https://10.0.0.5/v1", "https://169.254.169.254/v1",
                "https://[::1]/v1", "https://100.64.0.1/v1"):
        with pytest.raises(egress.EgressError) as e:
            egress.request("GET", url + "/models", egress.endpoint(url))
        assert e.value.code in ("refused", "network")
    assert server.requests == []
    for bad in ("http://api.example.com/v1", "https://user:pw@api.example.com/v1", "ftp://api.example.com"):
        with pytest.raises(egress.EgressError):
            egress.endpoint(bad)
    # подмена DNS: среди адресов публичного имени есть частный — отказ до подключения
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))] if host == "api.example.com" else real(host, *a, **k))
    with pytest.raises(egress.EgressError) as e:
        egress.request("GET", "https://api.example.com/v1/models", egress.endpoint("https://api.example.com/v1"))
    assert e.value.code == "refused"
    # запрос вне одобренного адреса профиля
    ep = egress.endpoint(server.base + "/oai/v1", allow_private=True)
    with pytest.raises(egress.EgressError):
        egress.request("GET", "http://127.0.0.2:1/x", ep)


def test_ai07_redirect_is_not_followed_and_the_key_stays(server):
    thief = F.start()
    try:
        server.redirect_to = thief.base + "/oai/v1/chat/completions"
        p = profile_for(server, "openai-chat", base_url=server.base + "/redirect/v1")
        with pytest.raises(A.ApiError) as e:
            collect("openai-chat", p, F.GOOD_KEY)
        assert e.value.code == "redirect"
        assert thief.requests == []
    finally:
        thief.close()


@pytest.fixture
def tls_server(tmp_path):
    """HTTPS-сервер с самоподписанным сертификатом: проверка TLS не отключается."""
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    import ipaddress
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, tmp_path / "c.pem"
    srv.shutdown()


def test_ai07_tls_is_always_verified(tls_server):
    srv, cert = tls_server
    url = f"https://127.0.0.1:{srv.server_address[1]}/v1"
    ep = egress.endpoint(url, allow_private=True)
    with pytest.raises(egress.EgressError) as e:
        egress.request("GET", url + "/models", ep, timeout=10)
    assert e.value.code in ("tls", "network")
    # тот же сервер с явно доверенным сертификатом отвечает: отказ выше — именно проверка TLS
    assert egress.request("GET", url + "/models", ep, timeout=10, cafile=str(cert)).status == 200


# ---------------------------------------------------------------------- профили и ключи
def test_profile_rejects_keys_and_bad_values():
    good = profiles.ModelProfile(id="m1", name="M", adapter="openai-chat", base_url="https://api.example.com/v1",
                                 model="any-id")
    assert good.validate() == ""
    assert "хранилище секретов" in dataclasses.replace(good, extra={"api_key": "x"}).validate()
    assert dataclasses.replace(good, base_url="http://api.example.com/v1").validate()
    assert dataclasses.replace(good, model="").validate()
    assert "secret" not in json.dumps(good.to_dict()).lower()


# ---------------------------------------------------------------------- панель агента
@pytest.fixture
def mem_store(main_window, tmp_path, monkeypatch):
    s = SecretStore(tmp_path / "data" / "secrets", backend=MemoryBackend(), audit=main_window.core.audit)
    monkeypatch.setattr(main_window.core, "secrets", s)
    yield s
    redaction.forget_secrets()


@pytest.fixture
def project(main_window, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text("print('a')\n", encoding="utf-8")
    main_window.code.open_folder(str(root))
    yield root
    main_window.code.close_folder()


@pytest.fixture
def api_panel(main_window, server, mem_store, project):
    def use(adapter="openai-chat", key=F.GOOD_KEY, **kw):
        p = profile_for(server, adapter, **kw)
        profiles.upsert(p)
        if key:
            mem_store.set(p.secret_key, key)
        panel = main_window.agents.panel
        panel.reload_providers(select=f"api:{p.id}")
        main_window.agents.toggle(True)
        return panel, p
    yield use
    panel = main_window.agents.panel
    if panel.running:
        panel.stop()
    settings().remove(profiles.SETTINGS_KEY)
    settings().setValue("agents/provider", "claude")
    SESSIONS.clear()


def wait_done(qtbot, panel, timeout=30000):
    qtbot.waitUntil(lambda: panel.run is None, timeout=timeout)


def first_card(qtbot, panel):
    qtbot.waitUntil(lambda: bool(panel.cards), timeout=30000)
    return next(iter(panel.cards.values()))


def test_ai01_custom_model_id_is_sent_exactly_and_recorded(api_panel, qtbot, server):
    panel, p = api_panel("openai-chat", model="custom-model-x9")
    assert panel.provider.ID == "api:openaichat" and panel.model == "custom-model-x9"
    server.script = [{"text": "Ответ модели"}]
    assert panel.send("скажи привет")
    wait_done(qtbot, panel)
    req = server.generation_requests()[-1]
    assert req["body"]["model"] == "custom-model-x9" and req["headers"]["authorization"] == f"Bearer {F.GOOD_KEY}"
    log = panel.log_text()
    assert "Ответ модели" in log and "custom-model-x9" in log and "стоимость неизвестна" in log
    rec = [r for r in panel.journal.read() if r.get("kind") == "api_turn"][-1]
    assert rec["requested_model"] == rec["actual_model"] == "custom-model-x9" and rec["api_provider"] == "openai-chat"


def test_ai05_tool_call_needs_approval_and_runs_exactly_once(api_panel, qtbot, server, project, monkeypatch):
    from dkpreadeditor.core import safefile
    writes = []
    real = safefile.write_text
    monkeypatch.setattr(safefile, "write_text", lambda path, text, **k: (writes.append(str(path)), real(path, text, **k))[1])
    panel, p = api_panel("anthropic-messages")
    server.script = [{"tool": {"name": "write_file", "arguments": {"path": "out.txt", "content": "from model"}}},
                     {"text": "Файл записан."}]
    assert panel.send("создай файл")
    card = first_card(qtbot, panel)
    assert card.req.tool_name == "Write" and not (project / "out.txt").exists()
    card.allow_btn.click()
    wait_done(qtbot, panel)
    assert (project / "out.txt").read_text(encoding="utf-8") == "from model"
    assert [w for w in writes if w.startswith(str(project))] == [str(project / "out.txt")]
    last = server.generation_requests()[-1]["body"]["messages"][-1]["content"][0]
    assert last["type"] == "tool_result" and "written" in last["content"]
    assert "Файл записан." in panel.log_text()


def test_ai05_denied_and_outside_actions_do_not_run(api_panel, qtbot, server, project, tmp_path):
    panel, p = api_panel("gemini")
    outside = tmp_path / "secret.txt"
    outside.write_text("private", encoding="utf-8")
    server.script = [{"tool": {"name": "read_file", "arguments": {"path": str(outside)}}},
                     {"tool": {"name": "write_file", "arguments": {"path": "x.txt", "content": "no"}}},
                     {"tool": {"name": "dkp_agent__stop_all", "arguments": {}}},
                     {"text": "понял"}]
    assert panel.send("прочитай чужой файл")
    card = first_card(qtbot, panel)           # чтение вне проекта отклонено без вопроса; вопрос — о записи
    assert card.req.tool_name == "Write"
    card.deny_btn.click()
    wait_done(qtbot, panel)
    assert not (project / "x.txt").exists()
    sent = json.dumps([r["body"] for r in server.generation_requests()], ensure_ascii=False)
    assert "private" not in sent and "вне папки проекта" in sent and "unknown tool" in sent


def test_ai06_model_without_tools_is_chat_only(api_panel, qtbot, server):
    panel, p = api_panel("openai-responses", tools=False)
    assert [m for m, _t in panel.provider.MODES] == ["chat"] and panel.mode == "chat"
    server.script = [{"tool": {"name": "write_file", "arguments": {"path": "x.txt", "content": "no"}}}]
    assert panel.send("просто ответь")
    wait_done(qtbot, panel)
    body = server.generation_requests()[-1]["body"]
    assert "tools" not in body and not panel.cards and len(server.generation_requests()) == 1


def test_ai08_key_never_leaves_the_secret_store(api_panel, qtbot, server, main_window, capsys, profile_dir):
    panel, p = api_panel("openai-chat")
    server.script = [{"text": "ok"}]
    assert panel.send("привет")
    wait_done(qtbot, panel)
    settings().sync()
    blobs = [settings().value(profiles.SETTINGS_KEY, ""), panel.log_text(), capsys.readouterr().out]
    for root, _dirs, files in os.walk(profile_dir):
        for name in files:
            try:
                blobs.append(Path(root, name).read_bytes().decode("utf-8", "replace"))
            except OSError:
                pass
    assert not any(F.GOOD_KEY in b for b in blobs)
    from dkpreadeditor.core.redaction import redact
    assert F.GOOD_KEY not in str(redact(f"Authorization: Bearer {F.GOOD_KEY}"))


def test_ai08_unknown_secret_store_state_is_an_honest_refusal(api_panel, qtbot, server, mem_store, monkeypatch):
    panel, p = api_panel("openai-chat")
    monkeypatch.setattr(mem_store.backend, "lookup", lambda target: (UNKNOWN, None, "locked"))
    assert panel.send("привет")
    wait_done(qtbot, panel)
    assert server.generation_requests() == [] and "хранилище секретов" in panel.log_text()


def test_ai09_cancel_mid_stream_and_stop_all_leave_nothing_running(api_panel, qtbot, server, main_window):
    panel, p = api_panel("openai-chat", base_url=server.base + "/slow/v1")
    server.script = [{"text": "долгий ответ"}]
    assert panel.send("долго")
    qtbot.waitUntil(lambda: len(server.generation_requests()) == 1, timeout=10000)
    run = panel.run
    report = main_window.agents.stop_all("test")
    assert report["panel"]
    wait_done(qtbot, panel, 10000)
    run._thread.join(5)
    assert not run._thread.is_alive() and run.result["subtype"] == "stopped"
    # ожидание подтверждения тоже снимается остановкой
    panel2, _ = api_panel("anthropic-messages")
    server.script = [{"tool": {"name": "write_file", "arguments": {"path": "w.txt", "content": "x"}}}]
    assert panel2.send("пиши")
    first_card(qtbot, panel2)
    panel2.stop()
    wait_done(qtbot, panel2, 10000)
    assert not panel2.cards


def test_ai10_profiles_budget_provenance_and_no_spending_on_save(api_panel, qtbot, server, main_window, dialogs):
    panel, p1 = api_panel("openai-chat", id="first", name="Первая", price_in=1000.0, price_out=1000.0,
                          budget_usd=0.001)
    assert server.requests == []                    # сохранение профиля ничего не отправляет
    server.script = [{"tool": {"name": "list_dir", "arguments": {"path": "."}}}, {"text": "не должно"}]
    panel.rules.add(("tool", "LS"))
    assert panel.send("посмотри папку")
    wait_done(qtbot, panel)
    assert len(server.generation_requests()) == 1 and "предел расходов" in panel.log_text()
    _panel, p2 = api_panel("gemini", id="second", name="Вторая")
    assert panel.provider.ID == "api:second" and set(apimodels.providers()) >= {"api:first", "api:second"}
    server.script = [{"text": "вторая отвечает"}]
    assert panel.send("кто ты")
    wait_done(qtbot, panel)
    rec = [r for r in panel.journal.read() if r.get("kind") == "api_turn"][-1]
    assert rec["api_provider"] == "gemini" and rec["actual_model"] == "gemini-test" and rec["profile"] == "second"
    # окно профилей: «Проверить подключение» — только список моделей, генерации нет
    dlg = panel.connect_model()
    dlg.fill(profiles.get("second"))
    n = len(server.generation_requests())
    dlg.check_connection()
    qtbot.waitUntil(lambda: not dlg.busy, timeout=10000)
    assert "есть в списке" in dlg.output.toPlainText() and len(server.generation_requests()) == n
    dialogs.answer = QMessageBox.No
    dlg.test_request()
    assert len(server.generation_requests()) == n and "отменён" in dlg.output.toPlainText()
    dlg.close()


def test_ai11_local_code_agent_is_frozen_and_ace_services_stay(main_window):
    panel = main_window.agents.panel
    k = panel.provider_combo.findData("frozen:ace-local")
    assert k >= 0 and not panel.provider_combo.model().item(k).isEnabled()
    assert "Заморожен" in panel.provider_combo.itemData(k, 3) or "заморожен" in panel.provider_combo.itemText(k)
    assert panel.set_provider("frozen:ace-local") is False and panel.provider.ID != "frozen:ace-local"


def test_real_api_test_is_explicit_and_not_counted_as_run():
    """AI-12: испытание с настоящим поставщиком — отдельный файл, только по явному запросу владельца."""
    real = Path(__file__).parent / "real" / "test_real_api_models.py"
    assert real.exists() and "DKP_REAL_API_PROFILE" in real.read_text(encoding="utf-8")
