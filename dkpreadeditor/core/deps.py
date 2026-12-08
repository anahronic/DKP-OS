# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Менеджер зависимостей DKP OS и подсистем (S-26): пользователь не устанавливает библиотеки вручную.

* **Группы** — ``dependencies.json``: обязательные (основа DKP OS и встроенных подсистем) и необязательные
  (обучение DKP-ACE на PyTorch, сервер Community Hub, разработка); крупные загрузки — только с согласия.
* **Проверка**: установленные версии против файла группы (``имя==версия``, маркеры платформы), отсутствующие и
  несовпадающие пакеты.
* **План** (``pip install --dry-run --report``): что будет установлено, лицензии (из метаданных пакетов, до
  установки), размер загрузки (по фактическим файлам), конфликты.
* **Защита Stable 1.5.0.** Stable запускается из того же окружения Python, поэтому версии, закреплённые в её
  файлах требований, — ограничения: план, меняющий их, отклоняется до установки.
* **Установка** — со снимком окружения; при сбое или непрошедшей проверке после установки — откат к снимку.
* **Лицензии**: несовместимая с AGPL-3.0-or-later — отказ до установки; неизвестная — предупреждение.
* Каждое действие — в журнал аудита.

Модуль не импортирует Qt. Целевое окружение — интерпретатор ``python`` (по умолчанию текущий): pip запускается
как ``python -m pip --python <цель>``.
"""
from __future__ import annotations

import importlib.metadata as md
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import platform as P
from .api import ContractError
from .licenses import classify, license_text, norm

MANIFEST = "dependencies.json"
REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)\s*==\s*([^\s;#]+)\s*(?:;\s*([^#]+))?")


@dataclass
class Group:
    id: str
    title: str
    file: str
    required: bool = False
    consent: bool = False
    dev: bool = False
    index_url: str = ""
    purpose: str = ""
    required_by: list = field(default_factory=list)

    def describe(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "title", "file", "required", "consent", "dev", "index_url",
                                               "purpose", "required_by")}


def _marker_ok(marker: str | None) -> bool:
    if not marker:
        return True
    try:
        from packaging.markers import Marker
        return Marker(marker).evaluate()
    except Exception:  # noqa: BLE001 — непонятный маркер: требование считается применимым
        return True


class DependencyManager:
    def __init__(self, root, *, python: str | None = None, audit=None, state_dir=None, extra_pip_args=(),
                 runner=None, head_size=None):
        self.root = Path(root).resolve()
        self.python = os.path.abspath(python or sys.executable)
        self.audit = audit
        self.state_dir = Path(state_dir) if state_dir else None
        self.extra_pip_args = list(extra_pip_args)
        self._run = runner or self._subprocess
        self._head_size = head_size or _http_size
        self.manifest = json.loads((self.root / MANIFEST).read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ группы и требования
    def groups(self) -> list[Group]:
        return [Group(**{k: g[k] for k in g if k in Group.__dataclass_fields__}) for g in self.manifest["groups"]]

    def group(self, gid: str) -> Group:
        for g in self.groups():
            if g.id == gid:
                return g
        raise ContractError("not_found", f"группа зависимостей {gid!r} не найдена")

    def requirements(self, file: str, _seen=None) -> list[tuple[str, str]]:
        """``[(имя, версия)]`` файла требований с вложенными ``-r``; требования с неподходящим маркером опускаются."""
        seen = _seen or set()
        path = (self.root / file).resolve()
        if path in seen or not path.exists():
            return []
        seen.add(path)
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("-r "):
                out += self.requirements(str(path.parent.relative_to(self.root) / s[3:].strip()), seen)
                continue
            m = REQ_LINE.match(s)
            if m and _marker_ok(m.group(3)):
                out.append((m.group(1), m.group(2)))
        return out

    def _installed(self) -> dict:
        """{норм. имя: версия} целевого окружения."""
        if os.path.normcase(os.path.abspath(self.python)) == os.path.normcase(os.path.abspath(sys.executable)):
            return {norm(d.metadata["Name"]): d.version for d in md.distributions() if d.metadata["Name"]}
        r = self._pip(["list", "--format=json"], check=True)
        return {norm(x["name"]): x["version"] for x in json.loads(r.stdout or "[]")}

    def status(self, gid: str) -> dict:
        g = self.group(gid)
        have = self._installed()
        items = []
        for name, want in self.requirements(g.file):
            got = have.get(norm(name))
            base = want.split("+")[0]
            state = "missing" if got is None else ("ok" if got.split("+")[0] == base else "mismatch")
            items.append({"name": name, "wanted": want, "installed": got, "state": state})
        return {"group": g.describe(), "satisfied": all(i["state"] == "ok" for i in items), "items": items,
                "missing": [i["name"] for i in items if i["state"] != "ok"]}

    def missing_required(self) -> list[str]:
        return [g.id for g in self.groups() if g.required and not self.status(g.id)["satisfied"]]

    # ------------------------------------------------------------------ защита Stable
    def protected(self) -> dict:
        """{норм. имя: версия}, закреплённые Stable (её файлы требований в общем окружении)."""
        out = {}
        for rel in self.manifest.get("protect", []):
            p = self.root / rel
            if not p.exists():
                continue
            for line in p.read_text(encoding="utf-8").splitlines():
                m = REQ_LINE.match(line.strip())
                if m and _marker_ok(m.group(3)):
                    out[norm(m.group(1))] = m.group(2)
        return out

    # ------------------------------------------------------------------ pip
    def _subprocess(self, argv, timeout):
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=P.popen_flags())

    def _pip(self, args, *, check=False, timeout=3600):
        argv = [sys.executable, "-m", "pip", "--disable-pip-version-check", "--no-input", "--python", self.python,
                *args]
        r = self._run(argv, timeout)
        if check and r.returncode != 0:
            raise ContractError("failed", "pip: " + (r.stderr or r.stdout or "").strip()[-600:])
        return r

    def _install_args(self, g: Group, constraints_file: str | None) -> list:
        args = ["install", "-r", str(self.root / g.file)]
        cons = self.root / self.manifest.get("constraints", "constraints.txt")
        if cons.exists() and not g.index_url:
            args += ["-c", str(cons)]
        if constraints_file:
            args += ["-c", constraints_file]
        if g.index_url:
            args += ["--index-url", g.index_url]
        return args + self.extra_pip_args

    def _protect_file(self) -> str | None:
        pins = self.protected()
        if not pins:
            return None
        fd, path = tempfile.mkstemp(prefix="dkp-stable-pins-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(f"{n}=={v}" for n, v in sorted(pins.items())) + "\n")
        return path

    def plan(self, gid: str) -> dict:
        """Что установит группа: пакеты, лицензии, размер, конфликты со Stable. Ничего не устанавливает."""
        g = self.group(gid)
        pins = self.protected()
        cfile = self._protect_file()
        fd, report = tempfile.mkstemp(prefix="dkp-pip-report-", suffix=".json")
        os.close(fd)
        try:
            r = self._pip(self._install_args(g, cfile) + ["--dry-run", "--quiet", "--report", report])
            if r.returncode != 0:
                text = (r.stderr or r.stdout or "").strip()
                conflict = "conflict" in text.lower() or "ResolutionImpossible" in text
                return {"group": gid, "ok": False, "install": [], "conflicts": [text[-800:]] if conflict else [],
                        "error": text[-800:], "total_size": 0, "unknown_sizes": 0}
            data = json.loads(Path(report).read_text(encoding="utf-8") or "{}")
        finally:
            for p in (cfile, report):
                if p:
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
        items, conflicts, total, unknown = [], [], 0, 0
        for it in data.get("install", []):
            meta = it.get("metadata", {})
            name, version = meta.get("name", ""), meta.get("version", "")
            url = (it.get("download_info") or {}).get("url", "")
            size = self._size(url)
            if size is None:
                unknown += 1
            else:
                total += size
            lic = license_text(meta)
            pinned = pins.get(norm(name))
            if pinned and pinned.split("+")[0] != version.split("+")[0]:
                conflicts.append(f"{name}: Stable требует {pinned}, план — {version}")
            items.append({"name": name, "version": version, "size": size, "license": lic,
                          "license_class": classify(lic), "url": url})
        bad = [i for i in items if i["license_class"] == "incompatible"]
        return {"group": gid, "ok": not conflicts and not bad, "install": items, "conflicts": conflicts,
                "incompatible": [f"{i['name']}: {i['license']}" for i in bad],
                "unknown_licenses": [i["name"] for i in items if i["license_class"] == "unknown"],
                "total_size": total, "unknown_sizes": unknown, "error": ""}

    def _size(self, url: str) -> int | None:
        if not url:
            return None
        if url.startswith("file:"):
            from urllib.parse import unquote, urlparse
            path = unquote(urlparse(url).path)
            if re.match(r"^/[A-Za-z]:", path):
                path = path[1:]
            try:
                return os.path.getsize(path)
            except OSError:
                return None
        return self._head_size(url)

    # ------------------------------------------------------------------ установка и откат
    def snapshot(self) -> dict:
        return self._installed()

    def install(self, gid: str, *, consent: bool = False, actor: str = "user") -> dict:
        """Установить группу: план (защита Stable, лицензии) → снимок → установка → проверка; сбой — откат."""
        g = self.group(gid)
        if g.consent and not consent:
            raise ContractError("permission_denied", f"группа «{g.title}» загружается только с согласия пользователя")
        plan = self.plan(gid)
        if not plan["ok"]:
            reason = "; ".join(plan["conflicts"] + plan.get("incompatible", [])) or plan["error"]
            self._audit(actor, "deps.install", gid, "deny", reason=reason[:400])
            raise ContractError("failed", "установка отклонена: " + reason[:600])
        if not plan["install"]:
            return {"ok": True, "installed": [], "rolled_back": False, "plan": plan}
        before = self.snapshot()
        self._save_snapshot(gid, before)
        cfile = self._protect_file()
        try:
            r = self._pip(self._install_args(g, cfile))
        finally:
            if cfile:
                try:
                    os.unlink(cfile)
                except OSError:
                    pass
        problem = ""
        if r.returncode != 0:
            problem = (r.stderr or r.stdout or "").strip()[-800:]
        else:
            st = self.status(gid)
            after = self.snapshot()
            changed_pins = [n for n, v in self.protected().items()
                            if n in before and after.get(n, v).split("+")[0] != v.split("+")[0]]
            if not st["satisfied"]:
                problem = "после установки не хватает: " + ", ".join(st["missing"])
            elif changed_pins:
                problem = "изменены версии Stable: " + ", ".join(changed_pins)
        if problem:
            rb = self.rollback(before)
            self._audit(actor, "deps.install", gid, "failed", reason=problem[:400], rolled_back=rb["ok"])
            return {"ok": False, "error": problem, "rolled_back": rb["ok"], "rollback": rb, "plan": plan}
        self._audit(actor, "deps.install", gid, "done", packages=[f"{i['name']}=={i['version']}" for i in plan["install"]],
                    size=plan["total_size"])
        return {"ok": True, "installed": plan["install"], "rolled_back": False, "plan": plan}

    def rollback(self, before: dict) -> dict:
        """Вернуть окружение к снимку: удалить добавленные пакеты и вернуть прежние версии изменённых."""
        now = self.snapshot()
        added = sorted(n for n in now if n not in before)
        changed = sorted(n for n in now if n in before and now[n] != before[n])
        errors = []
        if added:
            r = self._pip(["uninstall", "-y", *added])
            if r.returncode != 0:
                errors.append((r.stderr or "").strip()[-300:])
        if changed:
            r = self._pip(["install", "--no-deps", *[f"{n}=={before[n]}" for n in changed]] + self.extra_pip_args)
            if r.returncode != 0:
                errors.append((r.stderr or "").strip()[-300:])
        after = self.snapshot()
        ok = after == before
        return {"ok": ok, "removed": added, "restored": changed, "errors": errors}

    def _save_snapshot(self, gid: str, snap: dict):
        if self.state_dir is None:
            return
        from . import safefile
        self.state_dir.mkdir(parents=True, exist_ok=True)
        name = f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}-{gid}.json"
        safefile.write_text(self.state_dir / name, json.dumps(snap, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                            newline="\n")

    def _audit(self, actor, op, gid, decision, **meta):
        if self.audit is None:
            return
        try:
            self.audit.record(actor, op, f"deps:{gid}", decision, **meta)
        except Exception:
            pass


def _http_size(url: str) -> int | None:
    """Размер файла по заголовку Content-Length (HEAD); None — неизвестно."""
    if not url.startswith(("https://", "http://")):
        return None
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "dkp-os-deps"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            v = resp.headers.get("Content-Length")
            return int(v) if v else None
    except Exception:  # noqa: BLE001 — размер неизвестен
        return None


def human_size(n: int | None) -> str:
    if n is None:
        return "?"
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ГБ"
