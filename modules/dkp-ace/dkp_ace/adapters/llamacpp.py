# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Адаптер llama.cpp (ACE-R04): реальный локальный LLM-инференс.

Путь: локальный ``llama-server`` (llama.cpp) как ДОЧЕРНИЙ процесс,
доступ только через loopback HTTP (127.0.0.1; сеть для посторонних узлов
запрещена политикой — только net:host:127.0.0.1, ACE-R13).

Честность:
* нет двоичного llama-server / не запущен / модель не зарегистрирована
  => INFERENCE_UNAVAILABLE с точной причиной; никакого облачного
  fallback и никакой имитации ответов;
* модель привязывается к sha256/размеру/лицензии при регистрации
  (ModelService); загрузка несовместимого файла — явная ошибка;
* потоковая генерация через SSE (/v1/chat/completions, stream=true),
  отмена проверяется между кусками; дочерний процесс останавливается
  graceful → force (учёт для stop_all, ACE-R13);
* capabilities отражают фактическое состояние (движок gguf_llm).

Веса моделей НЕ входят в поставку: путь к GGUF регистрирует
пользователь (ACE-R01, docs/USER_GUIDE).
"""
from __future__ import annotations

import json
import os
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
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LlamaCppServer:
    """Управление дочерним процессом llama-server (жизненный цикл).

    Поддерживаемые движком конфигурации памяти (DEV-002 §1): GPU-слои в
    VRAM (--n-gpu-layers / -ngl), RAM (mmap по умолчанию — веса стримятся
    с SSD), mlock для фиксации в RAM, размер KV-кэша (--ctx-size / -c),
    CPU-потоки (--threads / -t). Аргументы фактического процесса доступны
    через build_argv() — план ПРОВЕРЯЕМ по cmdline процесса.
    """

    GRACEFUL_DEADLINE = 5.0

    def __init__(self, binary_path: str, model_path: str, port: int = 0,
                 threads: int = 0, ctx: int = 2048, gpu_layers: int = -1,
                 mlock: bool = False, embedding: bool = False,
                 process_port=None):
        # DKP OS (ACE-P01): процесс запускает DKP OS через порт tasks хоста
        self.process_port = process_port
        self._managed = None
        self.binary = binary_path
        self.model_path = model_path
        self.port = port or _free_port()
        self.threads = threads
        self.ctx = ctx
        self.gpu_layers = gpu_layers   # -1 = авто; 0 = только CPU (LLM на CPU)
        self.mlock = mlock
        # --embedding включает /v1/embeddings (embedding-модели GGUF)
        self.embedding = embedding
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def build_argv(self) -> list[str]:
        """Фактические аргументы запуска (проверяемо по /proc/<pid>/cmdline)."""
        argv = [self.binary, "-m", self.model_path,
                "--host", "127.0.0.1", "--port", str(self.port),
                "-c", str(self.ctx)]
        if self.threads:
            argv += ["-t", str(self.threads)]
        if self.gpu_layers >= 0:
            # 0 = слои НЕ выгружаются в VRAM: LLM исполняется на CPU
            argv += ["-ngl", str(self.gpu_layers)]
        if self.mlock:
            argv += ["--mlock"]
        if self.embedding:
            argv += ["--embedding"]
        return argv

    def start(self) -> dict:
        if not os.path.isfile(self.binary):
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        f"llama-server не найден: {self.binary}. "
                        "Соберите llama.cpp (docs/INSTALL_RU.md)")
        if not os.path.isfile(self.model_path):
            raise Error(ErrorCode.MODEL_NOT_FOUND,
                        f"Файл модели не найден: {self.model_path}")
        if self.running:
            return {"status": "already_running", "port": self.port}
        argv = self.build_argv()
        # env очищать нельзя (нужны системные библиотеки), но модель не
        # получает секретов ACE: переменные окружения не передаются в промпт
        self._proc, self._managed = spawn(argv, process_port=self.process_port,
                                          title="DKP-ACE: llama-server")
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                code = self._proc.returncode
                self._proc = None
                release(self._managed)
                self._managed = None
                raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                            f"llama-server завершился с кодом {code}")
            if self._health_ok():
                return {"status": "started", "port": self.port,
                        "pid": self._proc.pid, "argv": argv}
            time.sleep(0.3)
        self.stop()
        raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                    "llama-server не ответил за 60 секунд")

    def stop(self) -> dict:
        """Graceful (SIGTERM + дедлайн) → force (SIGKILL); без сирот."""
        with self._lock:
            proc, self._proc = self._proc, None
            managed, self._managed = getattr(self, "_managed", None), None
        if proc is None or proc.poll() is not None:
            release(managed)
            return {"status": "not_running"}
        try:
            proc.terminate()
            try:
                proc.wait(timeout=self.GRACEFUL_DEADLINE)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
            return {"status": "stopped", "pid": proc.pid}
        except Exception as exc:  # noqa: BLE001 — остановка обязательна
            try:
                proc.kill()
            except Exception:
                pass
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        f"Ошибка остановки llama-server: {exc}") from exc
        finally:
            release(managed)

    def _health_ok(self) -> bool:
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/health", method="GET")
            with urllib.request.urlopen(request, timeout=3) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def request(self, method: str, path: str, payload: Optional[dict] = None,
                timeout: float = 120.0, stream: bool = False):
        """HTTP-запрос к loopback-серверу (никаких внешних адресов)."""
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode() if payload \
            else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if stream:
            return urllib.request.urlopen(req, timeout=timeout)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return json.loads(body.decode("utf-8")) if body else {}


class LlamaCppProvider:
    """InferencePort поверх llama-server (OpenAI-совместимый streaming)."""

    provider = "llamacpp"

    def __init__(self, server: LlamaCppServer, model_name: str = "",
                 quantization: str = "", context_limit: int = 2048):
        self._server = server
        self._model_name = model_name or os.path.basename(server.model_path)
        self._quantization = quantization
        self._context_limit = context_limit

    @property
    def server(self) -> LlamaCppServer:
        return self._server

    def capabilities(self) -> InferenceCapabilities:
        available = self._server.running and self._server._health_ok()
        return InferenceCapabilities(
            provider=self.provider, available=available,
            model=self._model_name if available else "",
            quantization=self._quantization,
            context_limit=self._context_limit,
            streaming=True, cancellation=True, deterministic_seed=False,
            engine_kind="gguf_llm",
            note="Реальный llama.cpp (llama-server, loopback); "
                 "веса моделей пользователь устанавливает отдельно")

    def health(self) -> dict:
        running = self._server.running
        return {"provider": self.provider,
                "status": "ok" if running and self._server._health_ok()
                          else "unavailable",
                "port": self._server.port,
                "model": self._model_name if running else ""}

    def generate(self, request: GenerateRequest, token=None,
                 on_chunk=None) -> GenerationChunk:
        if not self._server.running:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "llama-server не запущен (start_backend)")
        messages = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        payload = {
            "model": self._model_name,
            "messages": messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "top_k": request.top_k,
            "top_p": request.top_p,
            "stream": True,
        }
        if request.seed is not None:
            payload["seed"] = request.seed
        text_parts: list[str] = []
        total_tokens = 0
        finish_reason = "stop"
        try:
            response = self._server.request(
                "POST", "/v1/chat/completions", payload, stream=True,
                timeout=180.0)
            try:
                for raw_line in response:
                    if token is not None and token.cancelled:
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
                    delta = (chunk.get("choices") or [{}])[0].get("delta", {})
                    piece = delta.get("content", "")
                    if piece:
                        text_parts.append(piece)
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
                        f"llama-server недоступен: {type(exc).__name__}"
                        ) from exc
        if on_chunk:
            on_chunk(GenerationChunk(text="", tokens=0, finished=True,
                                     finish_reason=finish_reason))
        return GenerationChunk(text="".join(text_parts), tokens=total_tokens,
                                finished=True, finish_reason=finish_reason)


class NullInferenceProvider:
    """Честная недоступность инференса (тесты и явный unavailable)."""

    provider = "null"

    def capabilities(self) -> InferenceCapabilities:
        return InferenceCapabilities(
            provider=self.provider, available=False, engine_kind="none",
            note="Движок не настроен: зарегистрируйте корпус (n-грамм) "
                 "или llama-server (LLM)")

    def health(self) -> dict:
        return {"provider": self.provider, "status": "unavailable"}

    def generate(self, request: GenerateRequest, token=None,
                 on_chunk=None) -> GenerationChunk:
        raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                    "Инференс недоступен (null provider)")
