# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Рабочее пространство вклада (ТЗ §3 «Рабочее пространство»; CE-4, CE-5).

Отвечает за:
* создание отдельного worktree от пинного базового коммита задачи;
* применение патча (из ACE-предложения или ручного импорта);
* запуск тестов ТОЛЬКО в песочнице (или честную недоступность + ручной экспорт);
* запись доказательств по критериям с привязкой к хешу артефакта;
* вычисление CP (прогресса задачи) и прозрачную панель;
* переходы жизненного цикла по матрице (apply_transition) — без обхода.

Смена патча инвалидирует доказательства (STALE) — домен делает это сам
(``Contribution.set_artifact``); UI показывает фактическое расхождение.
"""
from __future__ import annotations

import json
from typing import Optional

from dkp_ce.domain import (Contribution, Error, DomainErrorCode, Evidence,
                           EvidenceStatus, ArtifactKind, TaskSpec, TransitionContext,
                           apply_transition, ACTOR_AUTHOR, ACTOR_SYSTEM,
                           compute_cp, to_iso, utc_now)
from dkp_ce.domain.events import DomainEvent
from dkp_ce.domain.lifecycle import DRAFT, SANDBOX, SPEC_APPROVED, TESTED
from dkp_ce.ports import SandboxRunRequest


class WorkspaceService:
    """Операции рабочего пространства вклада."""

    def __init__(self, ctx):
        self._ctx = ctx

    # -- базовые операции -------------------------------------------------------

    def get_contribution(self, contribution_id: str) -> Contribution:
        contrib = self._ctx.storage.contributions.get_contribution(contribution_id)
        if contrib is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Вклад не найден: {contribution_id}")
        return contrib

    def cp(self, contribution_id: str):
        """CP вклада: (проверенные обязательные критерии) / (обязательные критерии)."""
        contrib = self.get_contribution(contribution_id)
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        if task is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Задача вклада не найдена: {contrib.task_id}")
        return compute_cp(task, contrib)

    def approve_spec(self, contribution_id: str) -> Contribution:
        """Человек утверждает спецификацию (переход DRAFT → SPEC_APPROVED)."""
        self._ctx.policy.authorize(self._ctx.actor(), "contribution.transition",
                                    f"contribution:{contribution_id}")
        contrib = self.get_contribution(contribution_id)
        spec = contrib.artifact.get("spec")
        if not spec or not spec.get("approved_by_human"):
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Сначала отметьте спецификацию как утверждённую (approved_by_human)")
        ctx = TransitionContext()
        contrib = apply_transition(contrib, "approve_spec", ACTOR_AUTHOR, ctx)
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        self._ctx.events.publish(DomainEvent("contribution.spec_approved", {
            "contribution_id": contribution_id}))
        return contrib

    def enter_sandbox(self, contribution_id: str, repo_path: Optional[str] = None) -> dict:
        """Создать изолированный worktree (SPEC_APPROVED → SANDBOX).

        ``repo_path`` — локальный репозиторий пользователя (host repo), задаётся
        один раз на профиль. Возвращает информацию о worktree.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "sandbox.request",
                                    f"contribution:{contribution_id}")
        contrib = self.get_contribution(contribution_id)
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        if task is None:
            raise Error(DomainErrorCode.NOT_FOUND, "Задача вклада не найдена")
        repo = (repo_path
                or self._ctx.host_repos.get(contrib.contribution_id)
                or self._ctx.host_repos.get(contrib.task_id)
                or self._ctx.host_repos.get("default"))
        if repo is None:
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Не задан локальный репозиторий для работы (выберите репозиторий)")
        if not self._ctx.git.available():
            raise Error(DomainErrorCode.GIT_FAILED, "Git не доступен в системе")
        if not self._ctx.git.verify_base(repo, task.base_commit):
            raise Error(DomainErrorCode.INVALID_STATE,
                        f"Базовый коммит задачи не найден в репозитории: {task.base_commit}")
        worktree = self._ctx.git.create_worktree(repo, f"ce-{contrib.contribution_id[:8]}",
                                                 task.base_commit)
        self._ctx.host_repos[contrib.contribution_id] = repo
        contrib.artifact["worktree"] = {"path": worktree.path, "branch": worktree.branch,
                                        "base_commit": task.base_commit}
        ctx = TransitionContext()
        contrib = apply_transition(contrib, "enter_sandbox", ACTOR_AUTHOR, ctx)
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        self._ctx.events.publish(DomainEvent("contribution.sandbox_started", {
            "contribution_id": contribution_id, "worktree": worktree.path}))
        return {"worktree": worktree.to_dict() if hasattr(worktree, "to_dict") else
                {"path": worktree.path, "branch": worktree.branch,
                 "base_commit": worktree.base_commit}}

    # -- патчи -------------------------------------------------------------------

    def apply_patch_text(self, contribution_id: str, patch_text: str) -> dict:
        """Применить патч (ручной импорт или предложение ACE) в worktree.

        После применения — обновление артефакта вклада: все прошлые
        доказательства автоматически STALE (изменение артефакта инвалидирует).
        """
        self._ctx.policy.authorize(self._ctx.actor(), "contribution.update",
                                    f"contribution:{contribution_id}")
        contrib = self.get_contribution(contribution_id)
        if contrib.state not in (SPEC_APPROVED, SANDBOX, "needs_changes"):
            raise Error(DomainErrorCode.INVALID_STATE,
                        f"Патч применяется только после утверждения спеки (состояние: {contrib.state})")
        worktree = self._worktree_of(contrib)
        self._ctx.git.apply_patch(worktree, patch_text)
        artifact = dict(contrib.artifact)
        artifact["patch"] = patch_text
        artifact["patch_applied_at"] = to_iso(utc_now())
        old_version = contrib.version
        contrib.set_artifact(artifact, kind=ArtifactKind.PATCH)
        self._ctx.storage.contributions.save_contribution(contrib, old_version)
        self._ctx.events.publish(DomainEvent("contribution.evidence_recorded", {
            "contribution_id": contribution_id, "event": "patch_applied"}))
        return {"artifact_hash": contrib.artifact_hash,
                "stale_criteria": [e.criterion_id for e in contrib.test_evidence
                                   if e.status == EvidenceStatus.STALE]}

    def write_file(self, contribution_id: str, rel_path: str, content: str) -> None:
        """Записать файл в worktree (ручная правка/тест)."""
        self._ctx.policy.authorize(self._ctx.actor(), "contribution.update",
                                    f"contribution:{contribution_id}")
        contrib = self.get_contribution(contribution_id)
        worktree = self._worktree_of(contrib)
        self._ctx.git.write_file(worktree, rel_path, content)
        artifact = dict(contrib.artifact)
        artifact["worktree_hash"] = self._ctx.git.worktree_hash(worktree)
        old_version = contrib.version
        contrib.set_artifact(artifact, kind=contrib.artifact_kind)
        self._ctx.storage.contributions.save_contribution(contrib, old_version)

    def read_file(self, contribution_id: str, rel_path: str, base: bool = False) -> str:
        contrib = self.get_contribution(contribution_id)
        worktree = self._worktree_of(contrib)
        return self._ctx.git.read_file(worktree, rel_path, base=base)

    def diff(self, contribution_id: str) -> dict:
        """Точный diff рабочей копии относительно базового коммита (для Review)."""
        contrib = self.get_contribution(contribution_id)
        worktree = self._worktree_of(contrib)
        git_diff = self._ctx.git.diff(worktree)
        return {"base_commit": git_diff.base_commit, "files": git_diff.files,
                "patch_text": git_diff.patch_text,
                "artifact_hash": contrib.artifact_hash}

    # -- тесты в песочнице --------------------------------------------------------

    def run_tests(self, contribution_id: str, commands: Optional[list[str]] = None,
                  cancel_check=None) -> dict:
        """Запустить тесты в песочнице; записать доказательства по критериям sandbox_test.

        CE-F05: доказательство по критерию записывается только по прогону его собственной команды
        из утверждённой спецификации задачи (``AcceptanceCriterion.test_command``) и только этому
        критерию. Каждая команда — отдельный сеанс песочницы на свежей копии рабочего дерева.
        Команды вызывающего (``commands``) и прогон по умолчанию — диагностические: результат
        показывается, доказательств не создают. Критерий sandbox_test без команды автоматически
        не подтверждается (в отчёте — ``criteria_without_command``).

        Возвращает отчёт: статус, хеш артефакта, CP после прогона. Если бэкенд
        изоляции недоступен — status=unavailable с причиной и предложением
        ручного экспорта (никакой ложной успешности).
        """
        self._ctx.policy.authorize(self._ctx.actor(), "sandbox.request",
                                    f"contribution:{contribution_id}")
        contrib = self.get_contribution(contribution_id)
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        worktree = self._worktree_of(contrib)
        approved: dict[str, list[str]] = {}
        without_command = []
        for criterion in task.mandatory_criteria:
            if criterion.verification_method != "sandbox_test":
                continue
            if criterion.test_command:
                approved.setdefault(criterion.test_command, []).append(criterion.criterion_id)
            else:
                without_command.append(criterion.criterion_id)
        if commands:
            plan = [(list(commands), [])]                       # диагностика: доказательств нет
        elif approved:
            plan = [([command], ids) for command, ids in approved.items()]
        else:
            plan = [(["python -m pytest -q"], [])]
        runs, results, verified = [], [], []
        for run_commands, criterion_ids in plan:
            request = SandboxRunRequest(worktree=worktree, commands=run_commands,
                                        budget_wall_seconds=300, network_denied=True)
            result = self._ctx.sandbox.run(request, on_cancel=cancel_check)
            results.append(result)
            runs.append({"commands": run_commands, "criteria": criterion_ids,
                         "evidence": bool(criterion_ids), "status": result.status,
                         "exit_code": result.exit_code,
                         "duration_seconds": result.duration_seconds})
            if result.status == "completed":
                for criterion_id in criterion_ids:
                    contrib.record_evidence(Evidence(
                        criterion_id=criterion_id,
                        artifact_hash=contrib.artifact_hash,
                        status=EvidenceStatus.VERIFIED,
                        verified_by=f"sandbox:{result.backend}",
                        method=run_commands[0],
                        verified_at=to_iso(utc_now()),
                        details=(f"exit_code={result.exit_code}; "
                                 f"task_spec={task.content_hash()[:16]}")))
                    verified.append(criterion_id)
            elif result.status in ("unavailable", "cancelled"):
                break                                           # остальные прогоны бессмысленны
        failed = next((r for r in results if r.status != "completed"), None)
        status = failed.status if failed else "completed"
        last = failed or results[-1]
        report = {
            "status": status,
            "backend": last.backend,
            "exit_code": last.exit_code,
            "stdout_tail": "".join(r.stdout_tail for r in results)[-4000:],
            "stderr_tail": "".join(r.stderr_tail for r in results)[-4000:],
            "duration_seconds": round(sum(r.duration_seconds for r in results), 3),
            "artifact_hash": contrib.artifact_hash,
            "report": last.report,
            "runs": runs,
            "verified_criteria": verified,
            "criteria_without_command": without_command,
            "diagnostic": not any(run["evidence"] for run in runs),
        }
        if verified:
            self._ctx.storage.contributions.save_contribution(contrib, contrib.version)
        if status == "completed":
            self._ctx.events.publish(DomainEvent("contribution.evidence_recorded", {
                "contribution_id": contribution_id, "status": status,
                "criteria": list(verified)}))
            # переход SANDBOX → TESTED только при наличии VERIFIED-доказательства
            if any(e.passing for e in contrib.test_evidence):
                ctx = TransitionContext(sandbox_report=report)
                contrib = apply_transition(contrib, "complete_tests", ACTOR_SYSTEM, ctx)
                self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        return {"report": report, "cp": self.cp(contribution_id),
                "contribution_state": contrib.state}

    def record_manual_evidence(self, contribution_id: str, criterion_id: str,
                               details: str) -> Contribution:
        """Ручная проверка критерия (verification_method=manual_check).

        Доказательство честно помечено manual:<subject>; критерий должен
        допускать ручную проверку.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "evidence.record",
                                    f"contribution:{contribution_id}")
        contrib = self.get_contribution(contribution_id)
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        criterion = task.mandatory_criterion(criterion_id)
        if criterion is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Критерий не найден: {criterion_id}")
        if criterion.verification_method != "manual_check":
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Критерий не допускает ручной проверки (нужен sandbox_test)")
        if not details.strip():
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Опишите, что именно проверено")
        evidence = Evidence(
            criterion_id=criterion_id,
            artifact_hash=contrib.artifact_hash,
            status=EvidenceStatus.VERIFIED,
            verified_by=f"manual:{self._ctx.local_subject}",
            method="manual_check",
            verified_at=to_iso(utc_now()),
            details=details[:500])
        contrib.record_evidence(evidence)
        old_version = contrib.version
        self._ctx.storage.contributions.save_contribution(contrib, old_version)
        self._ctx.events.publish(DomainEvent("contribution.evidence_recorded", {
            "contribution_id": contribution_id, "criterion_id": criterion_id}))
        return contrib

    # -- вспомогательное ------------------------------------------------------------

    def _worktree_of(self, contrib: Contribution):
        info = contrib.artifact.get("worktree")
        if not info:
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Worktree ещё не создан (выполните «В песочницу»)")
        from dkp_ce.ports import GitWorktree
        return GitWorktree(worktree_id=contrib.contribution_id[:8], path=info["path"],
                           branch=info["branch"], base_commit=info["base_commit"])
