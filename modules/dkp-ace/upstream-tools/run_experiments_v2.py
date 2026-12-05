#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Прогон экспериментов E1–E5 (протокол v2) на реальных движках.

Оркестрация: чат-LLM (llama.cpp, GGUF) + embedding-LLM (llama.cpp,
GGUF, отдельный процесс) + нейротренер (torch CPU). Все измерения
фактические; отрицательные результаты сохраняются.

Запуск: python tools/run_experiments_v2.py
Требует: llama-server (LLAMA_BIN), чат-модель (CHAT_GGUF),
embedding-модель (EMBED_GGUF) — см. docs/INSTALL_RU.md.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

LLAMA_BIN = os.environ.get(
    "ACE_LLAMA_BIN", "/tmp/llamabuild/build/bin/llama-server")
CHAT_GGUF = os.environ.get("ACE_CHAT_GGUF", "/tmp/ace_model.gguf")
EMBED_GGUF = os.environ.get("ACE_EMBED_GGUF", "/tmp/ace_embed_model.gguf")
OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "evidence",
                       "benchmarks")
PROFILE = "/tmp/ace_v2_experiments"


def main() -> int:
    from dkp_ace.adapters.embeddings import LlamaEmbeddingProvider
    from dkp_ace.adapters.llamacpp import LlamaCppServer
    from dkp_ace.application import Services, build_context
    from dkp_ace.benchmark.runner import run_experiment

    os.makedirs(OUT_DIR, exist_ok=True)
    summary = {}
    import shutil
    shutil.rmtree(PROFILE, ignore_errors=True)
    ctx = build_context(PROFILE)
    svc = Services(ctx)
    embed_server = None
    try:
        # -- 1. чат-бэкенд ----------------------------------------------------
        if not (os.path.isfile(LLAMA_BIN) and os.path.isfile(CHAT_GGUF)):
            print("BLOCKED: llama-server/чат-модель недоступны")
            return 2
        info = svc.models.register_gguf(CHAT_GGUF, license_label="Apache-2.0")
        ctx.storage.setting_set("llamacpp_binary", LLAMA_BIN)
        started = svc.models.start_backend(info.model_id, threads=2,
                                            gpu_layers=0, ctx=2048)
        print("chat backend:", started["status"])
        summary["chat_backend"] = {"model": info.name,
                                   "sha256": info.sha256}

        # -- 2. embedding-бэкенд (отдельный llama-server с embedding-моделью)
        embed_available = os.path.isfile(EMBED_GGUF)
        if embed_available:
            embed_server = LlamaCppServer(
                LLAMA_BIN, EMBED_GGUF, threads=1, ctx=2048, embedding=True)
            embed_server.start()
            from dkp_ace.adapters.embeddings import LlamaEmbeddingProvider
            embedder = LlamaEmbeddingProvider(
                embed_server.port, model_name="qwen3-embedding-0.6b")
            # проверить фактическую размерность
            vectors = embedder.embed(["проверка"])
            print(f"embed backend: port={embed_server.port} "
                  f"dim={embedder.dim}")
            svc.memory.set_embedder(embedder)
            summary["embed_backend"] = {
                "model": "Qwen3-Embedding-0.6B Q8_0 (GGUF, llama.cpp)",
                "dim": embedder.dim, "port": embed_server.port}
        else:
            print("embedding-модель недоступна: E2-hybrid будет BLOCKED")
            summary["embed_backend"] = "unavailable"

        # -- 3. эксперименты ----------------------------------------------------
        for name in ("e1", "e2", "e3", "e4", "e5"):
            print(f"--- {name.upper()} running…")
            try:
                result = run_experiment(name, svc)
            except Exception as exc:  # noqa: BLE001 — честная фиксация сбоя
                result = {"status": f"FAILED: {type(exc).__name__}: "
                                    f"{exc}"}
            out_path = os.path.join(OUT_DIR, f"{name}_v2.json")
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=1)
            summary[name] = result.get("status", "?")
            print(f"{name.upper()}: {summary[name]} "
                  f"({result.get('wall_seconds')}s) → {out_path}")
        with open(os.path.join(OUT_DIR, "summary_v2.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(summary, fh, ensure_ascii=False, indent=1)
        return 0
    finally:
        svc.shutdown()
        if embed_server is not None:
            embed_server.stop()
        check = subprocess.run(["pgrep", "-f", "llama-server"],
                                capture_output=True)
        print("orphans after shutdown:",
              check.stdout.decode().strip() or "none")


if __name__ == "__main__":
    raise SystemExit(main())
