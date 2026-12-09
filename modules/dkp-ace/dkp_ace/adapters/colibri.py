# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Адаптер Colibri (DKP-ACE-DEV-002 §2): иерархический MoE-движок.

Изучен фактический исходный код JustVugg/colibri (Apache-2.0, совместима
с AGPL): чистый C-движок с иерархией «горячие эксперты в VRAM (CUDA/
Vulkan), тёплые в RAM, холодные стримятся с NVMe»; управление — `coli`
(Python-лаунчер) с `coli serve` — OpenAI-совместимый HTTP API (SSE),
`coli stop`, `coli doctor`, `coli status`.

Реализовано в адаптере (интерфейс документирован и технически доступен):
* обнаружение установленных моделей (каталог моделей colibri);
* управление запуском/остановкой (`coli serve`/`coli stop` + сигналы);
* конфигурации RAM/VRAM/SSD: --ram/--vram/--auto-tier/--gpu/--ctx;
* потоковая генерация (SSE /v1/chat/completions);
* отмена генерации (закрытие потока освобождает слот — слоты
  освобождаются при cancellation, docs/api.md);
* аппаратная телеметрия (GET /health + Prometheus /metrics);
* регистрация фактических возможностей движка (engine_kind=colibri_moe).

Большие MoE-модели GLM (сотни ГБ) в среде разработки НЕ требуются и НЕ
скачиваются (§2): реальный запуск — на целевой машине пользователя по
инструкции docs/INSTALL_COBRI... (см. docs/INSTALL_RU.md §6). Тесты:
контрактный stub-сервер по документированному API + инструкции.
"""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Optional

from dkp_ace.adapters.service_process import release, spawn
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.ports import (GenerateRequest, GenerationChunk,
                           InferenceCapabilities)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ColibriServer:
    """Управление процессом `coli serve` (дочерний процесс, loopback)."""

    GRACEFUL_DEADLINE = 8.0

    def __init__(self, launcher_path: str, model_path: str,
                 port: int = 0, ram_gb: float = 0.0, vram_mb: int = -1,
                 auto_tier: bool = False, gpu: str = "", ctx: int = 4096,
                 models_dir: str = "", process_port=None):
        # DKP OS (ACE-P01): процесс запускает DKP OS через порт tasks хоста
        self.process_port = process_port
        self._managed = None
        self.launcher = launcher_path        # путь к исполняемому `coli`
        self.model_path = model_path
        self.port = port or _free_port()
        self.ram_gb = ram_gb
        self.vram_mb = vram_mb                # -1 = авто по VRAM (тиринг)
        self.auto_tier = auto_tier
        self.gpu = gpu                        # "" | "cuda" | "vulkan" | "cpu"
        self.ctx = ctx
        self.models_dir = models_dir
        self.api_key = f"local-{os.urandom(12).hex()}"   # только в памяти
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def build_argv(self) -> list[str]:
        """Аргументы запуска (фактические флаги — проверяемо по cmdline)."""
        argv = [self.launcher, "serve",
                "--host", "127.0.0.1", "--port", str(self.port)]
        if self.model_path:
            argv += ["--model", self.model_path]
        if self.ram_gb > 0:
            argv += ["--ram", f"{self.ram_gb:g}"]
        if self.vram_mb >= 0:
            argv += ["--vram", str(self.vram_mb)]
        if self.auto_tier:
            argv += ["--auto-tier"]
        if self.gpu:
            argv += ["--gpu", self.gpu]
        argv += ["--ctx", str(self.ctx)]
        if self.models_dir:
            argv += ["--dir", self.models_dir]
        return argv

    def start(self, max_wait_seconds: float = 60.0) -> dict:
        """Запустить `coli serve` (токен через env, loopback-only)."""
        with self._lock:
            if self.running:
                return {"status": "already_running", "port": self.port}
            if not os.path.isfile(self.launcher):
                raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                            f"Colibri launcher не найден: {self.launcher} "
                            "(docs/INSTALL_RU.md §6)")
            if self.model_path and not os.path.exists(self.model_path):
                raise Error(ErrorCode.MODEL_NOT_FOUND,
                            f"Модель Colibri не найдена: {self.model_path}")
            env = dict(os.environ)
            env["COLI_API_KEY"] = self.api_key
            self._proc, self._managed = spawn(
                self.build_argv(), process_port=self.process_port,
                title="DKP-ACE: Colibri", env=env)
        deadline = time.monotonic() + max_wait_seconds
        try:
            while time.monotonic() < deadline:
                if self._proc is None or self._proc.poll() is not None:
                    code = self._proc.returncode if self._proc else -1
                    with self._lock:
                        self._proc = None
                        managed, self._managed = self._managed, None
                    release(managed)
                    raise Error(
                        ErrorCode.INFERENCE_UNAVAILABLE,
                        f"coli serve завершился с кодом {code}")
                if self.health_ok():
                    return {"status": "started", "port": self.port,
                            "pid": self._proc.pid}
                time.sleep(0.5)
        except Exception:
            self.stop()
            raise
        self.stop()
        raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                    f"coli serve не ответил за {max_wait_seconds:.0f} с")

    def stop(self) -> dict:
        """Остановка: `coli stop` (документированный путь) → SIGTERM →
        SIGKILL; без сирот."""
        with self._lock:
            proc, self._proc = self._proc, None
            managed, self._managed = getattr(self, "_managed", None), None
        if proc is None or proc.poll() is not None:
            release(managed)
            return {"status": "not_running"}
        try:
            return self._stop_process(proc)
        finally:
            release(managed)

    def _stop_process(self, proc) -> dict:
        # 1) документированная остановка одним из способов
        try:
            subprocess.run([self.launcher, "stop"], capture_output=True,
                           timeout=self.GRACEFUL_DEADLINE)
        except Exception:  # noqa: BLE001 — ниже сигнальный путь
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=self.GRACEFUL_DEADLINE)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5.0)
            except Exception:  # noqa: BLE001 — остановка обязательна
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        return {"status": "stopped", "pid": proc.pid}

    def health_ok(self) -> bool:
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/health", method="GET")
            request.add_header("Authorization", f"Bearer {self.api_key}")
            with urllib.request.urlopen(request, timeout=3) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    # -- HTTP (loopback only, Bearer) ---------------------------------------------

    def request(self, method: str, path: str, payload: Optional[dict] = None,
                timeout: float = 180.0, stream: bool = False):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode() if payload \
            else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("Authorization", f"Bearer {self.api_key}")
        if stream:
            return urllib.request.urlopen(request, timeout=timeout)
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            body = resp.read()
            return json.loads(body.decode("utf-8")) if body else {}

    # -- телеметрия -----------------------------------------------------------------

    def telemetry(self) -> dict:
        """Аппаратная телеметрия сервера: /health (счётчики) + /metrics
        (Prometheus: гистограммы очереди/первого токена/вызова движка).
        Отсутствие метрик — честный unknown, не выдуманные числа."""
        result: dict = {"status": "unavailable"}
        try:
            result = {"health": self.request("GET", "/health")}
        except Exception as exc:  # noqa: BLE001
            return {"status": "unavailable",
                    "reason": f"{type(exc).__name__}"}
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/metrics", method="GET")
            request.add_header("Authorization", f"Bearer {self.api_key}")
            with urllib.request.urlopen(request, timeout=5) as resp:
                result["metrics"] = _parse_prometheus(
                    resp.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 — метрики опциональны
            result["metrics_status"] = "unknown"
        return result


def _parse_prometheus(text: str) -> dict:
    """Разбор Prometheus-текста: *_sum/_count гистограмм и калибры."""
    metrics: dict = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        name, value = parts[0], parts[1]
        try:
            metrics[name] = float(value)
        except ValueError:
            continue
    return metrics


class ColibriProvider:
    """InferencePort поверх `coli serve` (OpenAI-совместимый SSE)."""

    provider = "colibri"

    def __init__(self, server: ColibriServer, model_name: str = "",
                 context_limit: int = 8192):
        self._server = server
        self._model_name = model_name or os.path.basename(server.model_path)
        self._context_limit = context_limit

    @property
    def server(self) -> ColibriServer:
        return self._server

    def capabilities(self) -> InferenceCapabilities:
        available = self._server.running and self._server.health_ok()
        return InferenceCapabilities(
            provider=self.provider, available=available,
            model=self._model_name if available else "",
            quantization="colibri-tier" if available else "",
            context_limit=self._context_limit,
            streaming=True, cancellation=True, deterministic_seed=False,
            engine_kind="colibri_moe",
            note="Иерархический MoE-движок Colibri (Apache-2.0): горячие "
                 "эксперты в VRAM, тёплые в RAM, холодные — стриминг с "
                 "NVMe; модели пользователь устанавливает отдельно")

    def health(self) -> dict:
        running = self._server.running
        return {"provider": self.provider,
                "status": "ok" if running and self._server.health_ok()
                          else "unavailable",
                "port": self._server.port,
                "model": self._model_name if running else ""}

    def generate(self, request: GenerateRequest, token=None,
                 on_chunk=None) -> GenerationChunk:
        if not self._server.running:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "coli serve не запущен")
        messages = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        payload = {"model": self._model_name, "messages": messages,
                   "max_tokens": request.max_tokens,
                   "temperature": request.temperature,
                   "top_p": request.top_p, "stream": True}
        parts: list[str] = []
        total_tokens = 0
        finish_reason = "stop"
        try:
            response = self._server.request(
                "POST", "/v1/chat/completions", payload, stream=True,
                timeout=300.0)
            try:
                for raw_line in response:
                    if token is not None and token.cancelled:
                        # закрытие потока освобождает слот движка
                        # (docs/api.md: slot … until cancellation)
                        response.close()
                        finish_reason = "cancelled"
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data: "):
                        continue
                    data = line[6:]
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    delta = (chunk.get("choices") or [{}])[0].get(
                        "delta", {})
                    piece = delta.get("content", "")
                    if piece:
                        parts.append(piece)
                        total_tokens += 1
                        if on_chunk:
                            on_chunk(GenerationChunk(text=piece, tokens=1))
            finally:
                try:
                    response.close()
                except Exception:  # noqa: BLE001
                    pass
        except (urllib.error.URLError, OSError) as exc:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        f"coli serve недоступен: {type(exc).__name__}"
                        ) from exc
        if on_chunk:
            on_chunk(GenerationChunk(text="", tokens=0, finished=True,
                                     finish_reason=finish_reason))
        return GenerationChunk(text="".join(parts), tokens=total_tokens,
                                finished=True,
                                finish_reason=finish_reason)


def discover_models(models_dir: str) -> list[dict]:
    """Обнаружение установленных моделей Colibri в каталоге моделей
    (каждая модель — подкаталог с чекпойнтом; большие веса не качаем)."""
    found: list[dict] = []
    if not models_dir or not os.path.isdir(models_dir):
        return found
    for name in sorted(os.listdir(models_dir)):
        path = os.path.join(models_dir, name)
        if not os.path.isdir(path):
            continue
        has_weights = any(
            os.path.getsize(os.path.join(path, f)) > 1 << 20
            for f in os.listdir(path)
            if os.path.isfile(os.path.join(path, f)))
        found.append({
            "name": name, "path": path,
            "has_weights": has_weights,
            "status": "installed" if has_weights else "partial",
        })
    return found
