# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Менеджер модулей DKP OS (S-25 §11, контракт 14, ADR-0019): единое управление подсистемами.

* **Источники**: встроенные модули (``modules/<id>/`` в составе DKP OS — уровень доверия ``bundled``) и
  установленные пользователем (``data_dir("modules")/installed/<id>/`` — ``external``).
* **Проверка**: схема манифеста, совместимость версий API (CT-PLG-001), конфликт идентификаторов.
* **Включение — только решением пользователя** с показом запрошенных прав (CT-PLG-004); одобренные права
  становятся правами модуля при сборке ``HostServices``.
* **Активация**: встроенный модуль ``in-process-ui`` — в процессе DKP OS, только через выданный
  ``HostServices``; модуль ``out-of-process`` (встроенный или внешний) — отдельный процесс в песочнице
  isolated через ``process_host`` (``module_host``), его код в процесс DKP OS не загружается.
  **Внешний модуль в процесс ядра не загружается никогда.** Исключение при активации или падение процесса
  модуля переводит модуль в ``failed`` с диагностикой и не мешает DKP OS (CT-PLG-002).
* **Отключение** снимает команды, подписки, задачи, права (CT-PLG-003); **удаление** — только внешних
  модулей; данные модуля удаляются только по явному решению.
* Каждое действие — в журнал аудита.

Модуль не импортирует Qt (виджет модуля создаёт оболочка по ``entry_widget``).
"""
from __future__ import annotations

import importlib
import json
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from . import redaction, safefile
from .api import API, ApiInfo, ContractError
from .plugins import check_manifest, compatible, load_manifest

BUNDLED, EXTERNAL = "bundled", "external"
IN_PROCESS, OUT_OF_PROCESS = "in-process-ui", "out-of-process"
MANIFEST = "dkp-plugin.json"
MAX_FAILURES = 3
MAX_PACKAGE = 200 * 1024 * 1024


@dataclass
class ModuleInfo:
    id: str
    path: str
    trust: str
    manifest: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)
    compatible: bool = False
    reasons: list = field(default_factory=list)
    enabled: bool = False
    granted: list = field(default_factory=list)
    state: str = "discovered"
    error: str = ""
    failures: int = 0
    activated_at: float | None = None
    host_panel: bool = False            # у модуля out-of-process есть панель DKP OS (host_panels)

    def describe(self) -> dict:
        m = self.manifest
        return {"id": self.id, "name": m.get("name", self.id), "version": m.get("version", ""),
                "license": m.get("license", ""), "description": m.get("description", ""), "trust": self.trust,
                "path": self.path, "isolation": m.get("isolation", ""), "permissions": list(m.get("permissions", [])),
                "granted": list(self.granted), "enabled": self.enabled, "state": self.state,
                "compatible": self.compatible, "problems": list(self.problems), "reasons": list(self.reasons),
                "error": self.error, "failures": self.failures,
                "widget": self.host_panel or bool(m.get("entry_widget") and m.get("isolation") == "in-process-ui")}


class ModuleManager:
    def __init__(self, data_dir, *, bundled_root=None, services_factory: Callable | None = None, audit=None,
                 api: ApiInfo | None = None, process_host=None, host_panels: dict | None = None):
        self.dir = Path(data_dir)
        self.installed = self.dir / "installed"
        self.bundled_root = Path(bundled_root) if bundled_root else None
        self.services_factory = services_factory
        self.audit = audit
        self.api = api or API
        self.process_host = process_host               # module_host.ProcessModuleHost — модули out-of-process
        # панели DKP OS для модулей out-of-process: id -> fn(services, parent); код модуля в них не загружается
        self.host_panels = dict(host_panels or {})
        self._lock = threading.RLock()
        self._modules: dict[str, ModuleInfo] = {}
        self._handles: dict[str, tuple] = {}         # id -> (PluginHandle, handle модуля)
        self.listeners: list = []

    # ------------------------------------------------------------------ состояние
    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    def _state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        data = {mid: {"enabled": m.enabled, "granted": m.granted, "failures": m.failures, "error": m.error[:2000],
                      "version": m.manifest.get("version", "")}
                for mid, m in self._modules.items()}
        self.dir.mkdir(parents=True, exist_ok=True)
        safefile.write_text(self.state_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n", newline="\n")

    def _audit(self, op, mid, decision="done", **meta):
        if self.audit is None:
            return
        try:
            self.audit.record("user", op, f"module:{mid}", decision, **meta)
        except Exception:
            if decision == "allow":
                raise ContractError("unavailable", "журнал аудита недоступен") from None

    def _notify(self):
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                pass

    # ------------------------------------------------------------------ обнаружение
    def _read(self, path: Path, trust: str) -> ModuleInfo | None:
        mf = path / MANIFEST
        if not mf.is_file():
            return None
        info = ModuleInfo(path.name, str(path), trust)
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            info.problems = [f"манифест не читается: {e}"]
            return info
        info.manifest = data if isinstance(data, dict) else {}
        info.id = str(info.manifest.get("id") or path.name)
        try:
            load_manifest(mf)
        except Exception:
            pass
        info.problems = check_manifest(info.manifest)
        if not info.problems:
            info.compatible, info.reasons = compatible(info.manifest, self.api)
        info.state = "verified" if not info.problems and info.compatible else "discovered"
        info.host_panel = info.manifest.get("isolation") == OUT_OF_PROCESS and info.id in self.host_panels
        return info

    def discover(self) -> list[dict]:
        with self._lock:
            found: dict[str, ModuleInfo] = {}
            roots = []
            if self.bundled_root is not None and self.bundled_root.is_dir():
                roots.append((self.bundled_root, BUNDLED))
            if self.installed.is_dir():
                roots.append((self.installed, EXTERNAL))
            for root, trust in roots:
                for child in sorted(root.iterdir()):
                    if not child.is_dir() or safefile.is_link(child):
                        continue
                    info = self._read(child, trust)
                    if info is None:
                        continue
                    if info.id in found:
                        info.problems.append(f"идентификатор {info.id!r} уже занят встроенным модулем")
                        info.id = f"{info.id}@{child.name}"
                    found[info.id] = info
            saved = self._state()
            for mid, info in found.items():
                st = saved.get(mid, {})
                info.enabled = bool(st.get("enabled")) and not info.problems
                info.granted = [p for p in st.get("granted", []) if p in info.manifest.get("permissions", [])]
                info.failures = int(st.get("failures", 0))
                info.error = str(st.get("error", ""))
                old = self._modules.get(mid)
                if mid in self._handles and old is not None:
                    info.state, info.activated_at = "active", old.activated_at
                elif info.enabled and info.state == "verified":
                    info.state = "failed" if info.failures >= MAX_FAILURES else "enabled"
            self._modules = found
            return [m.describe() for m in found.values()]

    def get(self, mid: str) -> ModuleInfo:
        m = self._modules.get(mid)
        if m is None:
            self.discover()
            m = self._modules.get(mid)
        if m is None:
            raise ContractError("not_found", f"модуль {mid!r} не найден")
        return m

    def list(self) -> list[dict]:
        with self._lock:
            if not self._modules:
                self.discover()
            return [m.describe() for m in self._modules.values()]

    # ------------------------------------------------------------------ включение и отключение
    def enable(self, mid: str, granted: list) -> dict:
        """Включить модуль с одобренными пользователем правами (подмножество запрошенных в манифесте)."""
        with self._lock:
            m = self.get(mid)
            if m.problems:
                raise ContractError("invalid_params", "манифест модуля с ошибками: " + "; ".join(m.problems))
            if not m.compatible:
                raise ContractError("unsupported_contract", "модуль несовместим: " + "; ".join(m.reasons))
            asked = set(m.manifest.get("permissions", []))
            extra = set(granted) - asked
            if extra:
                raise ContractError("permission_denied", f"права не запрошены модулем: {sorted(extra)}")
            # DKP-DEV-011-R1 (AT-26): права работающего модуля закреплены в его процессе (брокер звука, папки
            # плагинов, контекст) — изменённый набор, особенно отзыв, вступает в силу сразу: процесс завершается,
            # следующий запуск получает только новые права
            if mid in self._handles and sorted(granted) != sorted(m.granted):
                self.deactivate(mid)
                self._audit("module.grants_changed", mid, before=sorted(m.granted), after=sorted(granted))
            m.enabled, m.granted, m.failures, m.error = True, sorted(granted), 0, ""
            m.state = "active" if mid in self._handles else "enabled"     # unchanged grants: it keeps running
            self._save()
        self._audit("module.enable", mid, granted=sorted(granted), trust=m.trust)
        self._notify()
        return m.describe()

    def disable(self, mid: str) -> dict:
        with self._lock:
            m = self.get(mid)
            if mid in self._handles:
                self.deactivate(mid)
            m.enabled, m.state = False, "disabled"
            self._save()
        self._audit("module.disable", mid)
        self._notify()
        return m.describe()

    # ------------------------------------------------------------------ активация
    def activate(self, mid: str) -> dict:
        with self._lock:
            m = self.get(mid)
            if mid in self._handles:
                return m.describe()
            if not m.enabled:
                raise ContractError("permission_denied", "модуль не включён пользователем")
            if m.problems or not m.compatible:
                raise ContractError("unsupported_contract", "модуль не прошёл проверку")
            isolation = m.manifest.get("isolation")
            if isolation == OUT_OF_PROCESS:
                if self.process_host is None:
                    raise ContractError("unavailable", "модуль «out-of-process» в процесс DKP OS не загружается, а "
                                                       "хост модулей в отдельном процессе не подключён")
            elif m.trust != BUNDLED:
                raise ContractError("unavailable", "внешний модуль в процесс DKP OS не загружается — только "
                                                   "изоляция «out-of-process» (отдельный процесс в песочнице)")
            elif isolation != IN_PROCESS:
                raise ContractError("unavailable", f"неизвестная изоляция модуля: {isolation!r}")
            if self.services_factory is None:
                raise ContractError("unavailable", "службы хоста не подключены")
            plugin = None
            try:
                plugin = self.services_factory(m.manifest, list(m.granted), m)
                if isolation == OUT_OF_PROCESS:
                    handle = self.process_host.start(
                        m, plugin, on_exit=lambda status, why, mid=mid: self._process_exited(mid, status, why))
                else:
                    fn = self._entry(m, m.manifest["entry"])
                    handle = fn(plugin.services)
            except Exception as e:      # noqa: BLE001 — сбой модуля не роняет DKP OS (CT-PLG-002)
                if plugin is not None:
                    try:
                        plugin.deactivate()
                    except Exception:
                        pass
                m.failures += 1
                m.error = redaction.scrub(f"{type(e).__name__}: {e}\n" + traceback.format_exc(limit=8))
                m.state = "failed"
                self._save()
                self._audit("module.activate", mid, "failed", error=f"{type(e).__name__}: {e}"[:300])
                self._notify()
                raise ContractError("failed", f"модуль {mid} не активирован: {type(e).__name__}: {e}") from None
            self._handles[mid] = (plugin, handle)
            m.state, m.activated_at, m.error = "active", time.time(), ""
            self._save()
        self._audit("module.activate", mid, granted=list(m.granted))
        self._notify()
        return m.describe()

    def _process_exited(self, mid: str, status: str, reason: str):
        """Процесс модуля завершился не по решению DKP OS: снять команды и права, модуль — ``failed``."""
        with self._lock:
            item = self._handles.pop(mid, None)
            m = self._modules.get(mid)
            if item is not None:
                try:
                    item[0].deactivate()
                except Exception:
                    pass
            if item is not None:
                # аудит — до того, как состояние «failed» станет видно: наблюдатель не должен увидеть сбой без
                # записи в журнале (S-30 G: гонка в test_process_module_crash_is_contained под нагрузкой)
                self._audit("module.crash", mid, "failed", status=status, reason=str(reason)[:300])
            if m is not None and item is not None:
                m.failures += 1
                m.error = redaction.scrub(f"процесс модуля завершился: {status}\n{reason}")[:4000]
                m.state = "failed"
                self._save()
        if item is not None:
            self._notify()

    def _entry(self, m: ModuleInfo, spec: str):
        if m.manifest.get("isolation") != IN_PROCESS or m.trust != BUNDLED:
            raise ContractError("permission_denied", "код этого модуля в процесс DKP OS не загружается")
        modname, _, func = spec.partition(":")
        path = str(Path(m.path))
        if path not in sys.path:
            sys.path.insert(0, path)
        mod = importlib.import_module(modname)
        return getattr(mod, func)

    def widget_factory(self, mid: str):
        """Фабрика виджета модуля (``entry_widget``) или None. Вызывает оболочка: ``fn(services, parent)``."""
        m = self.get(mid)
        if mid not in self._handles:
            return None
        if m.manifest.get("isolation") == OUT_OF_PROCESS:
            return self.host_panels.get(mid)          # панель DKP OS (команды модуля), не код модуля
        spec = m.manifest.get("entry_widget")
        if not spec or m.manifest.get("isolation") != IN_PROCESS:
            return None
        return self._entry(m, spec)

    def services(self, mid: str):
        item = self._handles.get(mid)
        return item[0].services if item else None

    def deactivate(self, mid: str) -> bool:
        with self._lock:
            item = self._handles.pop(mid, None)
            m = self._modules.get(mid)
        if item is None:
            return False
        plugin, handle = item
        for obj in (handle, plugin):
            try:
                if obj is not None and hasattr(obj, "deactivate"):
                    obj.deactivate()
            except Exception as e:      # noqa: BLE001
                if m is not None:
                    m.error = f"отключение: {type(e).__name__}: {e}"
        if m is not None:
            m.state = "enabled" if m.enabled else "disabled"
            with self._lock:
                self._save()
        self._audit("module.deactivate", mid)
        self._notify()
        return True

    def activate_enabled(self) -> dict:
        """При запуске DKP OS: активировать включённые совместимые модули; сбой одного не мешает другим."""
        self.discover()
        out = {}
        for mid, m in list(self._modules.items()):
            if m.enabled and m.state == "enabled":
                try:
                    self.activate(mid)
                    out[mid] = "active"
                except ContractError as e:
                    out[mid] = e.message or e.code
        return out

    def deactivate_all(self):
        for mid in list(self._handles):
            self.deactivate(mid)

    def reset(self, mid: str) -> dict:
        """Восстановление после сбоев: снять счётчик ошибок, чтобы модуль снова можно было активировать."""
        with self._lock:
            m = self.get(mid)
            m.failures, m.error = 0, ""
            m.state = "enabled" if m.enabled else "verified"
            self._save()
        self._audit("module.reset", mid)
        self._notify()
        return m.describe()

    def diagnostics(self, mid: str) -> dict:
        m = self.get(mid)
        d = m.describe()
        item = self._handles.get(mid)
        if item is not None:
            s = item[0].services
            d["services"] = sorted(k for k in ("commands", "events", "storage", "permissions", "audit", "tasks",
                                               "workspaces", "git", "identity", "sandbox", "ui")
                                   if getattr(s, k, None) is not None)
            if hasattr(item[1], "diagnostics"):
                d["process"] = item[1].diagnostics()
        return d

    # ------------------------------------------------------------------ установка и удаление (внешние модули)
    def install(self, package) -> dict:
        """Установить внешний модуль из ZIP: безопасная распаковка (без путей наружу и ссылок, с пределом
        объёма), проверка манифеста; встроенный модуль заменить нельзя. Модуль остаётся выключенным."""
        package = Path(package)
        tmp = Path(tempfile.mkdtemp(prefix="dkp-module-"))
        try:
            with zipfile.ZipFile(package) as zf:
                infos = zf.infolist()
                if sum(i.file_size for i in infos) > MAX_PACKAGE:
                    raise ContractError("invalid_params", "пакет модуля слишком большой")
                for i in infos:
                    name = i.filename.replace("\\", "/")
                    p = PurePosixPath(name)
                    mode = (i.external_attr >> 16) & 0xFFFF
                    if p.is_absolute() or ".." in p.parts or (p.parts and ":" in p.parts[0]) or (mode & 0o170000) == 0o120000:
                        raise ContractError("invalid_params", f"недопустимый путь в пакете: {name!r}")
                zf.extractall(tmp)
            root = tmp
            entries = [c for c in tmp.iterdir()]
            if not (tmp / MANIFEST).exists() and len(entries) == 1 and entries[0].is_dir():
                root = entries[0]
            info = self._read(root, EXTERNAL)
            if info is None:
                raise ContractError("invalid_params", f"в пакете нет {MANIFEST}")
            if info.problems:
                raise ContractError("invalid_params", "манифест с ошибками: " + "; ".join(info.problems))
            bundled = self.bundled_root / info.id if self.bundled_root else None
            if bundled is not None and (bundled / MANIFEST).exists():
                raise ContractError("permission_denied", f"встроенный модуль {info.id} заменить нельзя")
            dest = self.installed / info.id
            if dest.exists():
                self.deactivate(info.id)
                safefile.remove_links_inside(dest)
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(root, dest, symlinks=True)
            safefile.remove_links_inside(dest)
        except zipfile.BadZipFile:
            raise ContractError("invalid_params", "пакет модуля — не ZIP") from None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self._audit("module.install", info.id, version=info.manifest.get("version", ""))
        self.discover()
        self._notify()
        return self.get(info.id).describe()

    def remove(self, mid: str, *, delete_data_dir=None) -> bool:
        """Удалить внешний модуль; ``delete_data_dir`` — каталог его данных, только по явному решению."""
        m = self.get(mid)
        if m.trust != EXTERNAL:
            raise ContractError("permission_denied", "встроенный модуль удалить нельзя — его можно отключить")
        self.deactivate(mid)
        path = Path(m.path)
        safefile.remove_links_inside(path)
        shutil.rmtree(path, ignore_errors=True)
        if delete_data_dir:
            safefile.remove_links_inside(delete_data_dir)
            shutil.rmtree(delete_data_dir, ignore_errors=True)
        with self._lock:
            self._modules.pop(mid, None)
            self._save()
        self._audit("module.remove", mid, data_removed=bool(delete_data_dir))
        self._notify()
        return True
