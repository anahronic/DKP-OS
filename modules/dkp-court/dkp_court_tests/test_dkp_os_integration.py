# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Доработки DKP OS в DKP Court (2Q): данные отдельно от кода, текст законов из PDF, привязка
сервера, согласие на внешний ИИ. Сеть подменяется; реальные источники проверяет tools/court_corpus.py.
PDF — недоверенный формат: весь набор выполняется в изолированной среде (tests/test_court_module.py)."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tarfile

import pytest

from dkp_court.corpus import acquisition as A
from dkp_court.corpus import pdf_layout as L

COMMIT = "a" * 40


# ---------------------------------------------------------------------- поддельные источники
def odata_fetch(pages_by_table, log):
    """Ответы ODATA: таблица -> список страниц (строк); nextLink относительный, как у Кнессета."""
    def fetch(url):
        log.append(url)
        for table, pages in pages_by_table.items():
            if f"/{table}()" in url:
                idx = int(url.split("$skiptoken=")[1].split("&")[0]) if "$skiptoken=" in url else 0
                body = {"value": pages[idx]}
                if idx + 1 < len(pages):
                    body["odata.nextLink"] = f"{table}()?$skiptoken={idx + 1}"
                return json.dumps(body).encode()
        raise AssertionError(url)
    return fetch


def law_rows(ids):
    return [{"odata.type": "x", "IsraelLawID": i, "Name": f"חוק {i}", "IsBasicLaw": False} for i in ids]


def registry(**over):
    src = dict(A.SOURCES)
    src.update(over)
    return src


def tarball(files: dict, sums: dict | None = None) -> bytes:
    sums = sums if sums is not None else {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        content = dict(files)
        content["SHA256SUMS.txt"] = "".join(f"{h}  {p}\n" for p, h in sums.items()).encode()
        for name, data in content.items():
            info = tarfile.TarInfo(f"World-{COMMIT}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(buf.getvalue())


def protocols_source():
    return A.Source(id="dkp-protocols", kind="protocols", title="t", publisher="p", method="git-archive",
                    url="https://codeload.example/World/tar.gz/", license="Apache-2.0", commit=COMMIT,
                    sums_file="SHA256SUMS.txt", network=True)


@pytest.fixture
def store(tmp_path):
    log = []
    pages = {"KNS_IsraelLaw": [law_rows([1, 2]), law_rows([3])], "KNS_IsraelLawBinding": [[{"Id": 1}]]}
    s = A.LegalDataStore(str(tmp_path / "legal"), fetch=odata_fetch(pages, log), delay=0, actor="test")
    s.log = log
    return s


# ---------------------------------------------------------------------- получение и версии
class TestAcquisition:
    def test_network_only_with_consent(self, store):
        with pytest.raises(A.AcquisitionError, match="согласия"):
            store.acquire("knesset-register", consent=False)
        assert store.log == []

    def test_odata_paging_csv_manifest_provenance(self, store):
        m = store.acquire("knesset-register", consent=True)
        assert m["origin"]["tables"] == {"KNS_IsraelLaw": 3, "KNS_IsraelLawBinding": 1}
        assert len(store.log) == 3 and all("$format=json" in u for u in store.log)
        files = os.path.join(store.root, "sources", "knesset-register", m["version"], "files")
        csv_text = open(os.path.join(files, "kns_israel_law.csv"), encoding="utf-8").read().splitlines()
        assert csv_text[0] == "IsraelLawID,Name,IsBasicLaw" and len(csv_text) == 4   # без служебных odata.*
        assert store.active("knesset-register")["version"] == m["version"]
        actions = [r["action"] for r in store.provenance("knesset-register")]
        assert actions == ["odata", "activate"]
        rec = store.provenance("knesset-register")[0]
        assert rec["terms_url"] == "https://data.gov.il/terms-of-use" and rec["actor"] == "test"

    def test_next_link_cannot_leave_the_source(self, tmp_path):
        def fetch(url):
            return json.dumps({"value": law_rows([1]), "odata.nextLink": "https://evil.example/x"}).encode()
        s = A.LegalDataStore(str(tmp_path / "l"), fetch=fetch, delay=0)
        with pytest.raises(A.AcquisitionError, match="за пределы"):
            s.acquire("knesset-register", consent=True)
        assert s.active("knesset-register") is None
        assert s.provenance()[-1]["action"] == "acquire-failed"

    def test_only_https(self):
        with pytest.raises(A.AcquisitionError, match="HTTPS"):
            A.http_fetch("http://knesset.gov.il/Odata/ParliamentInfo.svc")

    def test_git_archive_verified_against_sums(self, tmp_path):
        files = {"Dikenocracy/Protocols/L1/DKP-1.md": b"# one", "Dikenocracy/Glossary.md": b"# g",
                 "README.txt": b"not a protocol"}
        s = A.LegalDataStore(str(tmp_path / "l"), fetch=lambda url: tarball(files), delay=0,
                             sources=registry(**{"dkp-protocols": protocols_source()}))
        m = s.acquire("dkp-protocols", consent=True)
        assert sorted(m["files"]) == ["DKP-1.md", "Glossary.md", "SHA256SUMS.txt"]
        assert m["origin"]["commit"] == COMMIT

    def test_git_archive_tampered_member_rejected(self, tmp_path):
        files = {"P/DKP-1.md": b"# one"}
        bad = tarball(files, sums={"P/DKP-1.md": hashlib.sha256(b"other").hexdigest()})
        s = A.LegalDataStore(str(tmp_path / "l"), fetch=lambda url: bad, delay=0,
                             sources=registry(**{"dkp-protocols": protocols_source()}))
        with pytest.raises(A.AcquisitionError, match="контрольная сумма"):
            s.acquire("dkp-protocols", consent=True)
        assert s.versions("dkp-protocols") == []

    def test_unpinned_commit_refused(self, tmp_path):
        src = protocols_source()
        object.__setattr__(src, "commit", "main")
        s = A.LegalDataStore(str(tmp_path / "l"), fetch=lambda url: b"", delay=0,
                             sources=registry(**{"dkp-protocols": src}))
        with pytest.raises(A.AcquisitionError, match="закреплён"):
            s.acquire("dkp-protocols", consent=True)

    def test_local_import_copies_and_checks_names(self, store, tmp_path):
        good = tmp_path / "courts_law__ilid_2000140.pdf"
        good.write_bytes(b"%PDF-1.5 test")
        m = store.import_local("knesset-texts", [str(good)], origin_url="https://example/law", note="n")
        assert m["method"] == "local" and list(m["files"]) == [good.name]
        assert good.read_bytes() == b"%PDF-1.5 test"                     # оригинал не меняется
        bad = tmp_path / "law.pdf"
        bad.write_bytes(b"x")
        with pytest.raises(A.AcquisitionError, match="имя файла"):
            store.import_local("knesset-texts", [str(bad)])
        with pytest.raises(A.AcquisitionError, match="только локальный импорт"):
            store.acquire("knesset-texts", consent=True)


class TestIntegrityAndVersions:
    def test_tampered_version_detected_and_assembly_refused(self, store, tmp_path):
        m = store.acquire("knesset-register", consent=True)
        path = os.path.join(store.root, "sources", "knesset-register", m["version"], "files", "kns_israel_law.csv")
        with open(path, "a", encoding="utf-8") as f:
            f.write("999,forged,False\n")
        check = store.verify()
        assert not check["ok"] and "изменён файл kns_israel_law.csv" in check["sources"]["knesset-register"]
        with pytest.raises(A.AcquisitionError, match="целостность"):
            store.assemble(str(tmp_path / "corpus"))
        assert not (tmp_path / "corpus" / "register").exists()
        with pytest.raises(A.AcquisitionError, match="проверку целостности"):
            store.activate("knesset-register", m["version"])

    def test_extra_file_detected(self, store):
        m = store.acquire("knesset-register", consent=True)
        extra = os.path.join(store.root, "sources", "knesset-register", m["version"], "files", "planted.csv")
        open(extra, "w").close()
        assert "лишний файл planted.csv" in store.verify()["sources"]["knesset-register"]

    def test_rollback_and_remove(self, store):
        first = store.acquire("knesset-register", consent=True)["version"]
        second = store.acquire("knesset-register", consent=True)["version"]
        assert store.active("knesset-register")["version"] == second
        with pytest.raises(A.AcquisitionError, match="активную"):
            store.remove("knesset-register", second)
        assert store.rollback("knesset-register") == first
        store.remove("knesset-register", second)
        assert [v["version"] for v in store.versions("knesset-register")] == [first]
        with pytest.raises(A.AcquisitionError, match="более ранней"):
            store.rollback("knesset-register")

    def test_assemble_writes_provenance_used_by_corpus_report(self, store, tmp_path):
        store.acquire("knesset-register", consent=True)
        out = store.assemble(str(tmp_path / "corpus"))
        prov = json.loads((tmp_path / "corpus" / "provenance.json").read_text(encoding="utf-8"))
        reg = prov["kinds"]["register"]
        assert reg["source"] == "knesset-register" and reg["method"] == "odata" and reg["files"] == 2
        assert out["sources"] == {"knesset-register": reg["version"]}
        from dkp_court.corpus.builder import CorpusBuilder
        from dkp_court.corpus.store import CorpusStore
        db = CorpusStore(str(tmp_path / "c.db"))
        try:
            report = CorpusBuilder(db, str(tmp_path / "corpus")).build()
        finally:
            db.db.close()
        snap = report["coverage_honesty"]["register_snapshot"]
        assert reg["version"] in snap and "odata" in snap and "2020-02-05" not in json.dumps(report)


# ---------------------------------------------------------------------- PDF
def word(x0, x1, y, text, h=10.0):
    return [x0, y - h, x1, y, text]


def margin_page(n_articles=3):
    """Строки основного текста с номером статьи справа и заголовком на полях далеко справа."""
    words = []
    for i in range(1, n_articles + 1):
        y = 100.0 + 20 * i
        words += [word(100, 130, y, "טקסט"), word(134, 160, y, "(א)"), word(164, 180, y, f".{i}"),
                  word(215, 260, y, "כותרת")]
    return {"words": words}


class TestPdfLayout:
    def test_columns_split_so_article_numbers_end_lines(self):
        pages = [margin_page()]
        merged = "\n".join(L.lines_from_words(pages, gap_factor=4.0))
        split = "\n".join(L.lines_from_words(pages, gap_factor=2.0))
        assert L.article_sequence_score(merged) == 0
        assert L.article_sequence_score(split) == 3
        text, info = L.layout_text(pages)
        assert info["article_sequence"] == 3 and info["gap_factor"] <= 2.5
        assert "טקסט (א) .2" in text.splitlines()

    def test_cache_by_content_hash(self, tmp_path):
        calls = []
        inner = lambda p: (calls.append(p) or ("text", "x"))   # noqa: E731
        cache = L.CachedExtractor(inner, str(tmp_path / "cache"))
        a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
        a.write_bytes(b"same")
        b.write_bytes(b"same")
        assert cache(str(a)) == cache(str(b)) == ("text", "x") and len(calls) == 1
        again = L.CachedExtractor(inner, str(tmp_path / "cache"))           # кеш на диске
        assert again(str(a)) == ("text", "x") and len(calls) == 1

    def test_fixture_statute_articles_extracted(self):
        """Официальная публикация закона о судах: статьи 59–67 (мелкие иски) находятся после извлечения
        (PyMuPDF с восстановлением строк и колонок; разбор — внутри изолированной среды прогона)."""
        from dkp_court.corpus.builder import segment_hebrew_articles
        from dkp_court_tests import _dkp_os
        pdf = os.path.join(os.path.dirname(__file__), "fixtures", "statutes", "courts_law_1984__ilid_2000140.pdf")
        text, name = _dkp_os.pdf_extractor()(pdf)
        assert name == "pymupdf-layout"
        labels = {a["label"] for a in segment_hebrew_articles(text)}
        assert {f"סעיף {n}" for n in range(59, 68)} <= labels


# ---------------------------------------------------------------------- сервер и ИИ
class TestServerAndProviders:
    @pytest.mark.parametrize("host", ["192.168.1.5", "10.0.0.2", "0.0.0.0", "::", "court.example"])
    def test_non_loopback_needs_opt_in(self, host, monkeypatch):
        from dkp_court.api.server import resolve_bind_host
        monkeypatch.delenv("DKP_COURT_ALLOW_REMOTE", raising=False)
        with pytest.raises(SystemExit):
            resolve_bind_host(host)

    @pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"])
    def test_loopback_allowed(self, host, monkeypatch):
        from dkp_court.api.server import resolve_bind_host
        monkeypatch.delenv("DKP_COURT_ALLOW_REMOTE", raising=False)
        monkeypatch.delenv("DKP_COURT_HOST", raising=False)
        assert resolve_bind_host(host) == host

    def test_cli_serve_has_no_wildcard_default(self, monkeypatch):
        from dkp_court import cli
        seen = {}
        monkeypatch.setattr(cli, "cmd_serve", lambda args: seen.setdefault("host", args.host) and 0)
        cli.main(["serve"])
        assert "host" in seen and seen["host"] is None      # адрес решает resolve_bind_host (loopback)

    def test_zai_cli_provider_requires_consent(self):
        from dkp_court.agents.providers import ProviderRegistry, ZAIChatProvider
        reg = ProviderRegistry()
        reg.set_role_provider("lawyer_a", ZAIChatProvider())
        assert ZAIChatProvider().external is True
        with pytest.raises(PermissionError, match="consent"):
            reg.complete("lawyer_a", "user-1", "sys", "case materials")
        status = {p["provider"]: p for p in reg.integration_status()}
        assert status["zai-cli"]["external"] is True


# ---------------------------------------------------------------------- CourtApp
class TestCourtAppData:
    def test_runtime_data_not_in_package(self):
        from dkp_court.api import app as court_app
        pkg = os.path.abspath(os.path.join(os.path.dirname(court_app.__file__), "..", ".."))
        if "DKP_COURT_DATA" not in os.environ:
            assert not os.path.abspath(court_app.DATA_DIR).startswith(pkg)

    def test_without_corpus_only_verified_facts_and_honest_report(self, tmp_path, monkeypatch):
        from dkp_court.api.app import CourtApp
        monkeypatch.delenv("DKP_COURT_CORPUS", raising=False)
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False)
        rep = app.ensure_corpus()
        try:
            register = app.store.db.execute(
                "SELECT COUNT(*) FROM documents WHERE doc_uid LIKE 'IL-LAW-%'").fetchone()[0]
        finally:
            app.store.db.close()
        assert register == 0 and rep["stats"]["documents"] > 0               # только проверенные факты
        assert rep["coverage_honesty"]["register_snapshot"].startswith("unknown")
        assert not os.path.isdir(tmp_path / "corpus" / "register")

    def test_report_names_the_data_versions_it_relies_on(self, tmp_path, monkeypatch):
        """Отчёт по делу называет версии правовых данных собранного корпуса, по которым проверены ссылки,
        а не метку встроенных фактов (находка сценария D DKP OS)."""
        from dkp_court.api.app import CourtApp
        monkeypatch.delenv("DKP_COURT_CORPUS", raising=False)
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False, local_mode=True)
        try:
            app.ensure_corpus()
            cid = app.create_case(None, "Залог", "Арендодатель не вернул залог 5000 шекелей.")["case_id"]
            assert app.export_report(None, cid)["corpus_version"] == \
                f"seed-0.2.0 docs={app.store.stats()['documents']}"
            pages = {"KNS_IsraelLaw": [law_rows([1, 2])], "KNS_IsraelLawBinding": [[{"Id": 1}]]}
            app._legal_data = A.LegalDataStore(str(tmp_path / "legal_data"), fetch=odata_fetch(pages, []),
                                               delay=0, actor="test")
            version = app.legal_data.acquire("knesset-register", consent=True)["version"]
            app.refresh_corpus()
            report = app.export_report(None, cid)
            docs = app.store.stats()["documents"]
        finally:
            app.store.db.close()
            app.case_store.db.close()
        assert report["corpus_version"] == f"knesset-register@{version} docs={docs}"

    def test_store_batch_commits_once(self, tmp_path):
        from dkp_court.corpus.store import CorpusStore
        s = CorpusStore(str(tmp_path / "c.db"))
        try:
            with s.batch():
                s.db.execute("INSERT INTO changelog (kind, doc_uid, details_json) VALUES ('x','y','{}')")
                assert s.db.in_transaction
            assert not s.db.in_transaction
        finally:
            s.db.close()


# ---------------------------------------------------------------------- ключи дел в хранилище DKP OS (COURT-F10)
class FakeHost:
    """Службы хоста secret.get/secret.set, как их видит модуль (отказ — исключение с ``code``)."""

    class Refused(Exception):
        def __init__(self, code):
            super().__init__(code)
            self.code = code

    def __init__(self, granted=("secret.read", "secret.write")):
        self.granted, self.secrets, self.down, self.calls = tuple(granted), {}, False, []

    def request(self, method, params=None, timeout=900.0):
        self.calls.append(method)
        if self.down:
            raise self.Refused("unavailable")
        need = "secret.read" if method == "secret.get" else "secret.write"
        if need not in self.granted:
            raise self.Refused("permission_denied")
        if method == "secret.get":
            return {"value": self.secrets.get(params["name"])}
        self.secrets[params["name"]] = params["value"]
        return True


def case_store(data_dir, host):
    from dkp_court.dkp_os_worker import HostKeyStore
    from dkp_court.privacy.casestore import SecureCaseStore
    ks = HostKeyStore.select(host, str(data_dir))
    return SecureCaseStore(os.path.join(str(data_dir), "cases.db"), str(data_dir), key_store=ks), ks


class TestHostKeyStore:
    def test_keys_live_in_dkp_os_store_not_next_to_data(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DKP_COURT_MASTER_KEY", raising=False)
        host = FakeHost()
        s, ks = case_store(tmp_path, host)
        assert ks is not None and not (tmp_path / ".master_key").exists()
        assert host.secrets["case_master_keys"].startswith("DKPK2:")
        s.keyring.rotate()
        s.keyring.drop_old_keys()
        current = s.keyring.current
        s.db.close()
        s2, _ = case_store(tmp_path, host)                     # перезапуск: ключ — из хранилища
        assert s2.keyring.current == current
        s2.db.close()

    def test_legacy_key_file_is_migrated_then_removed(self, tmp_path, monkeypatch):
        from dkp_court.privacy.casestore import KeyRing
        monkeypatch.delenv("DKP_COURT_MASTER_KEY", raising=False)
        legacy = KeyRing(str(tmp_path))                        # прежний режим: файл ключа рядом с данными
        assert (tmp_path / ".master_key").exists()
        host = FakeHost()
        s, ks = case_store(tmp_path, host)
        assert s.keyring.keys == legacy.keys and not (tmp_path / ".master_key").exists()
        s.db.close()

    def test_without_granted_secrets_court_keeps_its_key_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DKP_COURT_MASTER_KEY", raising=False)
        host = FakeHost(granted=("secret.read",))              # запись не одобрена — режим файла, не полумеры
        s, ks = case_store(tmp_path, host)
        assert ks is None and (tmp_path / ".master_key").exists() and not host.secrets and not host.calls
        s.db.close()

    def test_unknown_store_state_never_generates_a_new_key(self, tmp_path, monkeypatch):
        from dkp_court.dkp_os_worker import HostKeyStore, WorkerError
        monkeypatch.delenv("DKP_COURT_MASTER_KEY", raising=False)
        host = FakeHost()
        s, _ = case_store(tmp_path, host)
        key = s.keyring.current
        s.db.close()
        host.down = True                                       # хранилище недоступно: отказ, не новый ключ
        with pytest.raises(WorkerError) as e:
            HostKeyStore.select(host, str(tmp_path))
        assert e.value.code == "unavailable"
        assert not (tmp_path / ".master_key").exists()
        host.down = False
        assert case_store(tmp_path, host)[0].keyring.current == key

    def test_missing_keys_with_saved_cases_is_refused(self, tmp_path, monkeypatch):
        import sqlite3
        from dkp_court.dkp_os_worker import WorkerError
        monkeypatch.delenv("DKP_COURT_MASTER_KEY", raising=False)
        host = FakeHost()
        s, _ = case_store(tmp_path, host)
        s.db.execute("INSERT INTO cases VALUES ('CASE-1', 'u', 't', 0, 0, x'00')")
        s.db.commit()
        s.db.close()
        host.secrets.clear()                                   # ключи удалены из хранилища
        with pytest.raises(WorkerError) as e:
            case_store(tmp_path, host)
        assert e.value.code == "failed" and "новый ключ не создаётся" in str(e.value)
        con = sqlite3.connect(str(tmp_path / "cases.db"))
        con.execute("DELETE FROM cases")
        con.commit()
        con.close()
        s3, _ = case_store(tmp_path, host)                     # дел нет — новый ключ допустим
        assert host.secrets["case_master_keys"].startswith("DKPK2:")
        s3.db.close()


class FakeAIHost:
    """Служба хоста ai.generate, как её видит модуль."""

    def __init__(self, answer="ok", refuse=None):
        self.answer, self.refuse, self.requests = answer, refuse, []

    def request(self, method, params=None, timeout=900.0):
        assert method == "ai.generate"
        self.requests.append(dict(params))
        if self.refuse:
            raise FakeHost.Refused(self.refuse)
        return {"answer": self.answer, "cancelled": False,
                "provenance": {"provider": "ngram", "model": "m1", "seed": params.get("seed"), "external": False}}


class TestDkpOsAIProvider:
    """COURT-F15: ИИ Court в DKP OS — только службой хоста; материалы дела — всегда конфиденциально."""

    def test_requests_are_confidential_and_carry_provenance(self):
        from dkp_court.dkp_os_worker import DkpOsAIProvider
        host = FakeAIHost(answer="предложение")
        provider = DkpOsAIProvider(host, seed=9)
        assert provider.external is False
        assert provider.complete("роль", "материалы", max_tokens=99999) == "предложение"
        sent = host.requests[-1]
        assert sent["confidential"] is True and sent["seed"] == 9 and sent["max_tokens"] == 4096
        assert provider.last_provenance["model"] == "m1" and provider.model == "m1"

    def test_refusal_keeps_host_code(self):
        from dkp_court.dkp_os_worker import DkpOsAIProvider, WorkerError
        with pytest.raises(WorkerError) as e:
            DkpOsAIProvider(FakeAIHost(refuse="unavailable")).complete("s", "u")
        assert e.value.code == "unavailable"
