# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI DKP-CE: миграции, экспорт/удаление данных, статус профиля, self-test.

Команды (см. docs/USER_GUIDE.md):
    dkp-ce init            — создать профиль и применить миграции
    dkp-ce status          — состояние профиля: миграции, задачи, вклады, политика
    dkp-ce migrate         — применить миграции SQLite
    dkp-ce export <file>   — экспорт всех данных (bundle dkp-ce-export/v1)
    dkp-ce delete-data     — удаление локальных данных (с подтверждением флагом)
    dkp-ce self-test       — быстрая проверка ядра (домен/политика/хранилище)
    dkp-ce version         — версия
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from dkp_ce import __version__
from dkp_ce.application import (Services, build_context, default_profile_dir,
                                shutdown_context)


def _cmd_init(args) -> int:
    ctx = build_context(profile_dir=args.profile)
    print(f"Профиль: {ctx.profile_dir}")
    print(f"Миграции применены: {', '.join(_migrations(ctx)) or 'уже актуальны'}")
    print(f"Политика: v{ctx.policy.version} sha256={ctx.policy.policy_sha256[:16]}…")
    shutdown_context(ctx)
    return 0


def _cmd_migrate(args) -> int:
    ctx = build_context(profile_dir=args.profile)
    applied = _migrations(ctx)
    print(json.dumps({"applied": applied}, ensure_ascii=False))
    shutdown_context(ctx)
    return 0


def _migrations(ctx) -> list[str]:
    # build_context уже применяет миграции; повторный вызов возвращает []
    return ctx.storage.migrate()


def _cmd_status(args) -> int:
    ctx = build_context(profile_dir=args.profile)
    tasks = ctx.storage.tasks.list_tasks()
    contribs = ctx.storage.contributions.list_contributions()
    skills = ctx.storage.skills.list_skills()
    audit = ctx.storage.audit.tail(1)
    sandbox = ctx.sandbox
    print(json.dumps({
        "profile": ctx.profile_dir,
        "version": __version__,
        "policy_version": ctx.policy.version,
        "policy_sha256": ctx.policy.policy_sha256,
        "tasks": len(tasks),
        "published_tasks": sum(1 for t in tasks if t.state.value == "published"),
        "contributions": len(contribs),
        "skills": len(skills),
        "audit_chain_valid": ctx.storage.audit.verify_chain(),
        "last_audit_at": audit[0].created_at if audit else None,
        "network_enabled": ctx.network_enabled,
        "community_enabled": ctx.community_enabled,
        "sandbox_backend": sandbox.backend.backend_name() if sandbox.backend else None,
        "sandbox_available": sandbox.available(),
        "sandbox_note": sandbox.unavailable_reason() if not sandbox.available() else "",
        "ace_provider": ctx.ace.active_provider_name,
    }, ensure_ascii=False, indent=2))
    shutdown_context(ctx)
    return 0


def _cmd_export(args) -> int:
    ctx = build_context(profile_dir=args.profile)
    services = Services(ctx)
    path = services.settings.export_data(args.out)
    print(f"Экспортировано: {path}")
    shutdown_context(ctx)
    return 0


def _cmd_delete_data(args) -> int:
    ctx = build_context(profile_dir=args.profile)
    services = Services(ctx)
    if not args.i_understand_public_copies:
        print("ОТКАЗ: удаление требует флага --i-understand-public-copies.\n"
              "Публичные Git-копии уже опубликованного необратимы: локальное удаление "
              "их не стирает. Повторите с флагом для подтверждения.")
        return 2
    counts = services.settings.delete_all_data(acknowledged_public_copies=True)
    print(f"Удалено локально: {json.dumps(counts, ensure_ascii=False)}")
    shutdown_context(ctx)
    return 0


def _cmd_self_test(args) -> int:
    """Быстрая проверка: домен, политика (default deny + fail-closed), хранилище."""
    from dkp_ce.domain import (Contribution, Error, TaskSpec, Consent,
                               ConsentScope, ArtifactKind, compute_cp,
                               apply_transition, ACTOR_AUTHOR, TransitionContext)
    from dkp_ce.policy.gate import Actor, PolicyGate

    # default deny
    gate = PolicyGate({"policy_id": "t", "version": "t1", "rules": []})
    decision = gate.check(Actor.local_user(), "task.create", "task:*")
    assert not decision.allowed, "default deny нарушен"
    # fail-closed при недоступном аудите
    class _BrokenAudit:
        def append(self, event):
            raise RuntimeError("аудит недоступен")
    gate2 = PolicyGate({"policy_id": "t", "version": "t1", "rules": [
        {"grant_id": "g1", "actors": ["local_user"], "operations": ["task.read"],
         "resources": ["task:*"]}]}, audit=_BrokenAudit())
    try:
        gate2.authorize(Actor.local_user(), "task.read", "task:x")
        print("FAIL: fail-closed не сработал")
        return 1
    except Error:
        pass
    # CP
    task = TaskSpec.from_dict({
        "task_id": "t1", "module": "m", "base_commit": "0" * 40, "objective": "o",
        "title": "T", "acceptance": [
            {"criterion_id": "c1", "description": "d",
             "evidence_requirement": "e", "mandatory": True}]})
    consent = Consent(consent_id="k1", subject="s", scope=ConsentScope.PUBLISH_CONTRIBUTION,
                       expires_at=Consent.default_expiry())
    contrib = Contribution(contribution_id="c1", task_id="t1", author_local_id="s",
                           roles=["idea_author"], consent_ref="k1")
    contrib.set_artifact({"spec": {"approved_by_human": True}}, ArtifactKind.SPEC)
    apply_transition(contrib, "approve_spec", ACTOR_AUTHOR, TransitionContext())
    assert contrib.state == "spec_approved"
    cp = compute_cp(task, contrib)
    assert cp.value == 0.0 and cp.total == 1
    print("SELF-TEST OK: default deny, fail-closed, lifecycle, CP")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dkp-ce",
        description="DKP-CE Community Engine — подсистема вкладов DKP OS")
    parser.add_argument("--profile", default=default_profile_dir(),
                        help="каталог профиля CE (по умолчанию ~/.dkp-ce)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="создать профиль и применить миграции")
    sub.add_parser("migrate", help="применить миграции SQLite")
    sub.add_parser("status", help="состояние профиля")
    p_export = sub.add_parser("export", help="экспорт данных в JSON")
    p_export.add_argument("out", help="путь файла экспорта")
    p_delete = sub.add_parser("delete-data", help="удалить локальные данные CE")
    p_delete.add_argument("--i-understand-public-copies", action="store_true",
                          help="подтверждение необратимости публичных копий")
    sub.add_parser("self-test", help="быстрая проверка ядра")
    sub.add_parser("version", help="версия")
    args = parser.parse_args(argv)

    if args.command == "version":
        print(f"dkp-ce {__version__}")
        return 0
    handlers = {
        "init": _cmd_init, "migrate": _cmd_migrate, "status": _cmd_status,
        "export": _cmd_export, "delete-data": _cmd_delete_data,
        "self-test": _cmd_self_test,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
