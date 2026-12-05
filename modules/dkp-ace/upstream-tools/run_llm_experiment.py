#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реальный LLM-эксперимент E1-LLM (ACE-R04; AT-02).

Полная цепочка: регистрация локального GGUF (sha256/размер/лицензия) →
запуск llama-server (дочерний процесс, loopback) → реальная генерация
Qwen2.5-0.5B-Instruct q4_k_m на CPU (2 ядра) офлайн → измерения
(tokens/s, TTFT, RAM) → evidence/benchmarks/e1_llm_<model>.json.

Никаких выдуманных чисел: всё — фактические измерения этого прогона.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

MODEL = os.environ.get("ACE_LLM_MODEL", "/tmp/ace_model.gguf")
BINARY = os.environ.get("ACE_LLAMA_BINARY",
                        "/tmp/llamabuild/build/bin/llama-server")
OUT = os.environ.get("ACE_E1_OUT",
                     "evidence/benchmarks/e1_llm_qwen2.5-0.5b_q4km.json")


def main() -> int:
    from dkp_ace.application import Services, build_context
    import shutil

    if not os.path.isfile(BINARY):
        print(f"BLOCKED: llama-server не найден: {BINARY}")
        return 2
    if not os.path.isfile(MODEL):
        print(f"BLOCKED: модель не найдена: {MODEL}")
        return 2

    profile = "/tmp/ace_e1_llm_profile"
    import shutil as _sh
    _sh.rmtree(profile, ignore_errors=True)
    ctx = build_context(profile)
    svc = Services(ctx)
    try:
        # 1. регистрация модели: sha256 + размер + лицензия (веса НЕ копируются)
        started = time.monotonic()
        info = svc.models.register_gguf(
            MODEL, license_label="Qwen2.5-0.5B-Instruct (Apache-2.0, "
                                 "пользовательская копия)",
            name="qwen2.5-0.5b-instruct-q4_k_m.gguf")
        register_seconds = round(time.monotonic() - started, 2)
        print(f"registered: {info.sha256[:16]}… "
              f"({info.size_bytes} bytes, sha256 за {register_seconds}s)")

        # 2. запуск бэкенда (llama-server, loopback, дочерний процесс);
        #    явная настройка пути к бинарнику (ACE-R04: настраивается
        #    пользователем, не хардкодится)
        ctx.storage.setting_set("llamacpp_binary", BINARY)
        started = time.monotonic()
        backend = svc.models.start_backend(info.model_id, threads=2)
        start_seconds = round(time.monotonic() - started, 2)
        print(f"backend: {backend}")

        # 3. реальная генерация (офлайн; стриминг; отмена не нужна)
        from dkp_ace.ports import GenerateRequest
        prompt = ("Answer in one short sentence: what is long-term "
                  "memory consolidation?")
        result = svc.models.generate(GenerateRequest(
            prompt=prompt, system="You are a concise assistant.",
            max_tokens=48, temperature=0.2, seed=42))
        print(f"answer ({result.tokens} tokens): {result.text[:200]}")
        # честный контроль: реальный текст, а не пустышка
        assert len(result.text.strip()) > 10, "пустой ответ — не успех"

        # 4. измерения E1: активный движок = llamacpp
        svc.models.select_engine("llamacpp")
        from dkp_ace.benchmark.runner import run_experiment
        e1 = run_experiment("e1", svc)
        e1["llm_metadata"] = {
            "model_file": os.path.basename(MODEL),
            "model_sha256": info.sha256,
            "license": info.license,
            "backend": "llama.cpp llama-server (loopback, CPU, 2 threads)",
            "binary": BINARY,
            "register_seconds": register_seconds,
            "backend_start_seconds": start_seconds,
            "answer_sample": result.text[:400],
            "offline": True,
            "machine": os.uname().machine if hasattr(os, "uname") else "",
        }
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(e1, fh, ensure_ascii=False, indent=1)
        print(f"median tokens/s: {e1['median_tokens_per_s']}, "
              f"p95 TTFT: {e1['p95_ttft_s']}s")
        print(f"saved: {OUT}")

        # 5. honest chat provenance через сервис чата
        chat = svc.chat.chat("Name one benefit of sleep for memory.",
                             max_tokens=32, temperature=0.2)
        print(f"chat provenance: {chat['provenance']}")
        assert chat["provenance"]["engine_kind"] == "gguf_llm"
        # сохраняем образец чата в evidence
        with open(OUT.replace(".json", "_chat.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"prompt": "Name one benefit of sleep for memory.",
                       "answer": chat["answer"],
                       "provenance": chat["provenance"]},
                      fh, ensure_ascii=False, indent=1)
        return 0
    finally:
        svc.shutdown()
        # контроль: дочерний процесс остановлен без сирот
        import subprocess
        check = subprocess.run(["pgrep", "-f", "llama-server"],
                               capture_output=True)
        print("llama-server processes after shutdown:",
              check.stdout.decode().strip() or "none")


if __name__ == "__main__":
    raise SystemExit(main())
