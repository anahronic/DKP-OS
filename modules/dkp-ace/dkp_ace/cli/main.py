# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI DKP-ACE (ACE-R14): те же use cases, что и GUI.

Команды: doctor | chat | models | memory | sleep | skills | learning |
lab | jobs | serve | benchmark | export | restore | version.

Запуск: ``dkp-ace <command>`` или ``python -m dkp_ace.cli.main``.
Профиль: ~/.dkp-ace (или DKP_ACE_PROFILE_DIR).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional

import dkp_ace
from dkp_ace.application import Services, build_context
from dkp_ace.application.context import default_profile_dir
from dkp_ace.domain.errors import Error


def _print(data) -> None:
    if isinstance(data, (dict, list)):
        print(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    else:
        print(data)


def cmd_doctor(svc: Services, args) -> int:
    """Диагностика окружения: честно, что доступно и чего нет."""
    result = {
        "version": dkp_ace.__version__,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "profile": svc.ctx.profile_dir,
        "schema_version": svc.ctx.storage.schema_version(),
        "storage_integrity": svc.ctx.storage.verify_integrity(),
        "audit_chain_ok": svc.ctx.storage.audit_verify_chain(),
        "engines": [c.__dict__ if hasattr(c, "__dict__") else str(c)
                    for c in svc.models.capabilities()],
        "llamacpp_binary": svc.models._llamacpp_binary() or "NOT FOUND",
        "lora": svc.learning.lora_status()["available"] and "available"
                or "BLOCKED (extras [lora] не установлены)",
        "sandbox": "unavailable (контракт 6 — за интегратором)",
    }
    _print(result)
    return 0


def cmd_chat(svc: Services, args) -> int:
    svc.models.load_persisted()
    if not svc.models.ngram.health().get("tokens"):
        if args.corpus:
            with open(args.corpus, encoding="utf-8") as fh:
                texts = [line.strip() for line in fh if line.strip()]
            _print(svc.models.register_corpus(texts))
        else:
            _print("Движок не обучен: укажите --corpus <файл> или обучите "
                   "через GUI/learning")
            return 2
    def on_chunk(chunk):
        print(chunk.text, end="", flush=True)
    print()
    result = svc.chat.chat(args.prompt, max_tokens=args.max_tokens,
                          temperature=args.temperature, seed=args.seed,
                          on_chunk=on_chunk)
    print()
    _print({"provenance": result["provenance"]})
    return 0


def cmd_models(svc: Services, args) -> int:
    if args.register:
        info = svc.models.register_gguf(args.register,
                                        license_label=args.license or "")
        _print(info.to_dict())
        return 0
    if args.train_corpus:
        with open(args.train_corpus, encoding="utf-8") as fh:
            texts = [line.strip() for line in fh if line.strip()]
        _print(svc.models.register_corpus(texts))
        return 0
    if args.start:
        _print(svc.models.start_backend(args.start if args.start is not True
                                        else "", threads=args.threads))
        return 0
    if args.stop:
        _print(svc.models.stop_backend())
        return 0
    _print([m.to_dict() for m in svc.models.models()])
    _print(svc.models.health())
    return 0


def cmd_memory(svc: Services, args) -> int:
    space = args.space or svc.ctx.user_space
    if args.put:
        record = svc.memory.observe(space, args.put, subject=args.subject or "")
        _print({"record_id": record.record_id,
                "verification": record.verification.value})
        return 0
    if args.search:
        _print(svc.memory.search(space, args.search))
        return 0
    if args.delete:
        _print({"deleted": svc.memory.delete(args.delete, space)})
        return 0
    _print([r.to_dict() for r in svc.memory.list_records(space)])
    return 0


def cmd_sleep(svc: Services, args) -> int:
    if args.journal:
        _print(svc.sleep.journal())
        return 0
    _print(svc.sleep.start(budget_seconds=args.budget,
                            mode=getattr(args, "mode", "db") or "db"))
    return 0


def cmd_skills(svc: Services, args) -> int:
    if args.import_zip:
        skill = svc.skills.import_package(args.import_zip,
                                          reviewer_verified=args.verified)
        _print(skill.to_dict())
        return 0
    if args.revoke:
        _print(svc.skills.revoke(args.revoke, args.reason or "отзыв через CLI"))
        return 0
    _print([s.to_dict() for s in svc.skills.list_skills()])
    return 0


def cmd_learning(svc: Services, args) -> int:
    if getattr(args, "train_neural_base", None):
        try:
            result = svc.learning.train_neural_base(
                args.train_neural_base,
                config={"max_steps": 300, "time_budget_s": 240.0,
                        "torch_threads": 2})
            _print(result)
            return 0
        except Error as exc:
            print(f"[{exc.code.value}] {exc.message}", file=sys.stderr)
            return 1
    if getattr(args, "train_neural_lora", None):
        try:
            result = svc.learning.train_neural_lora(
                args.train_neural_lora,
                config={"max_steps": 300, "time_budget_s": 240.0,
                        "torch_threads": 2},
                forgetting_dataset_id=args.forget or "")
            _print(result)
            return 0
        except Error as exc:
            print(f"[{exc.code.value}] {exc.message}", file=sys.stderr)
            return 1
    if getattr(args, "neural_status", False):
        _print(svc.learning.neural_status())
        return 0
    if args.dataset:
        with open(args.dataset, encoding="utf-8") as fh:
            texts = [line.strip() for line in fh if line.strip()]
        dataset = svc.learning.register_dataset(args.name or "cli-corpus",
                                                texts)
        _print(dataset.to_dict())
        return 0
    if args.train:
        adapter = svc.learning.train_ngram_adapter(args.train)
        _print(adapter.to_dict())
        return 0
    if args.experiment:
        _print(svc.learning.experiment_L(args.experiment))
        return 0
    if args.lora:
        _print(svc.learning.train_lora(args.lora))
        return 0
    _print({"datasets": [d.to_dict() for d in svc.learning.datasets()],
            "adapters": [a.to_dict() for a in svc.learning.adapters()],
            "lora": svc.learning.lora_status()})
    return 0


def cmd_lab(svc: Services, args) -> int:
    if getattr(args, "analyze", None):
        try:
            trials = getattr(args, "trials", 1) or 1
            _print(svc.lab.run_llm_analysis(args.analyze, trials=trials))
            return 0
        except Error as exc:
            print(f"[{exc.code.value}] {exc.message}", file=sys.stderr)
            return 1
    if getattr(args, "tasks", False):
        _print(svc.lab.synthetic_tasks())
        return 0
    if args.run:
        _print(svc.lab.run_comparison())
        return 0
    if args.reports:
        _print(svc.lab.reports())
        return 0
    if args.import_candidate:
        _print(svc.lab.import_candidate(args.import_candidate))
        return 0
    _print(svc.lab.candidates())
    return 0


def cmd_jobs(svc: Services, args) -> int:
    if args.stop_all:
        _print(svc.stop_all("cli"))
        return 0
    _print(svc.models.health())
    return 0


def cmd_serve(svc: Services, args) -> int:
    """Запуск CE-совместимого HTTP-адаптера (loopback, 127.0.0.1)."""
    try:
        import uvicorn
        from dkp_ace.api.server import create_app
    except ImportError:
        _print("Требуется extra [server]: pip install -e .[server]")
        return 2
    app = create_app(svc)   # токен печатается в stderr при генерации
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def cmd_benchmark(svc: Services, args) -> int:
    """Эксперименты E1–E5 (только реальные измерения; см. tools/)."""
    from dkp_ace.benchmark.runner import run_experiment
    _print(run_experiment(args.experiment, svc))
    return 0


def cmd_export(svc: Services, args) -> int:
    _print(svc.backup.export_all(args.output))
    return 0


def cmd_restore(svc: Services, args) -> int:
    verified = svc.backup.verify_backup(args.name)
    _print(verified)
    if args.apply:
        _print(svc.backup.restore_backup(args.name, confirm=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dkp-ace", description="DKP-ACE (Adaptive Compute Engine)")
    parser.add_argument("--profile", default=None,
                        help="профиль данных (по умолчанию ~/.dkp-ace)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="диагностика окружения")
    p = sub.add_parser("chat", help="локальный чат (stdin-промпт)")
    p.add_argument("prompt")
    p.add_argument("--max-tokens", type=int, default=64)
    p.add_argument("--temperature", type=float, default=0.7)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--corpus", default=None)

    p = sub.add_parser("models", help="каталог моделей и движков")
    p.add_argument("--register", metavar="GGUF")
    p.add_argument("--license", default="")
    p.add_argument("--train-corpus", metavar="FILE")
    p.add_argument("--start", nargs="?", const=True)
    p.add_argument("--stop", action="store_true")
    p.add_argument("--threads", type=int, default=0)

    p = sub.add_parser("memory", help="долговременная память")
    p.add_argument("--space", default=None)
    p.add_argument("--put", default=None)
    p.add_argument("--subject", default="")
    p.add_argument("--search", default=None)
    p.add_argument("--delete", default=None)

    p = sub.add_parser("sleep", help="цикл сна/консолидации")
    p.add_argument("--budget", type=float, default=60.0)
    p.add_argument("--mode", choices=["db", "neural"], default="db",
                   help="db: обслуживание БД; neural: нейроконсолидация "
                        "локальной LLM (требует запущенного бэкенда)")
    p.add_argument("--journal", action="store_true")

    p = sub.add_parser("skills", help="библиотека навыков")
    p.add_argument("--import-zip", default=None)
    p.add_argument("--verified", action="store_true")
    p.add_argument("--revoke", default=None)
    p.add_argument("--reason", default=None)

    p = sub.add_parser("learning", help="обучение (L1–L4)")
    p.add_argument("--dataset", default=None, metavar="FILE")
    p.add_argument("--name", default=None)
    p.add_argument("--train", default=None, metavar="DATASET_ID")
    p.add_argument("--experiment", default=None, metavar="DATASET_ID")
    p.add_argument("--lora", default=None, metavar="DATASET_ID")
    p.add_argument("--train-neural-base", default=None, metavar="DATASET_ID")
    p.add_argument("--train-neural-lora", default=None, metavar="DATASET_ID")
    p.add_argument("--forget", default=None, metavar="DATASET_ID",
                   help="датасет контроля забывания при LoRA")
    p.add_argument("--neural-status", action="store_true")

    p = sub.add_parser("lab", help="лаборатория сравнения кандидатов")
    p.add_argument("--run", action="store_true")
    p.add_argument("--reports", action="store_true")
    p.add_argument("--import-candidate", default=None)
    p.add_argument("--tasks", action="store_true",
                   help="список синтетических задач")
    p.add_argument("--analyze", default=None, metavar="TASK_ID",
                   help="LLM-анализ синтетической задачи (нужен бэкенд)")
    p.add_argument("--trials", type=int, default=3,
                   help="число испытаний LLM-анализа")

    p = sub.add_parser("jobs", help="состояние движков и заданий")
    p.add_argument("--stop-all", action="store_true")

    p = sub.add_parser("serve", help="HTTP-адаптер CE (127.0.0.1)")
    p.add_argument("--port", type=int, default=8600)

    p = sub.add_parser("benchmark", help="эксперименты E1–E5")
    p.add_argument("experiment", choices=["e1", "e2", "e3", "e4", "e5"])

    p = sub.add_parser("export", help="экспорт данных ACE")
    p.add_argument("output")

    p = sub.add_parser("restore", help="восстановление из снапшота")
    p.add_argument("name")
    p.add_argument("--apply", action="store_true")

    sub.add_parser("version", help="версия")
    return parser


COMMANDS = {"doctor": cmd_doctor, "chat": cmd_chat, "models": cmd_models,
            "memory": cmd_memory, "sleep": cmd_sleep, "skills": cmd_skills,
            "learning": cmd_learning, "lab": cmd_lab, "jobs": cmd_jobs,
            "serve": cmd_serve, "benchmark": cmd_benchmark,
            "export": cmd_export, "restore": cmd_restore}


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version":
        print(f"dkp-ace {dkp_ace.__version__}")
        return 0
    profile = args.profile or os.environ.get("DKP_ACE_PROFILE_DIR")
    services = None
    try:
        context = build_context(profile)
        services = Services(context)
        handler = COMMANDS.get(args.command)
        if handler is None:
            parser.error(f"Неизвестная команда: {args.command}")
        return handler(services, args)
    except Error as exc:
        print(f"[{exc.code.value}] {exc.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("прервано", file=sys.stderr)
        return 130
    finally:
        if services is not None:
            services.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
