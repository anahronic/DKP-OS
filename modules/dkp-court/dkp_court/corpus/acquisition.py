# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Данные законодательства — отдельно от программного кода (S-26, D-077).

Корпус DKP Court (реестр законов, полные тексты, протоколы Дикенократии) в исходный код модуля не входит:
право включить реестр Кнессета в публичный репозиторий не подтверждено (набор Knesset ODATA на data.gov.il
помечен «Other (Open)» без текста лицензии; условия зеркала Open Knesset не проверены). Данные получают:

* по сети из **разрешённых** источников — только действием пользователя, без обхода ограничений сайтов,
  с паузами между запросами: Knesset ODATA (официальный сервис Кнессета), репозиторий протоколов
  (закреплённый коммит, проверка SHA256SUMS);
* **локальным импортом** файлов, которые пользователь получил сам (например, тексты законов из
  Национальной базы законодательства, куда автоматический доступ закрыт защитой от ботов).

Каждое получение — **версия**: отдельный каталог, манифест SHA-256 всех файлов, запись в **реестре
происхождения** (источник, адрес, условия использования, лицензия, время, способ). Перед сборкой корпуса
активные версии **проверяются**; при расхождении сборка отклоняется. Версию можно сменить или откатить;
неактивные — удалить. Ничего не перезаписывается на месте: новая версия собирается во временном каталоге и
становится видимой только целиком.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

USER_AGENT = "DKP-Court-legal-data/0.2"
MAX_RESPONSE = 64 * 1024 * 1024
MAX_PAGES = 400
VERSION_RX = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")


class AcquisitionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Source:
    id: str
    kind: str                     # register | protocols | texts
    title: str
    publisher: str
    method: str                   # odata | git-archive | local
    url: str = ""
    terms_url: str = ""
    license: str = ""
    redistribution: str = ""      # можно ли включать в публичный репозиторий
    attribution: str = ""
    tables: Dict[str, str] = field(default_factory=dict)   # odata: таблица -> файл CSV
    commit: str = ""              # git-archive: закреплённый коммит
    sums_file: str = ""           # git-archive: файл контрольных сумм в репозитории
    patterns: tuple = ()          # local: допустимые имена файлов (регулярные выражения)
    network: bool = False


SOURCES: Dict[str, Source] = {s.id: s for s in (
    Source(
        id="knesset-register", kind="register",
        title="Реестр законов Израиля (KNS_IsraelLaw, KNS_IsraelLawBinding)",
        publisher="Кнессет — Knesset ODATA «מאגר פרלמנטרי נגיש»",
        method="odata", url="https://knesset.gov.il/Odata/ParliamentInfo.svc",
        terms_url="https://data.gov.il/terms-of-use",
        license=("data.gov.il: всемирная безвозмездная лицензия, коммерческое использование и распространение "
                 "разрешены с указанием источника; у набора Кнессета (data.gov.il, id «odata») — «Other (Open)» "
                 "без текста лицензии"),
        redistribution="не подтверждено — в репозиторий не включается, получается пользователем",
        attribution="Источник: Кнессет, Knesset ODATA (data.gov.il, «מאגר פרלמנטרי נגיש - ODATA»)",
        tables={"KNS_IsraelLaw": "kns_israel_law.csv", "KNS_IsraelLawBinding": "kns_israel_law_binding.csv"},
        network=True),
    Source(
        id="dkp-protocols", kind="protocols",
        title="Протоколы Дикенократии DKP-0…DKP-8, Кодекс планетарной синергии, глоссарий",
        publisher="github.com/anahronic/World", method="git-archive",
        url="https://codeload.github.com/anahronic/World/tar.gz/",
        terms_url="https://github.com/anahronic/World/blob/main/LICENSE",
        license="Apache-2.0", redistribution="разрешено (Apache-2.0, с уведомлением)",
        attribution="Dikenocracy, github.com/anahronic/World (Apache-2.0)",
        commit="aad3e86ca293d61c7c6d3a0a05741d23676f0e18", sums_file="SHA256SUMS.txt", network=True),
    Source(
        id="knesset-texts", kind="texts",
        title="Полные тексты законов (официальные публикации, PDF)",
        publisher="Национальная база законодательства Кнессета / Решумот", method="local",
        license=("законы не охраняются авторским правом (Закон об авторском праве 2007 г., ст. 6); "
                 "файлы получает пользователь — автоматический доступ к сайту закрыт защитой от ботов"),
        redistribution="тексты законов — общественное достояние; файлы — по источнику получения",
        attribution="Официальная публикация (Решумот / Национальная база законодательства)",
        patterns=(r"^[A-Za-z0-9_.-]+__ilid_\d{7}\.pdf$",)),
)}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def http_fetch(url: str, timeout: float = 60.0) -> bytes:
    """Только HTTPS; ответ ограничен ``MAX_RESPONSE`` байт."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise AcquisitionError(f"разрешены только адреса HTTPS: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — адрес из реестра источников
        data = r.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise AcquisitionError(f"ответ больше {MAX_RESPONSE} байт: {url}")
    return data


def _csv_value(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "True" if v else "False"
    return str(v)


class LegalDataStore:
    """Версии данных законодательства с проверкой целостности и реестром происхождения.

    ``fetch(url) -> bytes`` — сетевой доступ (по умолчанию HTTPS через urllib); ``delay`` — пауза между
    запросами к одному источнику; ``actor`` — кто выполняет действие (для реестра происхождения)."""

    def __init__(self, root: str, *, fetch: Optional[Callable[[str], bytes]] = None, delay: float = 0.5,
                 actor: str = "local-user", sources: Optional[Dict[str, Source]] = None):
        self.root = os.path.abspath(root)
        self.fetch = fetch or http_fetch
        self.delay = float(delay)
        self.actor = actor
        self.registry = dict(sources or SOURCES)
        os.makedirs(self._dir("sources"), exist_ok=True)

    # ------------------------------------------------------------------ пути и состояние
    def _dir(self, *parts) -> str:
        return os.path.join(self.root, *parts)

    def source(self, source_id: str) -> Source:
        try:
            return self.registry[source_id]
        except KeyError:
            raise AcquisitionError(f"неизвестный источник: {source_id!r}") from None

    def _active_map(self) -> Dict[str, str]:
        try:
            with open(self._dir("active.json"), encoding="utf-8") as f:
                data = json.load(f)
            return {k: v for k, v in data.items() if isinstance(v, str) and VERSION_RX.match(v)}
        except (OSError, ValueError):
            return {}

    def _write_json(self, path: str, data) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def _record(self, action: str, source: Source, version: str = "", **extra) -> dict:
        rec = {"at": utc_now(), "action": action, "actor": self.actor, "source": source.id, "version": version,
               "publisher": source.publisher, "url": source.url, "terms_url": source.terms_url,
               "license": source.license, **extra}
        with open(self._dir("provenance.jsonl"), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return rec

    def provenance(self, source_id: Optional[str] = None) -> List[dict]:
        out = []
        try:
            with open(self._dir("provenance.jsonl"), encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if source_id is None or rec.get("source") == source_id:
                        out.append(rec)
        except OSError:
            pass
        return out

    # ------------------------------------------------------------------ версии
    def versions(self, source_id: str) -> List[dict]:
        self.source(source_id)
        base = self._dir("sources", source_id)
        out = []
        if os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                if not VERSION_RX.match(name):
                    continue
                try:
                    with open(os.path.join(base, name, "manifest.json"), encoding="utf-8") as f:
                        m = json.load(f)
                except (OSError, ValueError):
                    continue
                m["active"] = self._active_map().get(source_id) == name
                out.append(m)
        return out

    def active(self, source_id: str) -> Optional[dict]:
        v = self._active_map().get(source_id)
        return next((m for m in self.versions(source_id) if m["version"] == v), None) if v else None

    def status(self) -> List[dict]:
        out = []
        for s in self.registry.values():
            act = self.active(s.id)
            out.append({**asdict(s), "active": act["version"] if act else None,
                        "files": len(act["files"]) if act else 0,
                        "bytes": sum(f["size"] for f in act["files"].values()) if act else 0,
                        "obtained_at": act["created_at"] if act else None,
                        "versions": len(self.versions(s.id))})
        return out

    def _new_version(self, source: Source, files_dir: str, method: str, origin: dict) -> dict:
        """Каталог ``files_dir`` (временный) становится новой версией целиком: манифест, перенос, запись."""
        files = {}
        for dirpath, dirnames, filenames in os.walk(files_dir):
            dirnames.sort()
            for fn in sorted(filenames):
                p = os.path.join(dirpath, fn)
                if os.path.islink(p) or not os.path.isfile(p):
                    raise AcquisitionError(f"не обычный файл: {fn}")
                rel = os.path.relpath(p, files_dir).replace(os.sep, "/")
                files[rel] = {"sha256": sha256_file(p), "size": os.path.getsize(p)}
        if not files:
            raise AcquisitionError("источник не дал ни одного файла")
        version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        existing = [v["version"] for v in self.versions(source.id)]
        if existing and version <= max(existing):
            # та же секунда (или часы ушли назад): порядок имён = порядок создания, на нём держится откат
            last = max(existing)
            version = f"{last[:-7]}-{(int(last[-6:], 16) + 1) % 0x1000000:06x}"
        manifest = {"source": source.id, "kind": source.kind, "version": version, "created_at": utc_now(),
                    "method": method, "origin": origin, "files": files, "license": source.license,
                    "attribution": source.attribution, "terms_url": source.terms_url}
        stage = os.path.join(os.path.dirname(files_dir), "version")
        os.makedirs(stage)
        shutil.move(files_dir, os.path.join(stage, "files"))
        self._write_json(os.path.join(stage, "manifest.json"), manifest)
        dest_parent = self._dir("sources", source.id)
        os.makedirs(dest_parent, exist_ok=True)
        os.rename(stage, os.path.join(dest_parent, version))      # видима только целиком
        self._record(method if method != "local" else "import", source, version, origin=origin,
                     files=len(files), bytes=sum(f["size"] for f in files.values()))
        self.activate(source.id, version)
        return manifest

    def activate(self, source_id: str, version: str) -> None:
        source = self.source(source_id)
        if not VERSION_RX.match(version) or not os.path.isdir(self._dir("sources", source_id, version)):
            raise AcquisitionError(f"нет версии {version!r} источника {source_id}")
        problems = self.verify_version(source_id, version)
        if problems:
            raise AcquisitionError("версия не прошла проверку целостности: " + "; ".join(problems[:5]))
        m = self._active_map()
        m[source_id] = version
        self._write_json(self._dir("active.json"), m)
        self._record("activate", source, version)

    def rollback(self, source_id: str) -> str:
        """Активировать предыдущую (более раннюю) версию."""
        cur = self._active_map().get(source_id)
        names = [v["version"] for v in self.versions(source_id)]
        older = [n for n in names if cur is None or n < cur]
        if not older:
            raise AcquisitionError("нет более ранней версии")
        self.activate(source_id, older[-1])
        return older[-1]

    def remove(self, source_id: str, version: str) -> None:
        source = self.source(source_id)
        if self._active_map().get(source_id) == version:
            raise AcquisitionError("активную версию удалить нельзя — сначала активируйте другую")
        path = self._dir("sources", source_id, version)
        if not VERSION_RX.match(version) or not os.path.isdir(path):
            raise AcquisitionError(f"нет версии {version!r}")
        shutil.rmtree(path)
        self._record("remove", source, version)

    # ------------------------------------------------------------------ целостность
    def verify_version(self, source_id: str, version: str) -> List[str]:
        base = self._dir("sources", source_id, version)
        try:
            with open(os.path.join(base, "manifest.json"), encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, ValueError) as e:
            return [f"манифест не читается: {e}"]
        problems = []
        files_dir = os.path.join(base, "files")
        listed = set(manifest.get("files", {}))
        for rel, meta in manifest.get("files", {}).items():
            p = os.path.join(files_dir, *rel.split("/"))
            if not os.path.isfile(p) or os.path.islink(p):
                problems.append(f"нет файла {rel}")
            elif sha256_file(p) != meta.get("sha256"):
                problems.append(f"изменён файл {rel}")
        for dirpath, _dirs, filenames in os.walk(files_dir):
            for fn in filenames:
                rel = os.path.relpath(os.path.join(dirpath, fn), files_dir).replace(os.sep, "/")
                if rel not in listed:
                    problems.append(f"лишний файл {rel}")
        return problems

    def verify(self) -> dict:
        """Проверка всех активных версий: ``{"ok": bool, "sources": {id: [проблемы]}}``."""
        res = {}
        for sid, version in self._active_map().items():
            if sid in self.registry:
                res[sid] = self.verify_version(sid, version)
        return {"ok": not any(res.values()), "sources": res}

    # ------------------------------------------------------------------ получение
    def acquire(self, source_id: str, *, consent: bool, cancel: Optional[Callable[[], bool]] = None,
                progress: Optional[Callable[[str], None]] = None) -> dict:
        """Получить данные из сети. Только по явному согласию пользователя (``consent=True``)."""
        source = self.source(source_id)
        if not source.network:
            raise AcquisitionError(f"источник {source_id} не загружается по сети — только локальный импорт")
        if not consent:
            raise AcquisitionError("загрузка данных из сети — только с согласия пользователя")
        work = tempfile.mkdtemp(prefix=".acquire-", dir=self.root)
        try:
            files = os.path.join(work, "files")
            os.makedirs(files)
            if source.method == "odata":
                origin = self._acquire_odata(source, files, cancel, progress)
            elif source.method == "git-archive":
                origin = self._acquire_git_archive(source, files, progress)
            else:
                raise AcquisitionError(f"неизвестный способ получения: {source.method}")
            return self._new_version(source, files, source.method, origin)
        except Exception as e:
            self._record("acquire-failed", source, error=f"{type(e).__name__}: {e}"[:500])
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _acquire_odata(self, source: Source, files: str, cancel, progress) -> dict:
        base = source.url.rstrip("/")
        counts, requests = {}, 0
        for table, filename in source.tables.items():
            url = f"{base}/{table}()?$format=json"
            rows, pages = [], 0
            while url:
                if cancel is not None and cancel():
                    raise AcquisitionError("остановлено пользователем")
                if pages >= MAX_PAGES:
                    raise AcquisitionError(f"{table}: больше {MAX_PAGES} страниц")
                data = json.loads(self.fetch(url).decode("utf-8"))
                requests += 1
                pages += 1
                value = data.get("value")
                if not isinstance(value, list):
                    raise AcquisitionError(f"{table}: неожиданный ответ ODATA")
                rows.extend(value)
                nxt = data.get("odata.nextLink")
                url = self._odata_next(base, nxt) if nxt else None
                if progress is not None:
                    progress(f"{table}: {len(rows)}")
                if url and self.delay:
                    time.sleep(self.delay)
            if not rows:
                raise AcquisitionError(f"{table}: пустая таблица")
            columns = [k for k in rows[0] if not k.startswith("odata.")]
            with open(os.path.join(files, filename), "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(columns)
                for r in rows:
                    w.writerow([_csv_value(r.get(c)) for c in columns])
            counts[table] = len(rows)
        return {"url": base, "tables": counts, "requests": requests}

    @staticmethod
    def _odata_next(base: str, nxt: str) -> str:
        """Следующая страница — только на том же сервисе (адрес из ответа не уводит на другой хост)."""
        url = urllib.parse.urljoin(base + "/", nxt)
        a, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(base)
        if (a.scheme, a.netloc) != (b.scheme, b.netloc) or not a.path.startswith(b.path):
            raise AcquisitionError(f"ссылка на следующую страницу ведёт за пределы источника: {nxt}")
        if "$format=" not in (a.query or ""):
            url += ("&" if a.query else "?") + "$format=json"
        return url

    def _acquire_git_archive(self, source: Source, files: str, progress) -> dict:
        if not re.fullmatch(r"[0-9a-f]{40}", source.commit):
            raise AcquisitionError("коммит источника должен быть закреплён полным хешем")
        url = source.url + source.commit
        data = self.fetch(url)
        if progress is not None:
            progress(f"архив {len(data)} байт")
        members: Dict[str, bytes] = {}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for m in tar.getmembers():
                if not m.isfile():
                    continue
                parts = m.name.split("/", 1)            # первый компонент — каталог архива
                if len(parts) != 2:
                    continue
                rel = parts[1]
                if rel == source.sums_file or rel.endswith(".md"):
                    if ".." in rel.split("/") or rel.startswith("/"):
                        raise AcquisitionError(f"опасный путь в архиве: {m.name}")
                    f = tar.extractfile(m)
                    members[rel] = f.read() if f is not None else b""
        sums_raw = members.get(source.sums_file)
        if sums_raw is None:
            raise AcquisitionError(f"в архиве нет {source.sums_file}")
        sums = {}
        for line in sums_raw.decode("utf-8").splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                sums[parts[1].strip()] = parts[0]
        taken, names = 0, set()
        for rel, digest in sorted(sums.items()):
            if not rel.endswith(".md"):
                continue
            content = members.get(rel)
            if content is None:
                raise AcquisitionError(f"в архиве нет файла из {source.sums_file}: {rel}")
            if hashlib.sha256(content).hexdigest() != digest:
                raise AcquisitionError(f"контрольная сумма не совпала: {rel}")
            name = posixpath.basename(rel)
            if name in names:
                raise AcquisitionError(f"повторяющееся имя файла: {name}")
            names.add(name)
            with open(os.path.join(files, name), "wb") as f:
                f.write(content)
            taken += 1
        with open(os.path.join(files, "SHA256SUMS.txt"), "wb") as f:
            f.write(sums_raw)
        if not taken:
            raise AcquisitionError("в архиве нет протоколов")
        return {"url": url, "commit": source.commit, "files_verified": taken}

    def import_local(self, source_id: str, paths, *, origin_url: str = "", note: str = "") -> dict:
        """Импорт файлов, полученных пользователем. Копии; оригиналы не меняются."""
        source = self.source(source_id)
        if isinstance(paths, (str, os.PathLike)):
            paths = [paths]
        work = tempfile.mkdtemp(prefix=".import-", dir=self.root)
        try:
            files = os.path.join(work, "files")
            os.makedirs(files)
            names = []
            for p in paths:
                p = os.path.abspath(p)
                items = ([os.path.join(p, n) for n in sorted(os.listdir(p))] if os.path.isdir(p) else [p])
                for item in items:
                    name = os.path.basename(item)
                    if os.path.islink(item) or not os.path.isfile(item):
                        raise AcquisitionError(f"не обычный файл: {name}")
                    if source.patterns and not any(re.match(rx, name) for rx in source.patterns):
                        raise AcquisitionError(f"имя файла не подходит источнику {source_id}: {name}")
                    if source.kind == "register" and name not in source.tables.values():
                        raise AcquisitionError(f"файл не из реестра: {name}")
                    if name in names:
                        raise AcquisitionError(f"повторяющееся имя файла: {name}")
                    shutil.copyfile(item, os.path.join(files, name))
                    names.append(name)
            origin = {"local": True, "origin_url": origin_url, "note": note[:500], "files": names}
            return self._new_version(source, files, "local", origin)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ------------------------------------------------------------------ сборка корпуса
    def assemble(self, corpus_dir: str) -> dict:
        """Разложить активные проверенные версии в каталог корпуса DKP Court (``register/``, ``protocols/``,
        ``texts/``). Каталог корпуса пересоздаётся; при нарушении целостности — отказ."""
        check = self.verify()
        if not check["ok"]:
            bad = {k: v for k, v in check["sources"].items() if v}
            raise AcquisitionError(f"нарушена целостность данных: {bad}")
        corpus_dir = os.path.abspath(corpus_dir)
        os.makedirs(corpus_dir, exist_ok=True)
        used, kinds = {}, {}
        for kind in ("register", "protocols", "texts"):
            target = os.path.join(corpus_dir, kind)
            if os.path.isdir(target):
                shutil.rmtree(target)
        for sid, version in self._active_map().items():
            source = self.registry.get(sid)
            if source is None:
                continue
            src = self._dir("sources", sid, version, "files")
            target = os.path.join(corpus_dir, source.kind)
            shutil.copytree(src, target, dirs_exist_ok=True)
            used[sid] = version
            manifest = self.active(sid) or {}
            kinds[source.kind] = {"source": sid, "publisher": source.publisher, "version": version,
                                  "obtained_at": manifest.get("created_at", ""), "method": manifest.get("method", ""),
                                  "license": source.license, "terms_url": source.terms_url,
                                  "attribution": source.attribution, "files": len(manifest.get("files", {}))}
        self._write_json(os.path.join(corpus_dir, "provenance.json"),
                         {"format": "dkp-court-corpus-provenance/1", "assembled_at": utc_now(), "kinds": kinds})
        return {"corpus_dir": corpus_dir, "sources": used}
