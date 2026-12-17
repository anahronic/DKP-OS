# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сервис моделей и движков (ACE-R04/R16).

* GGUF-модели: пользователь регистрирует ЛОКАЛЬНЫЙ файл; при регистрации
  вычисляются sha256/размер, проверяется свободное место на диске; веса
  НЕ входят в поставку и НЕ скачиваются автоматически (ACE-R01);
* n-грамм-модель: обучение на разрешённом корпусе пользователя (корпус
  тоже не входит в поставку; тесты используют синтетический);
* активный движок: ngram (всегда офлайн) или llamacpp (llama-server,
  loopback, дочерний процесс). Никакого скрытого переключения на облако;
* смена модели (ACE-R16): субъект, права, история и разрешённая память
  сохраняются; повторная инициализация движка — с уведомлением UI.
"""
from __future__ import annotations

import os
import re
from typing import Optional

from dkp_ace.adapters.llamacpp import (LlamaCppProvider, LlamaCppServer)
from dkp_ace.adapters.ngram import NGramEngine, NGramModel
from dkp_ace.domain import ModelInfo, new_id, sha256_hex
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.ports import (GenerateRequest, GenerationChunk,
                           InferenceCapabilities)

_GGUF_NAME = re.compile(
    r"(?P<family>[a-z0-9]+)[-_]?(?P<size>\d+(?:\.\d+)?)[bB]?[-_]"
    r".*?(?P<quant>q[0-8](_[a-z0-9]+)?)", re.IGNORECASE)


class ModelService:
    def __init__(self, ctx):
        self._ctx = ctx
        self._ngram = NGramEngine()
        self._llama: Optional[LlamaCppProvider] = None
        self._colibri = None    # ColibriProvider (DEV-002 §2)
        self._active = "ngram"

    # -- свойства ------------------------------------------------------------------

    @property
    def active_engine(self) -> str:
        return self._active

    @property
    def ngram(self) -> NGramEngine:
        return self._ngram

    @property
    def llama(self) -> Optional[LlamaCppProvider]:
        return self._llama

    @property
    def colibri(self):
        return self._colibri

    # -- каталог GGUF -----------------------------------------------------------------

    def register_gguf(self, path: str, license_label: str = "",
                      name: str = "") -> ModelInfo:
        """Зарегистрировать локальный GGUF-файл (веса не копируются).

        Проверяются: существование, размер, свободное место, sha256.
        Лицензия модели помечается явно; пользователь отвечает за
        соответствие лицензии использованию.
        """
        self._ctx.authorize("models.register", "models:*")
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            raise Error(ErrorCode.MODEL_NOT_FOUND, f"Файл не найден: {path}")
        size = os.path.getsize(path)
        if size < 1024:
            raise Error(ErrorCode.MODEL_INVALID,
                        "Файл слишком мал для GGUF-модели")
        with open(path, "rb") as fh:
            header = fh.read(4)
        if header != b"GGUF":
            raise Error(ErrorCode.MODEL_INVALID,
                        "Файл не является GGUF-моделью (нет сигнатуры GGUF)")
        free = self._disk_free(os.path.dirname(path))
        if free is not None and free < size // 10:
            raise Error(ErrorCode.MODEL_INVALID,
                        f"Недостаточно места на диске: свободно {free} байт")
        family, quant = self._parse_name(os.path.basename(path))
        info = ModelInfo(
            model_id=new_id(), name=name or os.path.basename(path),
            path=path, family=family, quantization=quant,
            context_limit=2048, sha256=self._file_sha256(path),
            size_bytes=size,
            license=license_label or "user-provided (проверьте лицензию)",
            verified=True)
        self._ctx.storage.model_save(info)
        self._ctx.bus.publish("ace.model.registered", {
            "model_id": info.model_id, "name": info.name,
            "sha256": info.sha256[:16] + "…"})
        return info

    def register_corpus(self, texts: list[str]) -> dict:
        """Обучить n-грамм-модель на разрешённом корпусе (реальные
        подсчёты частот; детерминированная сериализация JSON)."""
        self._ctx.authorize("models.register", "models:*")
        stats = self._ngram.model.train(texts)
        self._persist_ngram()
        self._ctx.bus.publish("ace.model.trained", stats)
        return stats

    def _persist_ngram(self) -> None:
        path = os.path.join(self._ctx.profile_dir, "ace",
                            "ngram_model.json")
        self._ngram.model.save(path)

    def load_persisted(self) -> bool:
        """Загрузить сохранённую n-грамм-модель при старте (если есть)."""
        path = os.path.join(self._ctx.profile_dir, "ace", "ngram_model.json")
        if not os.path.isfile(path):
            return False
        try:
            self._ngram.replace_model(NGramModel.load(path))
            return True
        except Exception:  # noqa: BLE001 — повреждённый файл = не обучена
            return False

    @staticmethod
    def _parse_name(filename: str) -> tuple[str, str]:
        match = _GGUF_NAME.search(filename)
        if match:
            return match.group("family").lower(), \
                match.group("quant").lower()
        return "", ""

    @staticmethod
    def _file_sha256(path: str) -> str:
        digest = sha256_hex(b"")
        import hashlib
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _disk_free(directory: str) -> Optional[int]:
        try:
            import psutil
            return psutil.disk_usage(directory).free
        except Exception:  # noqa: BLE001
            return None

    def models(self) -> list[ModelInfo]:
        self._ctx.authorize("models.register", "models:*")
        return self._ctx.storage.models()

    def remove_model(self, model_id: str) -> bool:
        self._ctx.authorize("models.remove", "models:*")
        info = self._ctx.storage.model_get(model_id)
        if info is None:
            raise Error(ErrorCode.MODEL_NOT_FOUND, "Модель не найдена")
        if self._llama and self._llama.server.model_path == info.path:
            self.stop_backend()
        return self._ctx.storage.model_delete(model_id)

    # -- LLM-бэкенды (llama.cpp и Colibri; DEV-002 §1/§2) ----------------------------

    def start_backend(self, model_id: str = "", threads: int = 0,
                      gpu_layers: int = -1, ctx: int = 0,
                      priority: str = "normal",
                      ram_gb: float = 0.0) -> dict:
        """Запустить llama-server (дочерний процесс, loopback) с
        ФАКТИЧЕСКИМИ параметрами плана: потоки (-t), GPU-слои (-ngl),
        контекст (-c), nice-приоритет процесса, RAM (mmap). Явное включение
        сети для 127.0.0.1 — сам запуск бэкенда (ACE-R13: только loopback).
        cpu_only-профиль запускает LLM НА CPU (gpu_layers=0), НЕ подменяя
        LLM статистической моделью (DEV-002 §1)."""
        # запуск локального LLM-бэкенда = явное включение режима
        # user:llm_enabled (грант политики user-llm-local)
        self._ctx.gate.authorize("user:llm_enabled", "backend.start",
                                 "net:host:127.0.0.1")
        self._ctx.storage.setting_set("allow_loopback_inference", True)
        if not model_id and self._ctx.storage.models():
            model_id = self._ctx.storage.models()[0].model_id
        info = self._ctx.storage.model_get(model_id)
        if info is None:
            raise Error(ErrorCode.MODEL_NOT_FOUND,
                        "Сначала зарегистрируйте GGUF-модель")
        binary = self._llamacpp_binary()
        if binary is None:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "llama-server не найден в PATH и не настроен "
                        "(llamacpp_binary); сборка — docs/INSTALL_RU.md")
        threads = max(1, int(threads or 1))
        ctx = max(512, int(ctx or min(info.context_limit, 4096)))
        # RAM-политика движка: веса мапятся с SSD через mmap (дефолт
        # llama.cpp; SSD — только хранение); --mlock НЕ используется:
        # фиксация страниц в RAM на машине с малым бюджетом убивает процесс
        server = LlamaCppServer(binary, info.path, threads=threads,
                                ctx=ctx, gpu_layers=gpu_layers,
                                mlock=False,
                                process_port=self._process_port())
        result = server.start()
        self._llama = LlamaCppProvider(server, model_name=info.name,
                                       quantization=info.quantization,
                                       context_limit=info.context_limit)
        self._active = "llamacpp"
        self._set_process_priority(server._proc, priority)
        # зафиксировать ФАКТИЧЕСКИ применённые параметры (аргументы процесса)
        self._ctx.resources.record_applied(
            plan=self._current_plan_for("llamacpp", threads, gpu_layers,
                                        ctx, priority),
            cmdline=tuple(server.build_argv()),
            device="cpu" if gpu_layers == 0 else "auto",
            threads=threads)
        self._ctx.bus.publish("ace.backend.started",
                              {"port": server.port,
                               "threads": threads, "gpu_layers": gpu_layers,
                               "ctx": ctx, "priority": priority})
        return result

    def _process_port(self):
        """DKP OS: процессы движков запускает DKP OS через порт tasks хоста
        (ACE-P01, контракт 8 1.1); автономный ACE — None."""
        port = getattr(getattr(self._ctx, "host", None), "tasks", None)
        return port if hasattr(port, "start_process") else None

    def start_colibri(self, model_path: str = "", ram_gb: float = 0.0,
                      vram_mb: int = -1, auto_tier: bool = True,
                      gpu: str = "", ctx: int = 4096,
                      priority: str = "normal") -> dict:
        """Запустить Colibri (`coli serve`): иерархический MoE-движок —
        горячие эксперты в VRAM, тёплые в RAM, холодные со стрима NVMe
        (DEV-002 §2). Модели пользователь устанавливает отдельно."""
        self._ctx.gate.authorize("user:llm_enabled", "backend.start",
                                 "net:host:127.0.0.1")
        self._ctx.storage.setting_set("allow_loopback_inference", True)
        from dkp_ace.adapters.colibri import ColibriProvider, ColibriServer
        launcher = self._colibri_launcher()
        if launcher is None:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "Colibri launcher (coli) не найден; установка — "
                        "docs/INSTALL_RU.md §6 (JustVugg/colibri, Apache-2.0)")
        if not model_path:
            model_path = self._colibri_default_model()
        server = ColibriServer(launcher, model_path, ram_gb=ram_gb,
                              vram_mb=vram_mb, auto_tier=auto_tier,
                              gpu=gpu or self._colibri_gpu(), ctx=ctx,
                              process_port=self._process_port())
        result = server.start(max_wait_seconds=120.0)
        self._colibri = ColibriProvider(
            server, model_name=os.path.basename(model_path) or "colibri",
            context_limit=ctx)
        self._active = "colibri"
        self._set_process_priority(server._proc, priority)
        self._ctx.resources.record_applied(
            plan=self._current_plan_for("colibri", 0, vram_mb, ctx,
                                        priority),
            cmdline=tuple(server.build_argv()),
            device=gpu or "auto", threads=0)
        self._ctx.bus.publish("ace.backend.started",
                              {"engine": "colibri", "port": server.port,
                               "ram_gb": ram_gb, "vram_mb": vram_mb,
                               "auto_tier": auto_tier})
        return result

    def stop_backend(self) -> dict:
        """Остановить ВСЕ LLM-бэкенды (llama.cpp и Colibri)."""
        self._ctx.authorize("backend.stop", "net:host:127.0.0.1")
        results = {}
        if self._llama is not None:
            results["llamacpp"] = self._llama.server.stop()
            self._llama = None
        if self._colibri is not None:
            results["colibri"] = self._colibri.server.stop()
            self._colibri = None
        if self._active in ("llamacpp", "colibri"):
            self._active = "ngram"
        if results:
            self._ctx.bus.publish("ace.backend.stopped", results)
        return results or {"status": "not_running"}

    def _current_plan_for(self, engine: str, threads: int, gpu_layers: int,
                           ctx: int, priority: str):
        """Собрать план, соответствующий ФАКТИЧЕСКИ запущенным флагам."""
        from .compute_plan import ComputePlan
        return ComputePlan(engine=engine,
                           device="cpu" if gpu_layers == 0 else "auto",
                           threads=threads, gpu_layers=max(gpu_layers, 0),
                           ctx_size=ctx, priority=priority,
                           reason="applied by backend start",
                           applied=True)

    def _set_process_priority(self, proc, priority: str) -> None:
        """Приоритет вычислительных задач: nice процесса бэкенда
        (interactive=0, normal=5, idle=15; DEV-002 §1)."""
        if proc is None:
            return
        try:
            import psutil
            nice = self._ctx.resources.nice_for(priority)
            psutil.Process(proc.pid).nice(nice)
        except Exception:  # noqa: BLE001 — nice не критичен (Windows)
            pass

    def _llamacpp_binary(self) -> Optional[str]:
        configured = self._ctx.storage.setting_get("llamacpp_binary", "")
        candidates = [configured] if configured else []
        candidates += [os.path.join(self._ctx.profile_dir, "ace",
                                    "bin", "llama-server")]
        import shutil
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                return candidate
        return shutil.which("llama-server")

    def _colibri_launcher(self) -> Optional[str]:
        configured = self._ctx.storage.setting_get("colibri_launcher", "")
        import shutil
        if configured and os.path.isfile(configured):
            return configured
        return shutil.which("coli")

    def _colibri_models_dir(self) -> str:
        from dkp_ace.adapters.colibri import discover_models
        configured = self._ctx.storage.setting_get("colibri_models_dir", "")
        if configured:
            return configured
        return os.path.join(os.path.expanduser("~"), "colibri-models")

    def _colibri_default_model(self) -> str:
        from dkp_ace.adapters.colibri import discover_models
        models = discover_models(self._colibri_models_dir())
        installed = [m for m in models if m.get("has_weights")]
        if not installed:
            raise Error(
                ErrorCode.MODEL_NOT_FOUND,
                "Модели Colibri не найдены; установите модель "
                "(docs/INSTALL_RU.md §6) и укажите путь")
        return installed[0]["path"]

    def _colibri_gpu(self) -> str:
        """Устройство Colibri по датчику: cuda/vulkan при наличии, иначе
        cpu (никаких выдуманных ускорителей)."""
        try:
            from dkp_ace.adapters.hardware import _gpus
            gpus = _gpus()
        except Exception:  # noqa: BLE001
            return "cpu"
        for gpu in gpus:
            if gpu.get("status") == "detected" and \
                    gpu.get("vendor") == "nvidia":
                return "cuda"
        return "cpu"

    def colibri_models(self) -> list[dict]:
        """Обнаружение установленных моделей Colibri (§2)."""
        from dkp_ace.adapters.colibri import discover_models
        return discover_models(self._colibri_models_dir())

    def colibri_telemetry(self) -> dict:
        """Аппаратная телеметрия Colibri (/health + /metrics; §2)."""
        if self._colibri is None:
            return {"status": "not_running"}
        return self._colibri.server.telemetry()

    # -- применение планов (Dynamic Compute Engine; DEV-002 §1) ------------------------

    def apply_decision(self, plan=None) -> dict:
        """ПРИМЕНИТЬ решение ResourceService к реальному исполнению.

        Изменение сигнатуры плана => реальный перезапуск бэкенда с новыми
        флагами (потоки/GPU-слои/контекст/приоритет). Без изменения
        сигнатуры — ничего не заявляется («applied»: False). Разговорный
        контекст сохраняется на уровне ChatService (честно: KV-кэш между
        процессами не переносится — история перепрефилливается)."""
        plan = plan or self._ctx.resources.decide(
            engine_hint=self._desired_engine())
        needs = self._ctx.resources.plan_needs_backend_restart(plan)
        if plan.engine == "ngram":
            self._active = "ngram"
            return {"applied": False, "engine": "ngram",
                    "reason": "офлайн-движок не требует бэкенда"}
        if not needs:
            # план уже фактически применяется текущим бэкендом
            return {"applied": False, "engine": plan.engine,
                    "reason": "текущий бэкенд уже соответствует плану"}
        # реальный перезапуск с новыми флагами
        model_id = ""
        if self._ctx.storage.models():
            model_id = self._ctx.storage.models()[0].model_id
        self.stop_backend()
        if plan.engine == "colibri":
            result = self.start_colibri(ram_gb=plan.ram_budget_gb,
                                        vram_mb=max(plan.gpu_layers, 0)
                                        * 512,
                                        auto_tier=True,
                                        ctx=min(plan.ctx_size, 8192),
                                        priority=plan.priority)
        else:
            result = self.start_backend(
                model_id=model_id, threads=plan.threads,
                gpu_layers=plan.gpu_layers, ctx=plan.ctx_size,
                priority=plan.priority, ram_gb=plan.ram_budget_gb)
        return {"applied": True, "engine": plan.engine,
                "plan": plan.to_dict(), "backend": result}

    def _desired_engine(self) -> Optional[str]:
        """Желаемый LLM-движок: активный, если бэкенд реально запущен."""
        if self._colibri is not None and self._colibri.server.running:
            return "colibri"
        if self._llama is not None and self._llama.server.running:
            return "llamacpp"
        return None

    # -- генерация (единая точка) -----------------------------------------------------

    def select_engine(self, engine: str) -> None:
        if engine not in ("ngram", "llamacpp", "colibri"):
            raise Error(ErrorCode.INVALID_SCHEMA,
                        "Движок: ngram | llamacpp | colibri")
        if engine == "llamacpp" and (self._llama is None or
                                     not self._llama.server.running):
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "llama.cpp-бэкенд не запущен (start_backend)")
        if engine == "colibri" and (self._colibri is None or
                                    not self._colibri.server.running):
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "Colibri-бэкенд не запущен (start_colibri)")
        self._active = engine

    def capabilities(self) -> list[InferenceCapabilities]:
        result = [self._ngram.capabilities()]
        if self._llama is not None:
            result.append(self._llama.capabilities())
        if self._colibri is not None:
            result.append(self._colibri.capabilities())
        return result

    def health(self) -> dict:
        return {"ngram": self._ngram.health(),
                "llamacpp": self._llama.health() if self._llama
                             else {"status": "not_configured"},
                "colibri": self._colibri.health() if self._colibri
                            else {"status": "not_configured"},
                "active": self._active,
                "runtime": self._ctx.resources.runtime.to_dict()}

    def generate(self, request: GenerateRequest, token=None,
                 on_chunk=None) -> GenerationChunk:
        """Генерация активным движком с проверкой прав. Отмена передаётся
        в движок; контекст ограничен (context_limit).

        Граница задачи (DEV-002 §1): перед генерацией применяется решение
        ResourceService (изменившаяся сигнатура плана => реальный
        перезапуск бэкенда с новыми флагами; разговорная история
        сохраняется на уровне ChatService — KV-кэш между процессами не
        переносится, история перепрефилливается; честно, без заявлений о
        «миграции вычислений»)."""
        self._ctx.authorize("inference.generate", "inference:*")
        if request.max_tokens > 4096:
            raise Error(ErrorCode.INVALID_SCHEMA, "max_tokens <= 4096")
        if len(request.prompt) > request.context_limit * 8:
            raise Error(ErrorCode.CONTEXT_OVERFLOW,
                        "Промпт превышает лимит контекста движка")
        self._apply_decision_on_boundary()
        if self._active == "llamacpp" and self._llama is not None:
            return self._llama.generate(request, token, on_chunk)
        if self._active == "colibri" and self._colibri is not None:
            return self._colibri.generate(request, token, on_chunk)
        return self._ngram.generate(request, token, on_chunk)

    def _apply_decision_on_boundary(self) -> None:
        """Применить решение планировщика НА ГРАНИЦЕ задачи (не в середине
        генерации): если сигнатура плана изменилась и LLM-бэкенд был
        активен — перезапустить его с новыми флагами; если бэкенда не
        было — ничего не делать (ngram работает всегда)."""
        try:
            plan = self._ctx.resources.decide(
                engine_hint=self._desired_engine())
            if self._desired_engine() is None:
                return      # без бэкенда нечего переконфигурировать
            if self._ctx.resources.plan_needs_backend_restart(plan):
                self.apply_decision(plan)
        except Error:
            # невозможность применить план не блокирует генерацию текущим
            # движком (честный лог — в resource_log)
            self._ctx.storage.resource_log_append(
                "boundary", "apply_decision failed; генерация продолжается"
                            " текущим движком", "skipped")
