# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP Court как модуль DKP OS в отдельном процессе песочницы (S-25 §11, COURT-F13; изменение DKP OS).

Запускается загрузчиком DKP OS (``core/module_boot.py``) **внутри песочницы isolated**: сети нет, на запись
доступен только постоянный каталог модуля (``ctx.state_dir``). Данные Court — ``<state_dir>/court``.

Команды ``court.*`` — белый список фасада ``CourtApp`` в локальном режиме (один пользователь — владелец
компьютера). Правовые данные получаются только по явному согласию (``consent``) и только через службу DKP OS
``net.fetch``: DKP OS загружает с хостов, одобренных пользователем в правах модуля (``net.connect:…``).
Файлы, выбранные пользователем (официальные PDF законов), DKP OS передаёт содержимым (``court.legal_import``).
Мастер-ключи дел — в хранилище секретов DKP OS (``HostKeyStore``, COURT-F10), если пользователь одобрил модулю
``secret.read`` и ``secret.write``; иначе — прежний файл ключа Court (режим виден в ``court.status``).
ИИ (COURT-F15, S-25 §8.4) — только через службу DKP OS ``ai.generate`` (локальный инференс DKP-ACE) при одобренном
праве ``ai.generate``: запросы с материалами дел помечаются конфиденциальными, права ``ai.external`` модуль не
запрашивает — внешнему поставщику они не передаются. Ответ ИИ — только предложение со схемной проверкой и
происхождением; состояния утверждений и выводы определяет детерминированное ядро Court.
"""
import base64
import json
import os
import re
import tempfile

from .agents.providers import ProviderRegistry, propose_assertions
from .api.app import CourtApp
from .corpus import acquisition, pdf_layout
from .security.auth import AuthError
from .security.validation import ValidationError
from .validation.study import StudyError, ValidationStudy, court_predictor

STR = {"type": "string"}
CASE = {"type": "object", "properties": {"case_id": {"type": "string", "minLength": 1}}, "required": ["case_id"]}
RUNS = {"type": "integer", "minimum": 1, "maximum": 50}
MAX_IMPORT_FILES = 50
MAX_IMPORT_BYTES = 200 * 1024 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")


class WorkerError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _obj(props=None, required=()):
    return {"type": "object", "properties": props or {}, "required": list(required)}


COMMANDS = [
    ("court.status", "Состояние Court: корпус, правовые данные, происхождение", _obj(), 120),
    ("court.search", "Поиск по правовому корпусу",
     _obj({"query": {"type": "string", "minLength": 1, "maxLength": 2000},
           "mode": {"type": "string", "enum": ["fts", "reference", "temporal"]}}, ["query"]), 120),
    ("court.document", "Документ корпуса", _obj({"doc_uid": STR}, ["doc_uid"]), 60),
    ("court.coverage", "Покрытие правовых категорий", _obj({"category": STR}), 120),
    ("court.verify_citation", "Проверка ссылки на норму",
     _obj({"citation": {"type": "string", "minLength": 1, "maxLength": 2000}, "event_date": STR}, ["citation"]),
     120),
    ("court.case_create", "Новое дело",
     _obj({"title": {"type": "string", "minLength": 1, "maxLength": 300},
           "description": {"type": "string", "minLength": 1, "maxLength": 20000}, "language": STR},
          ["title", "description"]), 300),
    ("court.case_list", "Дела пользователя", _obj(), 60),
    ("court.case_get", "Сводка дела", CASE, 60),
    ("court.case_analyze", "Анализ дела и проверка ссылок", CASE, 300),
    ("court.case_simulate", "Моделирование процесса", _obj({"case_id": STR, "n_runs": RUNS}, ["case_id"]), 900),
    ("court.case_justice", "Оценка DKP Justice", CASE, 600),
    ("court.case_strategy", "Отчёт о стратегии", CASE, 600),
    ("court.case_settlement", "Варианты мирового соглашения", CASE, 600),
    ("court.case_forecast", "Прогноз с оценкой надёжности", _obj({"case_id": STR, "n_runs": RUNS}, ["case_id"]),
     900),
    ("court.case_report", "Отчёт по делу для экспорта", CASE, 600),
    ("court.evidence_add", "Добавить доказательство (текст)",
     _obj({"case_id": STR, "kind": {"type": "string", "minLength": 1, "maxLength": 100},
           "title": {"type": "string", "minLength": 1, "maxLength": 300},
           "content_text": {"type": "string", "maxLength": 200000}}, ["case_id", "kind", "title"]), 300),
    ("court.legal_sources", "Источники правовых данных: издатель, лицензия, условия", _obj(), 30),
    ("court.legal_status", "Версии правовых данных", _obj(), 60),
    ("court.legal_acquire", "Получить правовые данные из официального источника (с согласия)",
     _obj({"source_id": STR, "consent": {"type": "boolean", "enum": [True]}}, ["source_id", "consent"]), 3600),
    ("court.legal_import", "Импорт файлов, полученных пользователем",
     _obj({"source_id": STR, "origin_url": STR,
           "files": {"type": "array", "maxItems": MAX_IMPORT_FILES,
                     "items": _obj({"name": STR, "data": STR}, ["name", "data"])}}, ["source_id", "files"]), 900),
    ("court.legal_rollback", "Вернуть предыдущую версию источника", _obj({"source_id": STR}, ["source_id"]), 120),
    ("court.legal_verify", "Проверить целостность правовых данных", _obj(), 300),
    ("court.legal_provenance", "Журнал происхождения правовых данных", _obj({"source_id": STR}), 60),
    ("court.corpus_refresh", "Собрать корпус из активных версий и перестроить индекс", _obj(), 1800),
    # программа юридической валидации (S-25 §8.5)
    ("court.validation_status", "Валидация: состояние программы", _obj(), 60),
    ("court.validation_import", "Валидация: импорт обезличенных дел (JSON)",
     _obj({"name": STR, "data": STR}, ["data"]), 600),
    ("court.validation_predict", "Валидация: слепые прогнозы по делам без прогноза",
     _obj({"case_id": STR, "n_runs": RUNS}), 3600),
    ("court.validation_packet", "Валидация: пакет для независимого юриста (без решения суда)",
     _obj({"case_id": STR}, ["case_id"]), 60),
    ("court.validation_reviews_add", "Валидация: оценки независимых юристов",
     _obj({"reviews": {"type": "array", "minItems": 1, "maxItems": 10000, "items": {"type": "object"}}},
          ["reviews"]), 300),
    ("court.validation_report", "Валидация: сравнение с решениями судов, точность и неопределённость",
     _obj({"level": {"type": "integer", "minimum": 1, "maximum": 6}}), 600),
    ("court.ai_status", "ИИ через DKP OS: разрешение и поставщик", _obj(), 30),
    ("court.ai_propose", "ИИ через DKP OS: предложения утверждений по делу (не решение)",
     _obj({"case_id": {"type": "string", "minLength": 1}, "seed": {"type": "integer", "minimum": 0}},
          ["case_id"]), 900),
    ("court.validation_reproduce", "Валидация: повторить прогноз и сравнить",
     _obj({"case_id": STR}, ["case_id"]), 600),
]
MAX_VALIDATION_IMPORT = 50 * 1024 * 1024


PERMISSIONS = {cid: ["read", "write"] for cid in (
    "court.case_create", "court.evidence_add", "court.legal_import", "court.legal_rollback", "court.corpus_refresh",
    "court.validation_import", "court.validation_predict", "court.validation_reviews_add",
    "court.validation_report")}         # отчёт раскрывает решения судов — это запись
PERMISSIONS["court.legal_acquire"] = ["read", "write", "net"]

KEY_SECRET = "case_master_keys"     # секрет модуля в хранилище DKP OS: «court.case_master_keys»
KEY_MARKER = ".key_store"           # в каталоге данных Court: ключи дел могут находиться в хранилище DKP OS
KEY_FORMAT = "DKPK2:"
ENCRYPTED_TABLES = ("cases", "case_files", "validation_cases", "validation_reviews")   # данные под ключами дел


def _host_code(exc):
    """Код отказа DKP OS на запрос модуля; обрыв канала и тайм-аут — ``unavailable``."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and code else "unavailable"


class DkpOsAIProvider:
    """Поставщик ИИ Court внутри DKP OS (COURT-F15): запрос — службой DKP OS ``ai.generate`` (локальный инференс
    DKP-ACE). Материалы дела всегда помечаются конфиденциальными (``confidential``); ``external`` — False: внешнему
    поставщику DKP OS их без отдельного права ``ai.external`` не передаёт, а Court это право не запрашивает.
    Происхождение последнего ответа (поставщик, модель, seed) — в ``last_provenance``."""
    name = "dkp-os"
    external = False
    live_tested = False

    def __init__(self, ctx, seed=0):
        self.ctx, self.seed = ctx, int(seed)
        self.last_provenance = {}
        self.model = "dkp-ace"

    def complete(self, system, user, *, temperature=0.2, max_tokens=1500):
        try:
            r = self.ctx.request("ai.generate", {"system": system, "prompt": user, "seed": self.seed,
                                                 "temperature": float(temperature),
                                                 "max_tokens": max(1, min(int(max_tokens), 4096)),
                                                 "confidential": True}, timeout=900)
        except Exception as e:
            raise WorkerError(_host_code(e), f"ИИ через DKP OS: {e}") from None
        self.last_provenance = dict(r.get("provenance") or {})
        self.model = str(self.last_provenance.get("model") or self.model)
        return r.get("answer") or ""


class HostKeyStore:
    """Мастер-ключи дел Court в хранилище секретов DKP OS (COURT-F10) через службы хоста ``secret.get``/``secret.set``.

    Хранилище для ``privacy.casestore.KeyRing(store=...)``: ``load()`` возвращает ключи или ``None`` («ключей нет,
    можно создать»), ``save(keys)`` записывает. Файл ``.master_key`` рядом с данными не создаётся; существующий
    переносится в хранилище и удаляется только после проверки чтением.

    Метка ``.key_store`` пишется **до** первой записи в хранилище: с ней недоступность хранилища или пропажа ключей
    при сохранённых делах — отказ, новый ключ не создаётся (дела не теряются, QA-002-002-R1). Без метки содержимое
    хранилища (например, от прежней установки) не используется."""

    def __init__(self, ctx, data_dir):
        self.ctx, self.data_dir = ctx, data_dir
        self.marker = os.path.join(data_dir, KEY_MARKER)
        self.keyfile = os.path.join(data_dir, ".master_key")

    @property
    def marked(self):
        return os.path.exists(self.marker)

    @classmethod
    def select(cls, ctx, data_dir):
        """Хранилище ключей для ``CourtApp``: ``HostKeyStore``, если DKP OS выдаёт модулю секреты; ``None`` (файл
        ключа — прежний режим Court), если секреты модулю не выданы или хранилище недоступно, а ключи в хранилище
        ещё не переносились. После переноса недоступность хранилища — отказ ``unavailable``."""
        store = cls(ctx, data_dir)
        granted = {str(p).split(":", 1)[0] for p in getattr(ctx, "granted", ())}
        if not store.marked and not {"secret.read", "secret.write"} <= granted:
            return None
        try:
            store._get()
        except WorkerError as e:
            if store.marked:
                raise WorkerError("unavailable", f"ключи дел находятся в хранилище секретов DKP OS, а оно не выдаёт "
                                                 f"их ({e.code}): дела не открываются, новый ключ не создаётся") from None
            return None
        return store

    def _get(self):
        try:
            r = self.ctx.request("secret.get", {"name": KEY_SECRET}, timeout=120)
        except Exception as e:
            raise WorkerError(_host_code(e), f"secret.get: {e}") from None
        value = r.get("value") if isinstance(r, dict) else None
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _encode(keys):
        return KEY_FORMAT + ",".join(base64.b64encode(bytes(k)).decode("ascii") for k in keys)

    @staticmethod
    def _decode(value):
        if not value.startswith(KEY_FORMAT):
            raise WorkerError("failed", "ключи дел в хранилище DKP OS — неизвестный формат")
        keys = [base64.b64decode(part) for part in value[len(KEY_FORMAT):].split(",") if part]
        if not keys or any(len(k) != 32 for k in keys):
            raise WorkerError("failed", "ключи дел в хранилище DKP OS повреждены")
        return keys

    def _has_cases(self):
        import sqlite3
        db = os.path.join(self.data_dir, "cases.db")
        if not os.path.exists(db):
            return False
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                       for t in ENCRYPTED_TABLES if t in tables)
        except sqlite3.Error:
            return True             # не удалось убедиться, что дел нет, — считаем, что есть
        finally:
            con.close()

    def _migrate(self):
        from .privacy.casestore import KeyRing
        keys = KeyRing._read_keyfile(self.keyfile)
        self.save(keys)
        if self._get() != self._encode(keys):
            raise WorkerError("failed", "перенос ключей дел в хранилище DKP OS не подтверждён чтением")
        os.remove(self.keyfile)
        return keys

    def load(self):
        if not self.marked:
            return self._migrate() if os.path.exists(self.keyfile) else None
        value = self._get()
        if value:
            keys = self._decode(value)
            if os.path.exists(self.keyfile):     # перенос был прерван после записи: хранилище подтвердило ключи
                os.remove(self.keyfile)
            return keys
        if os.path.exists(self.keyfile):         # метка есть, запись в хранилище не состоялась
            return self._migrate()
        if self._has_cases():
            raise WorkerError("failed", "ключей дел нет в хранилище секретов DKP OS (удалены или отозваны): "
                                        "сохранённые дела не расшифровать; новый ключ не создаётся")
        return None

    def save(self, keys):
        if not self.marked:
            with open(self.marker, "w", encoding="utf-8") as f:
                f.write("dkp-secrets\n")
        try:
            self.ctx.request("secret.set", {"name": KEY_SECRET, "value": self._encode(keys)}, timeout=120)
        except Exception as e:
            raise WorkerError(_host_code(e), f"ключи дел не записаны в хранилище DKP OS: {e}") from None


class CourtWorker:
    def __init__(self, ctx):
        self.ctx = ctx
        state = ctx.state_dir or os.environ.get("DKP_MODULE_STATE") or ""
        if not state:
            raise WorkerError("unavailable", "нет постоянного каталога модуля")
        self.data_dir = os.path.join(state, "court")
        self._app = None
        self.key_store = None

    # ------------------------------------------------------------------ протокол загрузчика
    def commands(self):
        # ни одна команда не объявлена общей: материалы дел и данные Court — только по действию пользователя
        return [{"id": cid, "title": title, "params": params, "timeout": timeout, "category": "DKP Court",
                 "permissions": PERMISSIONS.get(cid, ["read"])}
                for cid, title, params, timeout in COMMANDS]

    def call(self, method, params):
        fn = getattr(self, "cmd_" + method.split(".", 1)[-1], None) if method.startswith("court.") else None
        if fn is None or method not in {c[0] for c in COMMANDS}:
            raise WorkerError("not_found", f"нет команды {method}")
        try:
            return _plain(fn(params))
        except WorkerError:
            raise
        except AuthError as e:
            raise WorkerError("permission_denied", str(e)) from None
        except ValidationError as e:
            raise WorkerError("invalid_params", str(e)) from None
        except acquisition.AcquisitionError as e:
            raise WorkerError("failed", str(e)) from None
        except StudyError as e:
            raise WorkerError(e.code, str(e)) from None

    def shutdown(self):
        if self._app is not None:
            for db in (getattr(self._app.store, "db", None), getattr(self._app.case_store, "db", None)):
                try:
                    db.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------ приложение
    @property
    def app(self):
        if self._app is None:
            os.makedirs(self.data_dir, exist_ok=True)
            extractor = pdf_layout.CachedExtractor(pdf_layout.extract_pymupdf,
                                                   cache_dir=os.path.join(self.data_dir, "pdf-cache"))
            self.key_store = HostKeyStore.select(self.ctx, self.data_dir)
            app = CourtApp(data_dir=self.data_dir, local_mode=True, build_corpus=False, pdf_extractor=extractor,
                           key_store=self.key_store)
            app._legal_data = acquisition.LegalDataStore(os.path.join(self.data_dir, "legal_data"),
                                                         fetch=self._fetch)
            app.ensure_corpus()
            self._app = app
        return self._app

    def _fetch(self, url):
        """Загрузка через службу DKP OS ``net.fetch`` (у процесса модуля сети нет)."""
        r = self.ctx.request("net.fetch", {"url": url})
        if "data" in r:
            return base64.b64decode(r["data"])
        handle, buf, offset = r["handle"], bytearray(), 0
        try:
            while True:
                part = self.ctx.request("net.read", {"handle": handle, "offset": offset})
                data = base64.b64decode(part["data"])
                buf += data
                offset += len(data)
                if part.get("eof") or not data:
                    return bytes(buf)
        finally:
            try:
                self.ctx.request("net.close", {"handle": handle})
            except Exception:
                pass

    def _case(self, case_id):
        app = self.app
        return app._require_case(app._actor(None), case_id, "read_case")

    # ------------------------------------------------------------------ ИИ через DKP OS (COURT-F15)
    def cmd_ai_status(self, p):
        granted = set(getattr(self.ctx, "granted", ()) or ())
        allowed = "ai.generate" in granted
        return {"ai_generate": allowed, "external_allowed": "ai.external" in granted,
                "provider": "dkp-os (DKP-ACE)" if allowed else "rule-based",
                "note": "ИИ — только через DKP OS (локальный инференс DKP-ACE); материалы дел помечаются "
                        "конфиденциальными и внешнему поставщику не передаются" if allowed else
                        "ИИ через DKP OS не разрешён: Court работает детерминированным ядром без ИИ"}

    def cmd_ai_propose(self, p):
        if "ai.generate" not in set(getattr(self.ctx, "granted", ()) or ()):
            raise WorkerError("permission_denied", "ИИ через DKP OS не разрешён: одобрите модулю право ai.generate "
                                                   "(Инструменты → «Подсистемы…»)")
        case = self._case(p["case_id"])
        provider = DkpOsAIProvider(self.ctx, seed=p.get("seed") or 0)
        outcome = propose_assertions(ProviderRegistry(provider), "assertion_extractor", "local", case)
        return {"case_id": p["case_id"], "validated": outcome.validated,
                "proposals": outcome.payload if outcome.validated else None, "errors": list(outcome.errors),
                "provenance": provider.last_provenance, "seed": provider.seed, "status": "experimental",
                "note": "Предложения ИИ — не факты и не решение: состояния утверждений определяет детерминированное "
                        "ядро Court, применение — отдельное решение человека"}

    # ------------------------------------------------------------------ корпус
    def cmd_status(self, p):
        app = self.app
        prov = os.path.join(self.data_dir, "corpus", "provenance.json")
        try:
            with open(prov, encoding="utf-8") as f:
                provenance = json.load(f)
        except (OSError, ValueError):
            provenance = None
        return {"corpus": app.corpus_stats(), "provenance": provenance, "legal_data": app.legal_data.status(),
                "data_dir": self.data_dir,
                # где мастер-ключи дел: хранилище секретов DKP OS или файл рядом с данными (секреты не выданы)
                "key_store": "dkp-secrets" if self.key_store is not None else "file"}

    def cmd_search(self, p):
        return self.app.corpus_search(p["query"], p.get("mode") or "fts")

    def cmd_document(self, p):
        d = self.app.corpus_document(p["doc_uid"])
        if d.get("error"):
            raise WorkerError("not_found", f"документ {p['doc_uid']} не найден")
        return d

    def cmd_coverage(self, p):
        return self.app.coverage_report(p.get("category"))

    def cmd_verify_citation(self, p):
        return self.app.verify_citation(p["citation"], p.get("event_date"))

    # ------------------------------------------------------------------ дела
    def cmd_case_create(self, p):
        return self.app.create_case(None, p["title"], p["description"], p.get("language") or "auto")

    def cmd_case_list(self, p):
        app = self.app
        actor = app._actor(None)
        return {"cases": app.case_store.list_cases_for(actor.user_id, app.auth.memberships_of(actor))}

    def cmd_case_get(self, p):
        return self._case(p["case_id"]).summary()

    def cmd_case_analyze(self, p):
        return self.app.analyze_case(None, p["case_id"])

    def cmd_case_simulate(self, p):
        return self.app.run_simulation(None, p["case_id"], int(p.get("n_runs") or 1))

    def cmd_case_justice(self, p):
        return self.app.dkp_justice(None, p["case_id"])

    def cmd_case_strategy(self, p):
        return self.app.strategy_report(None, p["case_id"])

    def cmd_case_settlement(self, p):
        return self.app.settlement_options(None, p["case_id"])

    def cmd_case_forecast(self, p):
        return self.app.reliable_forecast(None, p["case_id"], int(p.get("n_runs") or 10))

    def cmd_case_report(self, p):
        return self.app.export_report(None, p["case_id"])

    def cmd_evidence_add(self, p):
        return self.app.add_evidence(None, p["case_id"], p["kind"], p["title"], content_text=p.get("content_text"))

    # ------------------------------------------------------------------ правовые данные
    def cmd_legal_sources(self, p):
        out = []
        for s in acquisition.SOURCES.values():
            out.append({"id": s.id, "kind": s.kind, "title": s.title, "publisher": s.publisher, "method": s.method,
                        "url": s.url, "terms_url": s.terms_url, "license": s.license,
                        "redistribution": s.redistribution, "attribution": s.attribution, "network": s.network})
        return {"sources": out}

    def cmd_legal_status(self, p):
        return {"sources": self.app.legal_data.status()}

    def cmd_legal_acquire(self, p):
        if p.get("consent") is not True:
            raise WorkerError("permission_denied", "загрузка данных из сети — только с согласия пользователя")
        sid = p["source_id"]

        def progress(text):
            self.ctx.emit("legal.progress", {"source": sid, "text": str(text)[:500]})
        return self.app.legal_data.acquire(sid, consent=True, cancel=self.ctx.cancelled, progress=progress)

    def cmd_legal_import(self, p):
        files = p.get("files") or []
        if not files or len(files) > MAX_IMPORT_FILES:
            raise WorkerError("invalid_params", "нужен хотя бы один файл (не больше 50)")
        tmp = tempfile.mkdtemp(prefix=".dkp-import-", dir=self.data_dir if os.path.isdir(self.data_dir) else None)
        total, paths = 0, []
        try:
            for f in files:
                name = str(f.get("name", ""))
                if not SAFE_NAME.match(name) or name in (".", ".."):
                    raise WorkerError("invalid_params", f"недопустимое имя файла: {name!r}")
                data = base64.b64decode(f.get("data", ""), validate=True)
                total += len(data)
                if total > MAX_IMPORT_BYTES:
                    raise WorkerError("invalid_params", "файлы больше допустимого объёма")
                path = os.path.join(tmp, name)
                with open(path, "xb") as out:
                    out.write(data)
                paths.append(path)
            return self.app.legal_data.import_local(p["source_id"], paths, origin_url=p.get("origin_url") or "")
        finally:
            for path in paths:
                try:
                    os.remove(path)
                except OSError:
                    pass
            try:
                os.rmdir(tmp)
            except OSError:
                pass

    def cmd_legal_rollback(self, p):
        return {"active": self.app.legal_data.rollback(p["source_id"])}

    def cmd_legal_verify(self, p):
        return self.app.legal_data.verify()

    def cmd_legal_provenance(self, p):
        return {"records": self.app.legal_data.provenance(p.get("source_id"))}

    def cmd_corpus_refresh(self, p):
        return self.app.refresh_corpus()


    # ------------------------------------------------------------------ юридическая валидация (S-25 §8.5)
    @property
    def study(self):
        if getattr(self, "_study", None) is None:
            self._study = ValidationStudy(self.app.case_store)
        return self._study

    def _corpus_state(self):
        """Состояние правовой базы для происхождения прогноза: хеш описания корпуса и версии источников."""
        import hashlib
        prov = os.path.join(self.data_dir, "corpus", "provenance.json")
        try:
            with open(prov, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            digest = None
        versions = {s["id"]: s.get("active") for s in self.app.legal_data.status()}
        return {"provenance_sha256": digest, "documents": self.app.corpus_stats().get("documents"),
                "legal_data": versions}

    def cmd_validation_status(self, p):
        return self.study.status()

    def cmd_validation_import(self, p):
        try:
            raw = base64.b64decode(p["data"], validate=True)
        except (ValueError, TypeError):
            raise WorkerError("invalid_params", "данные — base64") from None
        if len(raw) > MAX_VALIDATION_IMPORT:
            raise WorkerError("invalid_params", f"файл больше {MAX_VALIDATION_IMPORT // (1024 * 1024)} МБ")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise WorkerError("invalid_params", "файл — не JSON в UTF-8") from None
        return self.study.import_cases(data)

    def cmd_validation_predict(self, p):
        study = self.study
        predict = court_predictor(self.app, self._corpus_state())
        ids = [p["case_id"]] if p.get("case_id") else [c for c in study.case_ids() if study.prediction(c) is None]
        done = []
        for i, cid in enumerate(ids):
            materials = study.materials(cid)
            prediction, state = predict(materials, {"n_runs": p.get("n_runs") or 10})
            rec = study.record_prediction(cid, prediction, state)
            done.append({"case_id": cid, "verdict": prediction.get("verdict"), "abstain": prediction.get("abstain"),
                         "after_reveal": rec["after_reveal"]})
            if i % 10 == 9:
                self.ctx.emit("validation.progress", {"done": i + 1, "total": len(ids)})
        return {"predicted": len(done), "results": done[:500]}

    def cmd_validation_packet(self, p):
        return self.study.review_packet(p["case_id"])

    def cmd_validation_reviews_add(self, p):
        return self.study.add_reviews(p["reviews"])

    def cmd_validation_report(self, p):
        return self.study.report(p.get("level"))

    def cmd_validation_reproduce(self, p):
        return self.study.reproduce(p["case_id"], court_predictor(self.app, self._corpus_state()))


def _plain(value):
    """Результат — только данные JSON (объекты фасада приводятся к словарям и строкам)."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=lambda o: getattr(o, "__dict__", str(o))))


def entry(ctx):
    return CourtWorker(ctx)
